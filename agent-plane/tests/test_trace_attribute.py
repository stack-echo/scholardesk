"""F4 溯源归属测试（issue #27，ADR-006）：阶梯为确定性代码；
LLM 只在多候选时出现——用 fake judge 计数断言"唯一命中零 LLM"。"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from tracelib import attribute_value


def _mk(run_id: str, fp: str, line: int, vt: str, vr: float, ctx: str = "") -> dict:
    return {
        "task_id": "t",
        "run_id": run_id,
        "file_path": fp,
        "line_no": line,
        "value_text": vt,
        "value_real": vr,
        "context": ctx,
    }


def _match(method: str, *sources: dict) -> dict:
    return {"method": method, "sources": list(sources)}


class FakeBackend:
    """脚本化的 query_fn / judge_fn：按调用序列返回预置应答，并记录调用次数。"""

    def __init__(
        self, query_replies: list[list[dict]], judge_reply: dict | None = None
    ):
        self.query_replies = list(query_replies)
        self.judge_reply = judge_reply
        self.query_calls: list[tuple[float, float, bool]] = []
        self.judge_calls = 0

    async def query(self, value: float, rel_tol: float, derived: bool) -> list[dict]:
        self.query_calls.append((value, rel_tol, derived))
        return self.query_replies.pop(0) if self.query_replies else []

    async def judge(self, vt: str, vr: float, matches: list[dict]) -> dict | None:
        self.judge_calls += 1
        return self.judge_reply


def test_unique_hit_zero_llm():
    """唯一命中：零 LLM（判据③的核心构造证据）。"""
    be = FakeBackend([[_match("value", _mk("run-a", "exp/eval.log", 5, "28.4", 28.4))]])
    a = asyncio.run(attribute_value("28.4", 28.4, 3, be.query, be.judge))
    assert a.status == "attributed" and a.method == "tight"
    assert a.confidence == 1.0 and a.sources[0]["file_path"] == "exp/eval.log"
    assert be.judge_calls == 0 and len(be.query_calls) == 1


def test_multi_candidate_llm_judgment():
    """多候选：LLM 归属判断介入一次，选择越界则 ambiguous。"""
    cands = [
        _match("value", _mk("run-a", "a.log", 1, "0.85", 0.85)),
        _match("value", _mk("run-b", "b.log", 2, "0.85", 0.85)),
    ]
    be = FakeBackend(
        [cands],
        judge_reply={"index": 1, "confidence": 0.9, "reason": "run-b 是正式评测"},
    )
    a = asyncio.run(attribute_value("0.85", 0.85, 7, be.query, be.judge))
    assert a.status == "attributed" and a.method == "tight-llm"
    assert a.sources[0]["run_id"] == "run-b" and a.confidence == 0.9
    assert be.judge_calls == 1

    be2 = FakeBackend([cands], judge_reply={"index": 5})  # 越界
    a2 = asyncio.run(attribute_value("0.85", 0.85, 7, be2.query, be2.judge))
    assert a2.status == "ambiguous" and len(a2.sources) == 2  # 候选全保留交人审

    be3 = FakeBackend([cands], judge_reply=None)  # LLM 输出不可解析
    a3 = asyncio.run(attribute_value("0.85", 0.85, 7, be3.query, be3.judge))
    assert a3.status == "ambiguous"


def test_ladder_widen_then_derived_then_untraceable():
    """阶梯顺序钉死：紧容差 miss → 放宽命中；全 miss → 派生；再 miss → untraceable。"""
    # 紧容差 miss，放宽命中
    be = FakeBackend(
        [[], [_match("value", _mk("run-a", "a.log", 1, "0.4123", 0.4123))]]
    )
    a = asyncio.run(attribute_value("0.4124", 0.4124, 1, be.query, be.judge))
    assert a.status == "attributed" and a.method == "widened"
    assert [c[1] for c in be.query_calls] == [1e-6, 1e-4]  # 容差阶梯顺序

    # 直查两级都 miss，派生命中
    be = FakeBackend(
        [
            [],
            [],
            [
                _match(
                    "derived-sum",
                    _mk("run-a", "a.log", 1, "0.4", 0.4),
                    _mk("run-a", "a.log", 2, "0.29", 0.29),
                )
            ],
        ]
    )
    a = asyncio.run(attribute_value("0.69", 0.69, 1, be.query, be.judge))
    assert a.status == "attributed" and a.method == "derived"
    assert len(a.sources) == 2  # 派生命中携带两个来源
    assert be.query_calls[2][2] is True  # 第三次查询 derived=True

    # 三级全 miss → untraceable
    be = FakeBackend([[], [], []])
    a = asyncio.run(attribute_value("9.99", 9.99, 1, be.query, be.judge))
    assert a.status == "untraceable" and a.method == "none"
    assert be.judge_calls == 0 and len(be.query_calls) == 3


def test_verdict_parse():
    """_parse_verdict：容忍 markdown 包裹与噪声；坏输出返回 None。"""
    import worker

    assert (
        worker._parse_verdict('{"index": 0, "confidence": 0.8, "reason": "ok"}')[
            "index"
        ]
        == 0
    )
    assert (
        worker._parse_verdict('```json\n{"index": 2, "confidence": 0.5}\n```')["index"]
        == 2
    )
    assert worker._parse_verdict("无法判断") is None
    assert worker._parse_verdict('{"confidence": 0.5}') is None  # 缺 index
    assert worker._parse_verdict('{"index": "x"}') is None
