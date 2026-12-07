"""F10 记忆治理（issue #42，ADR-005）：检测/提案/受控变更三件套。

设计纪律（ADR-005）：
- 检测纯确定性零 token——重复（hash + 相似度）、过期（时间戳 × 被引用次数）、
  漂移（同一数字事实多处值不一致）全是代码能算的
- 整理提案以 diff 落盘，批准前原文一字不动；批准后操作进 append-only 审计日志——
  "整理"从 LLM 自由重写变成受控变更，这是与 mem0/nanobot 自动重写路线的分野
- 提案只生成两类：remove_entry（精确重复，可自动执行）与 review（过期/漂移/近似
  重复，只标记，人决定）——代码绝不替人做有损决定
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

import memory
from retriever import _tokenize

# 过期启发式：超过这么多天且无任何后续引用 → 标记 review（人决定删不删）
DEFAULT_STALE_DAYS = 30
# 近似重复的 Jaccard 阈值：低于精确重复（hash 相同），只标记不自动处理
NEAR_DUP_JACCARD = 0.85

_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")


@dataclass
class Entry:
    """topics/<topic>.md 里的一条记忆条目。"""

    topic: str
    file: str  # 相对 memory_dir 的路径，如 topics/criteria.md
    stamp: str  # 条目头时间戳 "2026-12-06 15:47"
    title: str
    content: str
    hash: str = field(init=False)

    def __post_init__(self) -> None:
        normalized = " ".join(self.content.split())
        self.hash = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]

    @property
    def head(self) -> str:
        return f"## {self.stamp} · {self.title}"


def parse_entries(memory_dir: Path) -> list[Entry]:
    """解析全部 topics/*.md 为条目列表（按文件内顺序）。"""
    entries: list[Entry] = []
    topics_dir = memory_dir / "topics"
    if not topics_dir.exists():
        return entries
    for path in sorted(topics_dir.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        heads = list(memory._ENTRY_HEAD_RE.finditer(text))
        topic = path.stem
        title_m = re.search(r"^# (.+)$", text, re.MULTILINE)
        if title_m:
            topic = title_m.group(1)
        for i, m in enumerate(heads):
            start = m.end()
            end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
            content = text[start:end].strip()
            entries.append(
                Entry(
                    topic=topic,
                    file=f"topics/{path.name}",
                    stamp=m.group(1),
                    title=m.group(2).strip(),
                    content=content,
                )
            )
    return entries


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def detect_duplicates(entries: list[Entry]) -> tuple[list[dict], list[dict]]:
    """重复检测：(精确重复组, 近似重复对)。

    精确重复（内容 hash 相同）：保留最早一条，其余生成 remove_entry 提案。
    近似重复（Jaccard ≥ 阈值但 hash 不同）：只标记 review——可能是演进中的新旧
    版本，删哪条是价值判断，代码不替人决定。
    """
    by_hash: dict[str, list[Entry]] = {}
    for e in entries:
        by_hash.setdefault(e.hash, []).append(e)

    exact_proposals: list[dict] = []
    for group in by_hash.values():
        if len(group) < 2:
            continue
        keep, *dupes = group
        for d in dupes:
            exact_proposals.append(
                {
                    "action": "remove_entry",
                    "file": d.file,
                    "head": d.head,
                    "reason": f"exact-duplicate-of {keep.file}「{keep.head}」",
                    "content_preview": d.content[:120],
                }
            )

    near_flags: list[dict] = []
    token_sets = [set(_tokenize(e.content)) for e in entries]
    for i in range(len(entries)):
        for j in range(i + 1, len(entries)):
            if entries[i].hash == entries[j].hash:
                continue  # 精确重复已处理
            sim = _jaccard(token_sets[i], token_sets[j])
            if sim >= NEAR_DUP_JACCARD:
                near_flags.append(
                    {
                        "action": "review",
                        "kind": "near-duplicate",
                        "similarity": round(sim, 3),
                        "a": f"{entries[i].file}「{entries[i].head}」",
                        "b": f"{entries[j].file}「{entries[j].head}」",
                    }
                )
    return exact_proposals, near_flags


def detect_stale(
    entries: list[Entry], stale_days: int = DEFAULT_STALE_DAYS, now: float | None = None
) -> list[dict]:
    """过期启发式：老时间戳 × 零后续引用 → review 标记（只标记，人决定）。

    "被引用"的确定性代理：后续条目正文提到该条目标题，或复述其全部独特数字——
    都不满足则视为无人引用。启发式可能误报，所以只 review 不自动删。
    """
    now = time.time() if now is None else now
    flags: list[dict] = []
    for i, e in enumerate(entries):
        try:
            ts = time.mktime(time.strptime(e.stamp, "%Y-%m-%d %H:%M"))
        except ValueError:
            continue
        age_days = (now - ts) / 86400
        if age_days < stale_days:
            continue
        distinctive_nums = set(_NUM_RE.findall(e.content))
        cited = False
        for j, other in enumerate(entries):
            if i == j:
                continue
            if e.title and e.title in other.content:
                cited = True
                break
            if distinctive_nums and distinctive_nums <= set(
                _NUM_RE.findall(other.content)
            ):
                cited = True
                break
        if not cited:
            flags.append(
                {
                    "action": "review",
                    "kind": "stale",
                    "age_days": round(age_days, 1),
                    "entry": f"{e.file}「{e.head}」",
                    "content_preview": e.content[:120],
                }
            )
    return flags


def detect_drift(entries: list[Entry]) -> list[dict]:
    """漂移检测：同一数字事实（行签名相同）在多处出现但值不一致。

    签名 = 行文本去掉数字后的归一化 token 序列——同一句话模板被不同条目复用，
    只有数字不同，就是"改了 A 没改 B"的确定性证据。
    """
    facts: dict[str, list[tuple[Entry, str, list[str]]]] = {}
    for e in entries:
        for line in e.content.splitlines():
            nums = _NUM_RE.findall(line)
            if not nums:
                continue
            sig_toks = _tokenize(_NUM_RE.sub("", line))
            if len(sig_toks) < 2:
                continue  # 签名太短全是噪声
            sig = " ".join(sorted(set(sig_toks)))
            facts.setdefault(sig, []).append((e, line.strip(), nums))

    flags: list[dict] = []
    for sig, occurrences in facts.items():
        value_sets = {tuple(nums) for _, _, nums in occurrences}
        involved = {e.file + "「" + e.head + "」" for e, _, _ in occurrences}
        if len(value_sets) >= 2 and len(involved) >= 2:
            flags.append(
                {
                    "action": "review",
                    "kind": "drift",
                    "signature": sig[:120],
                    "occurrences": [
                        {
                            "entry": f"{e.file}「{e.head}」",
                            "line": line[:160],
                            "values": nums,
                        }
                        for e, line, nums in occurrences
                    ],
                }
            )
    return flags


def _proposal_id(p: dict) -> str:
    key = json.dumps(
        {k: p[k] for k in ("action", "file", "head") if k in p},
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]


def write_proposals(
    memory_dir: Path,
    exact_proposals: list[dict],
    review_flags: list[dict],
    now: float | None = None,
) -> Path:
    """提案以 diff 报告落盘（proposals/hygiene-<ts>.md）。

    落盘即定格：批准前原文一字不动，人审的对象是这份报告，不是 LLM 的口头承诺。
    """
    ts = time.strftime("%Y-%m-%d-%H%M%S", time.localtime(now or time.time()))
    lines = [
        f"# 记忆治理提案 {ts}",
        "",
        "> 由 memory_hygiene 确定性检测生成；remove_entry 需 approved=true 才执行，",
        "> review 项只标记、不自动处理。执行记录见 hygiene-log.jsonl（append-only）。",
        "",
        f"## 可执行提案（remove_entry，{len(exact_proposals)} 条）",
        "",
    ]
    for p in exact_proposals:
        p["id"] = _proposal_id(p)
        lines += [
            f"### proposal {p['id']}",
            "",
            "- action: remove_entry",
            f"- file: {p['file']}",
            f"- head: 「{p['head']}」",
            f"- reason: {p['reason']}",
            "- diff:",
            "```diff",
            f"- {p['head']}",
            *("- " + ln for ln in p["content_preview"].splitlines()),
            "```",
            "",
        ]
    lines += [
        f"## 待审标记（review，{len(review_flags)} 条）",
        "",
    ]
    for f_ in review_flags:
        lines += [
            f"- [{f_['kind']}] "
            + json.dumps(f_, ensure_ascii=False, default=str)[:200],
        ]
    lines.append("")

    out_dir = memory_dir / "proposals"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"hygiene-{ts}.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def run_scan(
    memory_dir: Path,
    stale_days: int = DEFAULT_STALE_DAYS,
    now: float | None = None,
) -> dict:
    """一次完整扫描：解析 → 三类检测 → 提案落盘，返回汇总。"""
    entries = parse_entries(memory_dir)
    exact, near = detect_duplicates(entries)
    stale = detect_stale(entries, stale_days=stale_days, now=now)
    drift = detect_drift(entries)
    review_flags = near + stale + drift
    proposal_path = write_proposals(memory_dir, exact, review_flags, now=now)
    return {
        "entries": len(entries),
        "exact_duplicates": len(exact),
        "review_flags": {
            "near_duplicate": len(near),
            "stale": len(stale),
            "drift": len(drift),
        },
        "proposals": exact,
        "flags": review_flags,
        "proposal_path": str(proposal_path),
    }


def _remove_entry_block(text: str, head: str) -> str | None:
    """从 topic 文件文本中精确移除一个条目块（head 行到下一个 ## 或 EOF）。

    返回新文本；head 找不到返回 None（宁缺勿假——找不到就不动文件）。
    count=1 只删第一个匹配块：精确重复条目（同分钟写入、同标题）head 完全相同，
    re.sub 默认全删会造成"无损整理"最忌讳的双删——bench 实测抓出。
    """
    pattern = re.compile(
        r"^" + re.escape(head) + r"\n.*?(?=^## |\Z)",
        re.MULTILINE | re.DOTALL,
    )
    if not pattern.search(text):
        return None
    return pattern.sub("", text, count=1).rstrip() + "\n"


def apply_proposal(
    memory_dir: Path,
    proposal: dict,
    approved: bool,
    now: float | None = None,
) -> dict:
    """执行一条 remove_entry 提案（HITL：approved=true 才动手）。

    批准后：移除条目块 → 确定性重建索引 → append-only 审计日志。
    审计日志是让"整理"可回放的关键：git 管版本，日志管"谁批准的、为什么"。
    """
    if not approved:
        return {"applied": False, "reason": "not approved（HITL：需人批准）"}
    if proposal.get("action") != "remove_entry":
        return {"applied": False, "reason": "review 类标记不可自动执行"}

    target = memory_dir / proposal["file"]
    if not target.exists():
        return {"applied": False, "reason": f"file gone: {proposal['file']}"}
    text = target.read_text(encoding="utf-8")
    new_text = _remove_entry_block(text, proposal["head"])
    if new_text is None:
        return {"applied": False, "reason": f"head not found: {proposal['head']}"}

    target.write_text(new_text, encoding="utf-8")
    memory.rebuild_index(memory_dir)

    record = {
        "ts": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now or time.time())),
        "proposal_id": proposal.get("id") or _proposal_id(proposal),
        "action": proposal["action"],
        "file": proposal["file"],
        "head": proposal["head"],
        "reason": proposal.get("reason", ""),
        "approved": True,
    }
    log_path = memory_dir / "hygiene-log.jsonl"
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return {"applied": True, **record}
