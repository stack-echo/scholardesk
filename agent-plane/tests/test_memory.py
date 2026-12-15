"""memory/write + memory/recall 场景测试（issue #23）。

验收标准：跨会话能召回上一轮结论。测试里"跨会话"= 两次独立 run_scene 调用、
全新 EventSink、召回侧从磁盘现建索引（不共享任何进程内存态）。
不打 LLM、不经集成——记忆场景是纯确定性的。
"""

import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from desk.v1 import task_pb2

import memory
import worker
from worker import EventSink, run_memory_recall, run_memory_write


def make_task(action: str, args: dict[str, str]):
    return task_pb2.TaskRequest(
        task_id="t-mem",
        scene="memory",
        action=action,
        args=args,
        token_budget=10000,
    )


@pytest.fixture
def mem_dir(tmp_path, monkeypatch):
    d = tmp_path / "memory"
    monkeypatch.setattr(worker, "WORKSPACE_MEMORY", d)
    return d


def test_slugify():
    assert memory.slugify("LoRA Survey 笔记") == "lora-survey-笔记"
    assert memory.slugify("  trace/bench v2 ") == "trace-bench-v2"
    assert memory.slugify("!!!") == "misc"


def test_write_appends_and_rebuilds_index(mem_dir):
    async def main():
        sink = EventSink("t-mem", "tr")
        r1 = json.loads(
            await run_memory_write(
                make_task(
                    "write",
                    {
                        "topic": "LoRA Survey",
                        "content": "LoRA 微调显存约为全量的 1/3。",
                    },
                ),
                None,
                sink,
            )
        )
        r2 = json.loads(
            await run_memory_write(
                make_task(
                    "write",
                    {
                        "topic": "LoRA Survey",
                        "content": "QLoRA 进一步用 4bit 量化底座。",
                    },
                ),
                None,
                sink,
            )
        )
        return r1, r2

    r1, r2 = asyncio.run(main())
    assert r1["entries"] == 1 and r2["entries"] == 2

    topic_file = mem_dir / "topics" / "lora-survey.md"
    text = topic_file.read_text(encoding="utf-8")
    assert "LoRA 微调显存" in text and "QLoRA" in text  # append-only：两条都在

    index = (mem_dir / "MEMORY.md").read_text(encoding="utf-8")
    assert "LoRA Survey" in index and "2 条" in index
    # 索引层纪律：只导航，不复制条目正文（全量注入的是索引，不是 topics）
    assert "QLoRA 进一步用 4bit 量化底座" not in index


def test_cross_session_recall(mem_dir):
    """验收：会话 A 写入结论 → 会话 B（全新 sink）按词召回到该结论。"""

    async def main():
        # 会话 A：写入
        sink_a = EventSink("t-mem-a", "tr-a")
        await run_memory_write(
            make_task(
                "write",
                {
                    "topic": "trace-bench",
                    "content": "扰动集采用句子级数字替换，共 40 条，judge 用 qwen-max。",
                    "title": "扰动集设计定案",
                },
            ),
            None,
            sink_a,
        )
        # 会话 B：全新 sink，召回（索引从磁盘现建，无进程态）
        sink_b = EventSink("t-mem-b", "tr-b")
        return json.loads(
            await run_memory_recall(
                make_task("recall", {"query": "扰动集 judge 选型"}), None, sink_b
            )
        )

    result = asyncio.run(main())
    assert result["hits"], "跨会话应召回到上一轮写入的结论"
    top = result["hits"][0]
    assert top["topic"] == "trace-bench"
    assert "qwen-max" in top["text"]


def test_recall_empty_on_unrelated_query(mem_dir):
    async def main():
        sink = EventSink("t-mem", "tr")
        await run_memory_write(
            make_task("write", {"topic": "a", "content": "BLEU 28.4 on WMT."}),
            None,
            sink,
        )
        return json.loads(
            await run_memory_recall(
                make_task("recall", {"query": "zzz qqq nonexistent"}), None, sink
            )
        )

    assert asyncio.run(main())["hits"] == []


def test_recall_empty_memory_dir(mem_dir):
    """还没有任何记忆时召回不炸，返回空。"""
    result = asyncio.run(
        run_memory_recall(
            make_task("recall", {"query": "anything"}), None, EventSink("t", "tr")
        )
    )
    assert json.loads(result)["hits"] == []


def test_scene_routing(mem_dir):
    """memory/write 与 memory/recall 走 run_scene 路由可达。"""

    async def main():
        sink = EventSink("t-mem", "tr")
        await worker.run_scene(
            make_task("write", {"topic": "路由", "content": "场景路由可达性验证。"}),
            None,
            sink,
            None,
            "",
        )
        result = json.loads(
            await worker.run_scene(
                make_task("recall", {"query": "可达性"}), None, sink, None, ""
            )
        )
        assert result["hits"] and "可达性" in result["hits"][0]["text"]

    asyncio.run(main())
