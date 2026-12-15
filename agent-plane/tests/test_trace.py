"""F4 tracelib 测试（issue #26）：抽取/比对零 token——本文件不 mock 任何 LLM，
因为 tracelib 根本不 import LLM 相关模块（零 token 由构造保证）。"""

import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from desk.v1 import task_pb2

from tracelib import extract_from_text, normalize, numbers_equal, scan_dir
from worker import EventSink, run_trace_scan


def test_normalize_variants():
    assert normalize("92.4%") == pytest.approx(0.924)
    assert normalize("1,024") == pytest.approx(1024.0)
    assert normalize("3.2e-4") == pytest.approx(0.00032)
    assert normalize("-7") == pytest.approx(-7.0)
    assert normalize("0.85") == pytest.approx(0.85)
    assert normalize("abc") is None
    assert normalize("") is None


def test_numbers_equal_tolerance():
    assert numbers_equal(0.924, 0.924)
    assert numbers_equal(92.4, 92.4)
    assert not numbers_equal(0.924, 0.925)
    assert numbers_equal(0.0, 0.0)  # 绝对地板：0 附近不退化
    assert not numbers_equal(0.0, 1e-9)


def test_extract_with_locator(tmp_path):
    log = "epoch 1: loss=0.693\nepoch 2: loss=0.412, acc 87.5%\nbleu: 28.4\n"
    entries = extract_from_text(log, "exp/train.log", "run-1")
    by_text = {e.value_text: e for e in entries}
    assert by_text["0.693"].line_no == 1
    assert by_text["87.5%"].value_real == pytest.approx(0.875)
    assert by_text["87.5%"].line_no == 2
    assert "epoch 2" in by_text["87.5%"].context  # 行内上下文作 locator
    assert by_text["28.4"].line_no == 3
    assert all(e.run_id == "run-1" and e.file_path == "exp/train.log" for e in entries)


def test_extract_skips_non_numbers():
    entries = extract_from_text("no numbers here\nversion x.y.z\n", "f.txt", "r")
    assert entries == []


def test_scan_dir_filters_exts_and_sets_run_id(tmp_path):
    (tmp_path / "a.log").write_text("loss=0.5\n", encoding="utf-8")
    (tmp_path / "b.csv").write_text("k,1.5\n", encoding="utf-8")
    (tmp_path / "c.bin").write_bytes(b"\x00\x01")  # 不在白名单，跳过
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "d.txt").write_text("v 42\n", encoding="utf-8")

    entries = scan_dir(tmp_path)
    files = {Path(e.file_path).name for e in entries}
    assert files == {"a.log", "b.csv", "d.txt"}  # 递归 + 白名单
    assert all(e.run_id.startswith("mtime-") for e in entries)  # 默认 run_id

    entries = scan_dir(tmp_path, run_id="exp-2026-12-06")
    assert all(e.run_id == "exp-2026-12-06" for e in entries)  # 显式覆盖


def test_trace_scan_scene_zero_llm(tmp_path):
    """trace/scan 场景端到端（不碰 hub/LLM）：entries 进 result_json。"""
    (tmp_path / "train.log").write_text("final bleu 28.4\n", encoding="utf-8")

    async def main():
        sink = EventSink("t-f4", "tr")
        task = task_pb2.TaskRequest(
            task_id="t-f4",
            scene="trace",
            action="scan",
            args={"path": str(tmp_path), "run_id": "r1"},
            token_budget=10000,
        )
        result = json.loads(await run_trace_scan(task, None, sink))  # hub 用不到
        assert result["count"] >= 1
        hit = [e for e in result["entries"] if e["value_text"] == "28.4"]
        assert hit and hit[0]["run_id"] == "r1"
        assert hit[0]["line_no"] == 1
        # 零 LLM 的构造证据：事件流里没有任何 tool_call/token_usage
        kinds = {e.WhichOneof("payload") for e in sink.events}
        assert kinds == {"progress"}

    asyncio.run(main())
