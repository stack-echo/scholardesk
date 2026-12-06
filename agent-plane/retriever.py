"""检索层（F3 的 R）：BM25 切块检索，接口预留——换向量检索只动本文件。

设计纪律（方案 §13.3）：默认不引独立向量库。BM25 是纯 Python 确定性实现，
零依赖零成本；Retriever 协议是换入向量库（或混合检索）的接缝。

切块策略：mineru 产物的 `<!-- page N of M -->` 页码标记是天然边界（也是 F3
出处命中的 locator）；块内再按段落切，超长段落按句硬切。docling 产物无页码
标记 → page=None（出处退化为论文级，诚实降级）。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

_PAGE_MARK_RE = re.compile(r"<!--\s*page\s+(\d+)\s+of\s+\d+\s*-->")
_WORD_RE = re.compile(r"[a-z0-9]+|[一-鿿]")

CHUNK_MAX_CHARS = 800  # 块上限：足够装一个完整论证，又不至于稀释 BM25 信号


@dataclass
class Chunk:
    text: str
    paper: str  # 论文标识（md 文件 stem）
    page: int | None  # 页码 locator；无页码标记的产物为 None


@dataclass
class ScoredChunk:
    chunk: Chunk
    score: float


class Retriever(Protocol):
    """检索接口（换实现的接缝）：索引 md → 按 query 返回带 locator 的块。"""

    def index_file(self, path: Path) -> int:
        """索引一篇 md，返回块数。"""
        ...

    def search(self, query: str, k: int = 5) -> list[ScoredChunk]: ...


_CJK_RUN_RE = re.compile(r"[一-鿿]+")


def _tokenize(text: str) -> list[str]:
    toks = _WORD_RE.findall(text.lower())
    # 连接形补充：d_model / multi-head 这类写法在文档里常出现为 dmodel / multihead，
    # 不切合查询就永远漏召（f02 实测踩坑）——分隔符存在时额外产出去除分隔符的合并形
    joined = re.findall(r"[a-z0-9]+(?:[-_][a-z0-9]+)+", text.lower())
    toks.extend(re.sub(r"[-_]", "", t) for t in joined)
    # CJK 二元组：单字 token 全是噪声（"训练成本" 拆成 训/练/成/本 几乎无区分度，
    # f07 实测被 PaLM/GPT-3 论文的噪声邻居压过）——CJK 连续段额外产出 bigram
    for run in _CJK_RUN_RE.findall(text):
        toks.extend(run[i : i + 2] for i in range(len(run) - 1))
    return toks


def chunk_markdown(text: str, paper: str) -> list[Chunk]:
    """md → 块。页码标记优先；页内按空行分段，合并小段、硬切长段。"""
    # 先按页码标记切页（无标记则全文视为 page=None 的单页）
    pages: list[tuple[int | None, str]] = []
    pos = 0
    current_page: int | None = None
    for m in _PAGE_MARK_RE.finditer(text):
        if m.start() > pos:
            pages.append((current_page, text[pos : m.start()]))
        current_page = int(m.group(1))
        pos = m.end()
    if pos < len(text):
        pages.append((current_page, text[pos:]))
    if not pages:
        return []

    chunks: list[Chunk] = []
    for page, body in pages:
        buf = ""
        for para in body.split("\n\n"):
            para = para.strip()
            if not para:
                continue
            if buf and len(buf) + len(para) > CHUNK_MAX_CHARS:
                chunks.extend(_hard_split(buf, paper, page))
                buf = para
            else:
                buf = f"{buf}\n\n{para}" if buf else para
        if buf:
            chunks.extend(_hard_split(buf, paper, page))
    return chunks


def _hard_split(text: str, paper: str, page: int | None) -> list[Chunk]:
    """超长块按行硬切；单行仍超长则按字符硬截（检索宁可块多不可块肥）。"""
    if len(text) <= CHUNK_MAX_CHARS:
        return [Chunk(text, paper, page)]
    out: list[Chunk] = []
    buf = ""
    for line in text.splitlines():
        while len(line) > CHUNK_MAX_CHARS:  # 单行超长：先硬截
            if buf:
                out.append(Chunk(buf, paper, page))
                buf = ""
            out.append(Chunk(line[:CHUNK_MAX_CHARS], paper, page))
            line = line[CHUNK_MAX_CHARS:]
        if buf and len(buf) + len(line) > CHUNK_MAX_CHARS:
            out.append(Chunk(buf, paper, page))
            buf = line
        else:
            buf = f"{buf}\n{line}" if buf else line
    if buf:
        out.append(Chunk(buf, paper, page))
    return out


@dataclass
class BM25Retriever:
    """Okapi BM25（k1=1.5, b=0.75），纯 Python 确定性实现。"""

    k1: float = 1.5
    b: float = 0.75
    chunks: list[Chunk] = field(default_factory=list)
    _tf: list[dict[str, int]] = field(default_factory=list)
    _df: dict[str, int] = field(default_factory=dict)
    _avgdl: float = 0.0

    def index_file(self, path: Path) -> int:
        new = chunk_markdown(path.read_text(encoding="utf-8"), path.stem)
        for c in new:
            tf: dict[str, int] = {}
            for tok in _tokenize(c.text):
                tf[tok] = tf.get(tok, 0) + 1
            for tok in tf:
                self._df[tok] = self._df.get(tok, 0) + 1
            self._tf.append(tf)
        total = sum(sum(tf.values()) for tf in self._tf)
        self._avgdl = total / len(self._tf) if self._tf else 0.0
        self.chunks.extend(new)
        return len(new)

    def search(self, query: str, k: int = 5) -> list[ScoredChunk]:
        n_docs = len(self.chunks)
        if n_docs == 0:
            return []
        scored: list[ScoredChunk] = []
        for i, tf in enumerate(self._tf):
            dl = sum(tf.values()) or 1
            score = 0.0
            for tok in set(_tokenize(query)):
                f = tf.get(tok, 0)
                if f == 0:
                    continue
                df = self._df[tok]
                idf = math.log(1 + (n_docs - df + 0.5) / (df + 0.5))
                score += (
                    idf
                    * f
                    * (self.k1 + 1)
                    / (f + self.k1 * (1 - self.b + self.b * dl / (self._avgdl or 1)))
                )
            if score > 0:
                scored.append(ScoredChunk(self.chunks[i], score))
        scored.sort(key=lambda s: s.score, reverse=True)
        return scored[:k]
