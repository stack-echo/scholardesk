"""F6b claim-引用匹配测试（issue #32，ADR-007）。judge 网络层不覆盖（归场景冒烟）。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import citeclaims
from citeclaims import Claim

TEX_SAMPLE = r"""
\section{Related Work}
Contrastive learning has shown strong results \cite{chen2020simclr}.
CLIP learns visual models from natural language supervision \cite{radford2021clip}.
Recent work \cite{li2022blip,li2021align} bootstraps vision-language pre-training.
Short \cite{x}.
\begin{thebibliography}{9}
\bibitem{x} something with \cite{fake} inside bibliography.
\end{thebibliography}
"""


def test_extract_claims_basic(tmp_path):
    p = tmp_path / "main.tex"
    p.write_text(TEX_SAMPLE)
    claims = citeclaims.extract_claims(p)
    keys = [c.key for c in claims]
    assert "chen2020simclr" in keys
    assert "radford2021clip" in keys
    # 多 key cite 组展开为两条
    assert "li2022blip" in keys and "li2021align" in keys
    # 参考文献表里的 \cite 不是论断
    assert "fake" not in keys
    # 论断句不含 LaTeX 命令残留
    c = next(x for x in claims if x.key.endswith("2021clip"))
    assert "\\cite" not in c.sentence and "\\section" not in c.sentence
    assert c.line_no > 0


def test_extract_claims_skips_too_short(tmp_path):
    p = tmp_path / "main.tex"
    p.write_text(TEX_SAMPLE)
    claims = citeclaims.extract_claims(p)
    assert "x" not in [c.key for c in claims]  # "Short \cite{x}." 不足 20 字符


def test_match_library_by_arxiv_id(tmp_path):
    papers = tmp_path / "papers"
    papers.mkdir()
    (papers / "2103.00020.md").write_text("# Learning Transferable Visual Models\n")
    (papers / "1706.03762.md").write_text("# Attention Is All You Need\n")

    class E:
        arxiv_id = "2103.00020"
        title = "anything"

    assert citeclaims.match_library(E(), papers) == "2103.00020"


def test_match_library_by_title_fallback(tmp_path):
    papers = tmp_path / "papers"
    papers.mkdir()
    (papers / "1909.01066.md").write_text(
        "# RoBERTa: A Robustly Optimized BERT Pretraining Approach\n"
    )

    class E:
        arxiv_id = None
        title = "RoBERTa: A Robustly Optimized BERT Pretraining Approach"

    assert citeclaims.match_library(E(), papers) == "1909.01066"

    class E2:
        arxiv_id = None
        title = "Completely Unrelated Title That Matches Nothing"

    assert citeclaims.match_library(E2(), papers) is None


def test_parse_judge_verdict_whitelist():
    assert (
        citeclaims.parse_judge_verdict(
            '{"verdict": "supported", "confidence": 0.9, "evidence": "x"}'
        )["verdict"]
        == "supported"
    )
    # 非法 verdict 拒收
    assert (
        citeclaims.parse_judge_verdict('{"verdict": "great", "confidence": 1}') is None
    )
    # 低置信降级为 weak（#33 修复L 同款纪律）
    v = citeclaims.parse_judge_verdict('{"verdict": "supported", "confidence": 0.3}')
    assert v["verdict"] == "weak" and v["low_confidence"]
    assert citeclaims.parse_judge_verdict("not json at all") is None


def test_render_match_report():
    claims = [
        citeclaims.ClaimVerdict(
            Claim("k1", "CLIP learns visual models from text.", 5),
            "supported",
            paper="2103.00020",
            confidence=0.9,
            evidence="we train a model...",
        ),
        citeclaims.ClaimVerdict(
            Claim("k2", "X cures everything.", 9), "not_in_library"
        ),
    ]
    md = citeclaims.render_match_report(claims, "main.tex", "2026-12-09-130000")
    assert "支撑：1" in md and "未核验（不在库）：1" in md
    assert "2103.00020" in md


def test_library_headings_skips_pseudocode(tmp_path):
    """冒烟实测：docling 产出的 md 里伪代码注释行 "# image_encoder - ..."
    抢在真标题（## 级）前面——标题提取必须跨层级且跳过伪代码形态。"""
    papers = tmp_path / "papers"
    papers.mkdir()
    (papers / "2103.00020.md").write_text(
        "## Learning Transferable Visual Models From Natural Language Supervision\n\n"
        "text\n\n# image_encoder - ResNet # text_encoder - CBOW\n"
    )
    (papers / "codeonly.md").write_text("# x - y # z - w\n")
    h = citeclaims.library_headings(papers)
    assert h["2103.00020"].startswith("Learning Transferable")
    assert h["codeonly"] == ""


def test_judge_evidence_must_be_in_one_shown_chunk():
    import json

    from retriever import Chunk, ScoredChunk

    hits = [
        ScoredChunk(Chunk("We encode\n graphs.", "p", 3), 0.9),
        ScoredChunk(Chunk("Other data. See x_{i}.", "p", 4), 0.8),
    ]

    def check(quote, confidence=0.8):
        answer = json.dumps(
            {"verdict": "supported", "confidence": confidence, "evidence": quote}
        )
        return citeclaims.check_judge_evidence(answer, hits)

    assert check("We encode graphs.")["page"] == 3
    assert check("See x_{i}.")["page"] == 4
    assert check("Other data.", 0.2)["verdict"] == "weak"
    assert check("graphs. Other data.") is None
    assert check("Different evidence.") is None
    assert check(" ") is None
    assert check(None) is None
    for invalid in ("nan", -1, 2, None, "oops", True):
        assert check("We encode graphs.", invalid) is None


def test_match_checks_new_and_cached_evidence(tmp_path, monkeypatch):
    import asyncio
    import json
    from unittest.mock import AsyncMock

    from desk.v1 import task_pb2

    import worker
    from integrations import CallResult

    monkeypatch.setattr(worker, "__file__", str(tmp_path / "agent-plane" / "worker.py"))
    papers = tmp_path / "workspace" / "papers"
    papers.mkdir(parents=True)
    monkeypatch.setattr(worker, "WORKSPACE_PAPERS", papers)
    (papers / "p.md").write_text(
        "# Learning from graphs\n\n<!-- page 7 of 9 -->\nWe encode graphs directly."
    )
    (tmp_path / "refs.bib").write_text("@article{g, title={Learning from graphs}}")
    path = tmp_path / "main.tex"
    path.write_text(
        r"We encode graphs directly \cite{g}."
        "\n"
        r"Completely unrelated keywords \cite{g}."
    )
    task = task_pb2.TaskRequest(scene="cite", action="match", args={"path": str(path)})
    sink = worker.EventSink("t", "tr")
    hub = AsyncMock()
    fake = '{"verdict":"supported","confidence":0.9,"evidence":"Invented text."}'
    real = '{"verdict":"supported","confidence":0.9,"evidence":"We encode graphs directly."}'

    def match():
        return json.loads(asyncio.run(worker.run_cite_match(task, hub, sink)))

    hub.invoke.return_value = CallResult(fake)
    first = match()
    assert first["unverified"] == 2 and first["judges"] == 1
    report = Path(first["report"]).read_text()
    assert "Invented text." not in report and "未检索到证据片段" in report
    assert not list(worker._cite_cache_dir().glob("judge-*.txt"))

    hub.invoke.return_value = CallResult(real)
    second = match()
    assert second["supported"] == second["unverified"] == 1
    assert "p.7 We encode graphs directly." in Path(second["report"]).read_text()
    assert match()["judges"] == 0
    cached = next(worker._cite_cache_dir().glob("judge-*.txt"))
    cached.write_text(fake)
    assert match()["judges"] == 1
    assert cached.read_text() == real
