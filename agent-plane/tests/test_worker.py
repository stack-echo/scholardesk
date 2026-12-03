"""worker F1 场景测试：用假 MCP server 跑 lit-workflow/search 全场景，
不依赖真实 arxiv-mcp、Redis、gRPC（那些路径由控制面测试与真实冒烟覆盖）。"""

import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))  # worker.py 在 agent-plane 根

from rw.v1 import task_pb2

from mcp_client import MCPClient
from worker import (
    DataLevelViolation,
    EventSink,
    _call_checked,
    check_data_level,
    parse_search_result,
    run_lit_search,
)

FAKE_SERVER = str(Path(__file__).parent / "fake_mcp_server.py")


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


def test_run_lit_search_full_scene():
    async def main():
        async with MCPClient("fake", f"{sys.executable} {FAKE_SERVER}") as arxiv:
            sink = EventSink("t-f1", "tr-f1")
            result_json = await run_lit_search(make_task(), arxiv, sink)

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

    asyncio.run(main())


def test_result_level_error_detected():
    """结果级错误（isError=True）必须被识别：真实场景里 arxiv-mcp 的 403 就是这种形态。"""

    async def main():
        async with MCPClient("fake", f"{sys.executable} {FAKE_SERVER}") as arxiv:
            sink = EventSink("t-f1", "tr-f1")
            with pytest.raises(RuntimeError, match="HTTP 403"):
                await _call_checked(arxiv, sink, "fail", {})
            tool_events = [
                e for e in sink.events if e.WhichOneof("payload") == "tool_call"
            ]
            assert tool_events[0].tool_call.success is False
            assert "403" in tool_events[0].tool_call.error

    asyncio.run(main())
