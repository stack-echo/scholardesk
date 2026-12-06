"""检索层测试：页码切块、BM25 排序、长块硬切。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from retriever import BM25Retriever, chunk_markdown

MD = """<!-- page 1 of 3 -->

Attention mechanisms have become integral. The Transformer uses multi-head attention.

<!-- page 2 of 3 -->

We propose the Transformer, a model architecture eschewing recurrence.
The encoder maps an input sequence to continuous representations.

<!-- page 3 of 3 -->

Experiments on WMT 2014 English-to-German show 28.4 BLEU.
"""


def test_chunk_tracks_page_markers():
    chunks = chunk_markdown(MD, "1706.03762")
    assert chunks, "should produce chunks"
    pages = {c.page for c in chunks}
    assert pages == {1, 2, 3}
    for c in chunks:
        assert c.paper == "1706.03762"
        assert "<!--" not in c.text  # 页码标记本身不进块文本


def test_chunk_without_markers_page_none():
    chunks = chunk_markdown("Just some text\n\nwithout markers.", "doc")
    assert all(c.page is None for c in chunks)


def test_bm25_ranks_relevant_first():
    r = BM25Retriever()
    r.index_file(_write_tmp(MD))
    hits = r.search("What BLEU score on WMT English-to-German?", k=1)
    assert hits[0].chunk.page == 3  # 答案在第 3 页块
    assert hits[0].score > 0


def test_bm25_no_hit_returns_empty():
    r = BM25Retriever()
    r.index_file(_write_tmp(MD))
    assert r.search("zzz qqq nonexistent", k=3) == []


def test_hard_split_long_paragraph():
    long_para = "word " * 500  # ~2500 chars，无空行
    chunks = chunk_markdown(long_para, "doc")
    assert len(chunks) > 1
    assert all(len(c.text) <= 800 + 200 for c in chunks)  # 硬切允许行级溢出余量


def _write_tmp(text: str) -> Path:
    import tempfile

    p = Path(tempfile.mkdtemp()) / "paper.md"
    p.write_text(text)
    return p
