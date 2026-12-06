"""md 分层记忆（issue #23）：MEMORY.md 索引层 + topics/ 主题层。

分层纪律（§13.3 MemoryBackend 插口的默认实现）：
- MEMORY.md 是全量小索引（主题 + 条目数 + 最近时间），供将来 agent 上下文全量注入
- topics/<topic>.md 是 append-only 的记忆条目文件，按需召回，不全量进上下文
- 索引由本模块确定性重建，不是 LLM 自由重写——记忆分层不是整理功能（F10 停车场），
  但"索引不靠生成"这条纪律从现在就立住

召回复用 retriever.BM25Retriever（不另写检索）；每次召回从磁盘现建索引——
跨会话召回不依赖任何进程内存态，这正是 issue 的验收标准。
"""

from __future__ import annotations

import re
import time
from pathlib import Path

from retriever import BM25Retriever, ScoredChunk

MEMORY_DIR = Path(__file__).resolve().parent.parent / "workspace" / "memory"

_ENTRY_HEAD_RE = re.compile(
    r"^## (\d{4}-\d{2}-\d{2} \d{2}:\d{2}) · (.*)$", re.MULTILINE
)
_SLUG_BAD_RE = re.compile(r"[^0-9A-Za-z一-鿿_-]+")


def slugify(topic: str) -> str:
    """主题 → 文件名：保留中英文/数字/-/_，其余折叠为 -。空结果兜底 'misc'。"""
    slug = _SLUG_BAD_RE.sub("-", topic.strip()).strip("-").lower()
    return slug or "misc"


def write_entry(
    topic: str,
    content: str,
    title: str = "",
    memory_dir: Path = MEMORY_DIR,
    now: float | None = None,
) -> Path:
    """追加一条记忆到 topics/<topic>.md，并确定性重建 MEMORY.md 索引。"""
    ts = time.localtime(now if now is not None else time.time())
    stamp = time.strftime("%Y-%m-%d %H:%M", ts)
    head_title = title.strip() or content.strip().splitlines()[0][:30]
    slug = slugify(topic)

    topics_dir = memory_dir / "topics"
    topics_dir.mkdir(parents=True, exist_ok=True)
    path = topics_dir / f"{slug}.md"
    if not path.exists():
        path.write_text(f"# {topic}\n", encoding="utf-8")
    with path.open("a", encoding="utf-8") as f:
        f.write(f"\n## {stamp} · {head_title}\n\n{content.strip()}\n")

    rebuild_index(memory_dir)
    return path


def rebuild_index(memory_dir: Path = MEMORY_DIR) -> Path:
    """从 topics/ 确定性重建 MEMORY.md（索引层：主题 + 条目数 + 最近时间）。

    索引只放导航信息，不复制条目正文——全量注入的是这层，不是 topics。
    """
    topics_dir = memory_dir / "topics"
    lines = [
        "# 记忆索引",
        "",
        "> 本文件由 memory 模块确定性重建，勿手改；条目正文在 topics/ 下。",
        "",
    ]
    if topics_dir.exists():
        for path in sorted(topics_dir.glob("*.md")):
            text = path.read_text(encoding="utf-8")
            title_m = re.search(r"^# (.+)$", text, re.MULTILINE)
            title = title_m.group(1) if title_m else path.stem
            entries = _ENTRY_HEAD_RE.findall(text)
            latest = entries[-1][0] if entries else "-"
            lines.append(
                f"- [{title}](topics/{path.name}) — {len(entries)} 条 · 最近 {latest}"
            )
    index = memory_dir / "MEMORY.md"
    memory_dir.mkdir(parents=True, exist_ok=True)
    index.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return index


def recall(query: str, k: int = 5, memory_dir: Path = MEMORY_DIR) -> list[ScoredChunk]:
    """按 query 召回记忆条目。每次从磁盘现建 BM25 索引：跨会话无共享内存态。"""
    topics_dir = memory_dir / "topics"
    retriever = BM25Retriever()
    if topics_dir.exists():
        for path in sorted(topics_dir.glob("*.md")):
            retriever.index_file(path)
    return retriever.search(query, k=k)
