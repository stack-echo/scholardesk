"""F2 parse/pdf 场景测试：假 CLI 扮演 mineru/docling，验证
产物回收、行号剥离、降级留痕——不依赖真实 MinerU（那是冒烟的事）。"""

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from desk.v1 import task_pb2

from integrations import IntegrationHub
from worker import EventSink, run_parse_pdf, strip_line_numbers

FAKE_CLI = Path(__file__).parent / "fake_cli.py"


def make_task(pdf: str, data_level: str | None = None):
    args = {"input": pdf}
    if data_level:
        args["data_level"] = data_level
    return task_pb2.TaskRequest(
        task_id="t-f2", scene="parse", action="pdf", args=args, token_budget=10000
    )


def make_hub(tmp_path: Path, entries: str) -> IntegrationHub:
    registry = tmp_path / "integrations.yaml"
    registry.write_text("integrations:\n" + entries)
    return IntegrationHub(registry)


def test_strip_line_numbers():
    text = "101\nAbstract.\n102\nBody 3.14 inline.\n\n## Section\n104"
    out = strip_line_numbers(text)
    assert "101" not in out and "102" not in out and "\n104" not in out
    assert "3.14" in out  # 正文内数字不动
    assert "Abstract." in out


def test_parse_pdf_success(tmp_path, monkeypatch):
    """主路径：mineru 出活 → md 回收 → 行号剥离 → 落 workspace/papers。"""
    monkeypatch.setattr("worker.WORKSPACE_PAPERS", tmp_path / "papers")
    entries = (
        "  - name: mineru\n"
        "    kind: cli\n"
        "    status: enabled\n"
        "    data_level_max: L1\n"
        f'    command: "{sys.executable} {FAKE_CLI} parse {{input}} {{output}}"\n'
    )

    async def main():
        hub = make_hub(tmp_path, entries)
        sink = EventSink("t-f2", "tr")
        result = json.loads(await run_parse_pdf(make_task("main.pdf"), hub, sink))
        item = result["parsed"][0]
        assert item["engine"] == "mineru"
        assert item["degraded_from"] is None
        md = Path(item["md_path"])
        assert md.name == "main.md" and md.parent == tmp_path / "papers"
        text = md.read_text()
        assert "Abstract text here." in text
        assert "101" not in text.split()  # 行号已剥
        assert "3.14" in text  # 正文数字保留

    asyncio.run(main())


def test_parse_pdf_fallback_leaves_trail(tmp_path, monkeypatch):
    """降级路径：mineru 失败 → docling 出活，审计留 degraded 痕（验收要求）。"""
    monkeypatch.setattr("worker.WORKSPACE_PAPERS", tmp_path / "papers")
    entries = (
        "  - name: mineru\n"
        "    kind: cli\n"
        "    status: enabled\n"
        "    data_level_max: L1\n"
        "    fallback: docling\n"
        f'    command: "{sys.executable} {FAKE_CLI} fail"\n'
        "  - name: docling\n"
        "    kind: cli\n"
        "    status: enabled\n"
        "    data_level_max: L1\n"
        f'    command: "{sys.executable} {FAKE_CLI} parse {{input}} {{output}}"\n'
    )

    async def main():
        hub = make_hub(tmp_path, entries)
        sink = EventSink("t-f2", "tr")
        result = json.loads(await run_parse_pdf(make_task("main.pdf"), hub, sink))
        item = result["parsed"][0]
        assert item["engine"] == "docling"
        assert item["degraded_from"] == "mineru"
        tool_events = [e for e in sink.events if e.WhichOneof("payload") == "tool_call"]
        assert any(
            "degraded: mineru->docling" in e.tool_call.input_summary
            for e in tool_events
        )

    asyncio.run(main())


def test_parse_pdf_l1_accepted_locally(tmp_path, monkeypatch):
    """默认按 L1（在审论文纪律）；本地集成 data_level_max=L1 放行。"""
    monkeypatch.setattr("worker.WORKSPACE_PAPERS", tmp_path / "papers")
    entries = (
        "  - name: mineru\n"
        "    kind: cli\n"
        "    status: enabled\n"
        "    data_level_max: L1\n"
        f'    command: "{sys.executable} {FAKE_CLI} parse {{input}} {{output}}"\n'
    )

    async def main():
        hub = make_hub(tmp_path, entries)
        sink = EventSink("t-f2", "tr")
        # 不显式声明 data_level → 默认 L1 → 本地 L1 集成放行
        result = json.loads(await run_parse_pdf(make_task("x.pdf"), hub, sink))
        assert result["parsed"][0]["engine"] == "mineru"

    asyncio.run(main())
