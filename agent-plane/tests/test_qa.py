"""F3 qa/ask 场景测试：假 LLM（monkeypatch APIIntegration.call）验证
证据过滤（数据分级块级下推）、出处核验、拒答——不打真实 API。"""

import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from desk.v1 import task_pb2

import integrations
import worker
from integrations import (
    CallResult,
    DataLevelViolation,
    IntegrationHub,
)
from retriever import BM25Retriever
from worker import EventSink, extract_citations, is_refusal, run_qa_ask

PAPER_MD = """<!-- page 1 of 2 -->

The Transformer achieves 28.4 BLEU on WMT 2014 English-to-German.

<!-- page 2 of 2 -->

Multi-head attention allows attending to different positions.
"""

REGISTRY = """  - name: deepseek
    kind: api
    status: enabled
    data_level_max: L0
    base_url: "https://fake.local"
    model: fake-model
    api_key_env: FAKE_KEY
"""


def make_task(question: str, data_level: str = "L0"):
    return task_pb2.TaskRequest(
        task_id="t-f3",
        scene="qa",
        action="ask",
        args={"question": question, "data_level": data_level},
        token_budget=10000,
    )


@pytest.fixture
def env(tmp_path, monkeypatch):
    """铺好：论文目录（带 levels.yaml）+ 检索器 + 假 deepseek。"""
    papers = tmp_path / "papers"
    papers.mkdir()
    (papers / "1706.03762.md").write_text(PAPER_MD)
    (papers / "secret.md").write_text("Top secret in-review content about bleu.")
    (papers / "levels.yaml").write_text("levels:\n  1706.03762: L0\n  secret: L1\n")
    monkeypatch.setattr(worker, "WORKSPACE_PAPERS", papers)

    retriever = BM25Retriever()
    retriever.index_file(papers / "1706.03762.md")
    retriever.index_file(papers / "secret.md")
    monkeypatch.setattr(worker, "_RETRIEVER", retriever)

    hub = IntegrationHub(_write_registry(tmp_path))
    calls = []

    async def fake_call(self, tool, args):
        calls.append(args)
        return CallResult(
            "Transformer 在 WMT 2014 En-De 上达到 28.4 BLEU [1706.03762 p.1]。",
            (100, 20),
        )

    monkeypatch.setattr(integrations.APIIntegration, "call", fake_call)
    monkeypatch.setenv("FAKE_KEY", "sk-fake")
    return hub, calls


def _write_registry(tmp_path: Path) -> Path:
    p = tmp_path / "integrations.yaml"
    p.write_text("integrations:\n" + REGISTRY)
    return p


def test_extract_citations():
    assert extract_citations("见 [1706.03762 p.1] 和 [bert]") == [
        ("1706.03762", 1),
        ("bert", None),
    ]


def test_is_refusal():
    assert is_refusal("INSUFFICIENT_EVIDENCE")
    assert not is_refusal("28.4 BLEU [1706.03762 p.1]")


def test_qa_answer_with_supported_citation(env):
    hub, calls = env

    async def main():
        sink = EventSink("t-f3", "tr")
        result = json.loads(await run_qa_ask(make_task("WMT BLEU?"), hub, sink))
        assert result["refused"] is False
        assert result["citations"] == [{"paper": "1706.03762", "page": 1}]
        assert result["citations_supported"] == [{"paper": "1706.03762", "page": 1}]
        assert result["evidence"], "检索应命中证据块"
        assert len(calls) == 1  # 调了一次 LLM
        # token 用量事件进了 sink（invoke 第四件事）
        assert any(e.WhichOneof("payload") == "token_usage" for e in sink.events)

    asyncio.run(main())


def test_qa_l0_task_never_sees_l1_paper(env):
    """L0 任务的证据里绝不混入 L1 在审论文（块级过滤）。"""
    hub, calls = env

    async def main():
        sink = EventSink("t-f3", "tr")
        result = json.loads(await run_qa_ask(make_task("bleu secret?"), hub, sink))
        assert all(e["paper"] != "secret" for e in result["evidence"])
        # 发给 LLM 的 prompt 里也不许出现 L1 内容
        if calls:
            prompt = str(calls[0]["messages"])
            assert "Top secret" not in prompt

    asyncio.run(main())


def test_qa_refuses_without_llm_when_no_evidence(env):
    """检索零命中 → 直接拒答，不调 LLM（确定性拒答，零成本）。"""
    hub, calls = env

    async def main():
        sink = EventSink("t-f3", "tr")
        result = json.loads(
            await run_qa_ask(make_task("zzz qqq nonexistent term?"), hub, sink)
        )
        assert result["refused"] is True
        assert result["answer"] == "INSUFFICIENT_EVIDENCE"
        assert len(calls) == 0

    asyncio.run(main())


def test_qa_default_l1_denied_by_api_gate(env):
    """不显式声明数据级 → 默认 L1 → deepseek(L0) 门禁拒绝（§14 在 API 边界生效）。"""
    hub, _ = env

    async def main():
        sink = EventSink("t-f3", "tr")
        task = task_pb2.TaskRequest(
            task_id="t-f3",
            scene="qa",
            action="ask",
            args={"question": "WMT BLEU?"},  # 无 data_level → 默认 L1
            token_budget=10000,
        )
        with pytest.raises(DataLevelViolation):
            await run_qa_ask(task, hub, sink)

    asyncio.run(main())


def test_paper_levels_merge_workspace_overrides_repo(tmp_path, monkeypatch):
    """声明源（repo paper_levels.yaml）与本地覆盖（workspace levels.yaml）合并：
    后者 wins，但绝不能短路前者——2026-12-07 判据④ 假达标事故的回归保护。"""
    import worker

    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "integrations.yaml").write_text("integrations: []\n")
    (repo_dir / "paper_levels.yaml").write_text(
        "levels:\n  1706.03762: L0\n  1810.04805: L0\n"
    )
    monkeypatch.setattr(worker, "REGISTRY_PATH", repo_dir / "integrations.yaml")

    papers = tmp_path / "papers"
    papers.mkdir()
    (papers / "levels.yaml").write_text("levels:\n  1706.03762: L2\n  my-draft: L1\n")

    merged = worker._load_paper_levels(papers)
    assert merged["1706.03762"] == "L2"  # workspace 覆盖声明源
    assert merged["1810.04805"] == "L0"  # 声明源不被短路（原 bug：整个丢失）
    assert merged["my-draft"] == "L1"
