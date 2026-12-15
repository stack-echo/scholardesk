"""worker F1 场景测试：用假 MCP server 跑 lit-workflow/search 全场景，
不依赖真实 arxiv-mcp、Redis、gRPC（那些路径由控制面测试与真实冒烟覆盖）。"""

import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))  # worker.py 在 agent-plane 根

from desk.v1 import task_pb2

from integrations import IntegrationHub
from worker import (
    DataLevelViolation,
    EventSink,
    check_data_level,
    parse_search_result,
    run_lit_search,
)

FAKE_SERVER = Path(__file__).parent / "fake_mcp_server.py"


def make_hub(tmp_path: Path) -> IntegrationHub:
    registry = tmp_path / "integrations.yaml"
    registry.write_text(
        "integrations:\n"
        "  - name: arxiv-mcp\n"
        "    kind: mcp\n"
        "    status: enabled\n"
        f'    command: "{sys.executable} {FAKE_SERVER}"\n'
    )
    return IntegrationHub(registry)


def make_task(query="graph rag", max_results="3"):
    return task_pb2.TaskRequest(
        task_id="t-f1",
        scene="lit-workflow",
        action="search",
        args={"query": query, "max_results": max_results},
        token_budget=10000,
    )


def test_parse_search_result_json():
    papers = parse_search_result(
        json.dumps([{"id": "2401.12345", "title": "T", "authors": "A"}])
    )
    assert papers[0]["arxiv_id"] == "2401.12345"


def test_parse_search_result_fallback_regex():
    papers = parse_search_result("See 2401.12345v2 and also 2402.99999 for details.")
    ids = {p["arxiv_id"] for p in papers}
    assert ids == {"2401.12345", "2402.99999"}


def test_data_level_check():
    entry = {"name": "x", "data_level_max": "L0"}
    check_data_level(entry, "L0")  # 同级放行
    with pytest.raises(DataLevelViolation):
        check_data_level(entry, "L1")  # 越级拒绝
    check_data_level({"name": "y"}, "L1")  # 未定级默认 L1（§14）
    with pytest.raises(DataLevelViolation):
        check_data_level({"name": "y"}, "L2")  # L2 永不进任何工具


def test_run_lit_search_full_scene(tmp_path):
    async def main():
        hub = make_hub(tmp_path)
        try:
            sink = EventSink("t-f1", "tr-f1")
            result_json = await run_lit_search(make_task(), hub, sink)

            papers = json.loads(result_json)["papers"]
            assert len(papers) == 3
            assert papers[0]["arxiv_id"] == "2401.00001"
            assert papers[0]["title"] == "Graph RAG Survey"
            assert papers[0]["authors"] == "A, B"
            assert papers[0]["path"].endswith(
                "2401.00001.md"
            )  # 真实落盘点（arxiv-mcp 存储）

            kinds = [e.WhichOneof("payload") for e in sink.events]
            # 1 search + 3*(download+read) = 7 次 tool_call，外加 progress
            assert kinds.count("tool_call") == 7
            assert all(
                e.tool_call.success
                for e in sink.events
                if e.WhichOneof("payload") == "tool_call"
            )
            assert sink.events[0].task_id == "t-f1"
        finally:
            await hub.close()

    asyncio.run(main())
