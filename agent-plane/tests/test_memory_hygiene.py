"""F10 记忆治理测试（issue #42，ADR-005）。

验收锚点：检测确定性（不打 LLM）；提案批准前原文一字不动；批准后条目移除、
索引重建、审计日志落盘；信息保留率——apply 后独特内容一条不丢。
"""

import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import memory
import memory_hygiene as mh


@pytest.fixture
def mem_dir(tmp_path):
    d = tmp_path / "memory"
    memory.write_entry("评审准则", "判据① watchdog 检出率 ≥95%。", "c1", memory_dir=d)
    memory.write_entry("评审准则", "判据① watchdog 检出率 ≥95%。", "c1", memory_dir=d)
    return d


def test_parse_entries(mem_dir):
    entries = mh.parse_entries(mem_dir)
    assert len(entries) == 2
    assert entries[0].file == "topics/评审准则.md"
    assert entries[0].title == "c1"
    # 精确重复 hash 相同
    assert entries[0].hash == entries[1].hash


def test_detect_exact_duplicate(mem_dir):
    entries = mh.parse_entries(mem_dir)
    exact, near = mh.detect_duplicates(entries)
    assert len(exact) == 1  # 保留最早一条，后一条提案移除
    assert exact[0]["action"] == "remove_entry"
    assert "exact-duplicate-of" in exact[0]["reason"]
    assert near == []


def test_detect_drift(mem_dir):
    memory.write_entry(
        "实验配置", "扰动集共 40 条，judge 用 qwen-max。", "v1", memory_dir=mem_dir
    )
    memory.write_entry(
        "实验配置", "扰动集共 42 条，judge 用 qwen-max。", "v2", memory_dir=mem_dir
    )
    drift = mh.detect_drift(mh.parse_entries(mem_dir))
    assert len(drift) == 1
    assert drift[0]["action"] == "review"
    assert {tuple(o["values"]) for o in drift[0]["occurrences"]} == {("40",), ("42",)}


def test_detect_stale(mem_dir):
    entries = mh.parse_entries(mem_dir)
    now = time.time()
    # 手工构造一条 60 天前的老条目（标题与数字均无后续引用）
    memory.write_entry(
        "旧结论",
        "过时的基线 acc 55.5，已被淘汰。",
        "stale",
        memory_dir=mem_dir,
        now=now - 60 * 86400,
    )
    entries = mh.parse_entries(mem_dir)
    flags = mh.detect_stale(entries, stale_days=30, now=now)
    assert len(flags) == 1
    assert flags[0]["kind"] == "stale"
    assert flags[0]["age_days"] >= 59
    # 刚写的条目不过期
    assert not any("c1" in f.get("entry", "") for f in flags)


def test_stale_cited_not_flagged(mem_dir):
    now = time.time()
    memory.write_entry(
        "老事实",
        "关键数字 987 已被后续确认。",
        "old",
        memory_dir=mem_dir,
        now=now - 60 * 86400,
    )
    memory.write_entry(
        "新引用",
        "沿用结论：987 依然成立。",
        "cite",
        memory_dir=mem_dir,
        now=now,
    )
    flags = mh.detect_stale(mh.parse_entries(mem_dir), stale_days=30, now=now)
    assert flags == []  # 被引用（数字被复述）的老条目不标记


def test_proposal_idempotent_scan(mem_dir):
    r1 = mh.run_scan(mem_dir)
    assert r1["entries"] == 2
    assert r1["exact_duplicates"] == 1
    assert Path(r1["proposal_path"]).exists()
    # 提案里带幂等 id
    assert r1["proposals"][0]["id"]


def test_apply_requires_approval(mem_dir):
    proposal = mh.run_scan(mem_dir)["proposals"][0]
    before = (mem_dir / proposal["file"]).read_text(encoding="utf-8")
    record = mh.apply_proposal(mem_dir, proposal, approved=False)
    assert record["applied"] is False
    # 批准前原文一字不动
    assert (mem_dir / proposal["file"]).read_text(encoding="utf-8") == before


def test_apply_removes_and_logs(mem_dir):
    proposal = mh.run_scan(mem_dir)["proposals"][0]
    record = mh.apply_proposal(mem_dir, proposal, approved=True)
    assert record["applied"] is True

    text = (mem_dir / proposal["file"]).read_text(encoding="utf-8")
    assert text.count("判据① watchdog 检出率") == 1  # 只剩最早一条
    # 索引确定性重建
    index = (mem_dir / "MEMORY.md").read_text(encoding="utf-8")
    assert "1 条" in index
    # append-only 审计日志
    log = (mem_dir / "hygiene-log.jsonl").read_text(encoding="utf-8")
    rec = json.loads(log.strip())
    assert rec["proposal_id"] == proposal["id"] and rec["approved"] is True


def test_apply_review_action_rejected(mem_dir):
    record = mh.apply_proposal(
        mem_dir,
        {"action": "review", "file": "topics/x.md", "head": "## h"},
        approved=True,
    )
    assert record["applied"] is False
    assert "review" in record["reason"]


def test_scene_routing(tmp_path, monkeypatch):
    """memory/hygiene-scan 与 memory/hygiene-apply 走 run_scene 路由可达（HITL 闭环）。"""
    import asyncio

    from desk.v1 import task_pb2

    import worker
    from worker import EventSink

    d = tmp_path / "memory"
    monkeypatch.setattr(worker, "WORKSPACE_MEMORY", d)
    memory.write_entry("t", "重复内容：两条相同。", "dup", memory_dir=d)
    memory.write_entry("t", "重复内容：两条相同。", "dup", memory_dir=d)

    def make_task(action, args):
        return task_pb2.TaskRequest(
            task_id="t-hyg",
            scene="memory",
            action=action,
            args=args,
            token_budget=10000,
        )

    async def main():
        sink = EventSink("t-hyg", "tr")
        scan = json.loads(
            await worker.run_scene(
                make_task("hygiene-scan", {"stale_days": "30"}), None, sink, None, ""
            )
        )
        assert scan["exact_duplicates"] == 1
        p = scan["proposals"][0]
        # 未批准 → 不执行
        deny = json.loads(
            await worker.run_scene(
                make_task(
                    "hygiene-apply",
                    {"file": p["file"], "head": p["head"], "approved": "false"},
                ),
                None,
                sink,
                None,
                "",
            )
        )
        assert deny["applied"] is False
        # 批准 → 执行
        allow = json.loads(
            await worker.run_scene(
                make_task(
                    "hygiene-apply",
                    {"file": p["file"], "head": p["head"], "approved": "true"},
                ),
                None,
                sink,
                None,
                "",
            )
        )
        assert allow["applied"] is True

    asyncio.run(main())
    text = (d / "topics" / "t.md").read_text(encoding="utf-8")
    assert text.count("重复内容") == 1  # 无损：只剩一条
    assert (d / "hygiene-log.jsonl").exists()
