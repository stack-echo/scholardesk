"""F8 sync/file-changed 场景测试（issue #24）：文件变更 → 解析 → 索引 → 审计事件流。

验收"丢文件进工作目录 → 自动解析+索引+审计"在单测层的对应物：
注入一条 sync 任务（等价于 watchdog 入队的）→ 断言 md 产出 + 检索器命中 + 事件齐。
真实 fsnotify → 去抖 → 入队段在 #22 已冒烟验证（5 次连存 1 条任务），这里不重复。
"""

import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from desk.v1 import task_pb2

import worker
from integrations import IntegrationHub
from retriever import BM25Retriever
from worker import EventSink, run_sync_file_changed

FAKE_CLI = Path(__file__).parent / "fake_cli.py"


def make_task(path: str, op: str = "create+write"):
    return task_pb2.TaskRequest(
        task_id="t-f8",
        scene="sync",
        action="file-changed",
        args={"path": path, "op": op},
        token_budget=10000,
    )


@pytest.fixture
def env(tmp_path, monkeypatch):
    """铺好：独立 papers 目录 + 全新检索器（清掉模块级单例）+ 假 mineru。"""
    papers = tmp_path / "papers"
    papers.mkdir()
    monkeypatch.setattr(worker, "WORKSPACE_PAPERS", papers)
    monkeypatch.setattr(worker, "_RETRIEVER", BM25Retriever())
    monkeypatch.setattr(worker, "_INDEXED_MD", set())

    registry = tmp_path / "integrations.yaml"
    registry.write_text(
        "integrations:\n"
        "  - name: mineru\n"
        "    kind: cli\n"
        "    status: enabled\n"
        "    data_level_max: L1\n"
        f'    command: "{sys.executable} {FAKE_CLI} parse {{input}} {{output}}"\n'
    )
    return IntegrationHub(registry), papers


def test_pdf_dropped_gets_parsed_indexed_audited(env, tmp_path):
    """验收主路径：丢 PDF → 自动解析（工具事件）→ md 落盘 → 检索器立即可命中。"""
    hub, papers = env
    pdf = tmp_path / "watch" / "new-paper.pdf"
    pdf.parent.mkdir()
    pdf.write_bytes(b"%PDF-fake")

    async def main():
        sink = EventSink("t-f8", "tr")
        result = json.loads(await run_sync_file_changed(make_task(str(pdf)), hub, sink))
        assert result["action"] == "indexed"
        assert result["chunks"] > 0

        # 解析：md 落 papers/，行号已剥
        md = Path(result["md_path"])
        assert md.parent == papers and md.stem == "new-paper"
        assert "Abstract text here." in md.read_text()

        # 索引：检索器同进程立即命中
        hits = worker._default_retriever().search("Abstract text", k=3)
        assert hits and hits[0].chunk.paper == "new-paper"

        # 审计：工具调用事件 + 进度事件都在事件流里（控制面落库的就是它们）
        kinds = [e.WhichOneof("payload") for e in sink.events]
        assert "tool_call" in kinds and "progress" in kinds

    asyncio.run(main())


def test_md_dropped_gets_indexed_directly(env, tmp_path):
    """丢 md（手工解析产物）→ 不经过解析器，直接索引。"""
    hub, _ = env
    md = tmp_path / "watch" / "note.md"
    md.parent.mkdir()
    md.write_text("Trace bench 扰动集采用句子级数字替换。", encoding="utf-8")

    async def main():
        sink = EventSink("t-f8", "tr")
        result = json.loads(await run_sync_file_changed(make_task(str(md)), hub, sink))
        assert result["action"] == "indexed"
        assert not [e for e in sink.events if e.WhichOneof("payload") == "tool_call"]
        hits = worker._default_retriever().search("扰动集", k=3)
        assert hits and hits[0].chunk.paper == "note"

    asyncio.run(main())


def test_index_is_idempotent(env, tmp_path):
    """同一 md 重复触发（去抖漏网的重复事件）不重复索引。"""
    hub, _ = env
    md = tmp_path / "a.md"
    md.write_text("Repeated content about BM25.", encoding="utf-8")

    async def main():
        sink = EventSink("t-f8", "tr")
        r1 = json.loads(await run_sync_file_changed(make_task(str(md)), hub, sink))
        r2 = json.loads(await run_sync_file_changed(make_task(str(md)), hub, sink))
        assert r1["chunks"] > 0 and r2["chunks"] == 0

    asyncio.run(main())


def test_remove_is_noted_not_crash(env, tmp_path):
    """remove 事件：诚实记录，索引移除暂不支持（BM25 无删除）。"""
    hub, _ = env
    md = tmp_path / "gone.md"
    md.write_text("x", encoding="utf-8")

    async def main():
        sink = EventSink("t-f8", "tr")
        result = json.loads(
            await run_sync_file_changed(make_task(str(md), op="remove"), hub, sink)
        )
        assert result["action"] == "noted"

    asyncio.run(main())


def test_non_paper_file_skipped(env, tmp_path):
    hub, _ = env
    j = tmp_path / "data.json"
    j.write_text("{}", encoding="utf-8")

    async def main():
        sink = EventSink("t-f8", "tr")
        result = json.loads(await run_sync_file_changed(make_task(str(j)), hub, sink))
        assert result["action"] == "skipped"

    asyncio.run(main())


def test_gone_file_noted(env, tmp_path):
    """去抖窗口内的短命文件（写入后秒删）：任务到达时文件已消失，不炸。"""
    hub, _ = env

    async def main():
        sink = EventSink("t-f8", "tr")
        result = json.loads(
            await run_sync_file_changed(
                make_task(str(tmp_path / "vanished.pdf")), hub, sink
            )
        )
        assert result["action"] == "noted" and result["reason"] == "file gone"

    asyncio.run(main())


def test_bib_dropped_triggers_cite_verify(env, tmp_path, monkeypatch):
    """ADR-007 停车场落地：.bib 变更 → 增量引用核验（核心段打桩，测调度）。"""
    hub, _ = env
    bib = tmp_path / "watch" / "refs.bib"
    bib.parent.mkdir()
    bib.write_text("@article{x, title={T}, author={A, B}, year={2020}}")

    async def fake_core(path, hub_, sink):
        return {
            "total": 4,
            "verified": 2,
            "mismatch": 1,
            "fabricated": 0,
            "unparseable": 0,
            "unverified": 1,
            "report": "/tmp/r.md",
            "verdicts": [],
        }

    monkeypatch.setattr(worker, "_cite_verify_core", fake_core)

    async def main():
        sink = EventSink("t-f8", "tr")
        result = json.loads(await run_sync_file_changed(make_task(str(bib)), hub, sink))
        assert result["action"] == "cite_verified"
        assert result["verified"] == 2 and result["mismatch"] == 1
        assert result["unverified"] == 1
        kinds = [e.WhichOneof("payload") for e in sink.events]
        assert "progress" in kinds

    asyncio.run(main())


def test_tex_without_refs_skipped_quietly(env, tmp_path, monkeypatch):
    """无论文引用的普通 tex：安静跳过不算失败（watchdog 看到的是全部文件）。"""
    hub, _ = env
    tex = tmp_path / "watch" / "notes.tex"
    tex.parent.mkdir()
    tex.write_text("\\section{Random notes} no bibliography here")

    async def fake_core(path, hub_, sink):
        raise RuntimeError("cite/verify: notes.tex 无参考文献可解析")

    monkeypatch.setattr(worker, "_cite_verify_core", fake_core)

    async def main():
        sink = EventSink("t-f8", "tr")
        result = json.loads(await run_sync_file_changed(make_task(str(tex)), hub, sink))
        assert result["action"] == "skipped"
        assert "无参考文献" in result["reason"]

    asyncio.run(main())
