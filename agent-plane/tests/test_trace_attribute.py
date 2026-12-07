"""F4 溯源归属测试（issue #27，ADR-006）：阶梯为确定性代码；
LLM 只在多候选时出现——用 fake judge 计数断言"唯一命中零 LLM"。"""

import asyncio
import json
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

    async def query(
        self,
        value: float,
        rel_tol: float,
        derived: bool,
        context_terms: list[str] | None = None,
    ) -> list[dict]:
        self.query_calls.append((value, rel_tol, derived))
        return self.query_replies.pop(0) if self.query_replies else []

    async def judge(self, vt: str, vr: float, matches: list[dict]) -> dict | None:
        self.judge_calls += 1
        return self.judge_reply


def test_unique_hit_zero_llm():
    """唯一命中：零 LLM（判据③的核心构造证据）。"""
    be = FakeBackend(
        [
            [
                _match(
                    "value",
                    _mk("run-a", "exp/eval.log", 5, "28.4", 28.4, "final bleu 28.4"),
                )
            ]
        ]
    )
    a = asyncio.run(
        attribute_value("28.4", 28.4, 3, "bleu 28.4 on test", be.query, be.judge)
    )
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
    a = asyncio.run(
        attribute_value("0.85", 0.85, 7, "accuracy 0.85 achieved", be.query, be.judge)
    )
    assert a.status == "attributed" and a.method == "tight-llm"
    assert a.sources[0]["run_id"] == "run-b" and a.confidence == 0.9
    assert be.judge_calls == 1

    be2 = FakeBackend([cands], judge_reply={"index": 5})  # 越界
    a2 = asyncio.run(
        attribute_value("0.85", 0.85, 7, "accuracy 0.85 achieved", be2.query, be2.judge)
    )
    assert a2.status == "ambiguous" and len(a2.sources) == 2 and "越界" in a2.reason

    be3 = FakeBackend([cands], judge_reply=None)  # LLM 输出不可解析
    a3 = asyncio.run(
        attribute_value("0.85", 0.85, 7, "accuracy 0.85 achieved", be3.query, be3.judge)
    )
    assert a3.status == "ambiguous" and "不可解析" in a3.reason


def test_ladder_widen_then_derived_then_untraceable():
    """阶梯顺序钉死：紧容差 miss → 放宽命中；全 miss → 派生；再 miss → untraceable。"""
    # 紧容差 miss，放宽命中
    be = FakeBackend(
        [[], [_match("value", _mk("run-a", "a.log", 1, "0.4123", 0.4123))]]
    )
    a = asyncio.run(
        attribute_value("0.4124", 0.4124, 1, "loss 0.4124", be.query, be.judge)
    )
    assert a.status == "attributed" and a.method == "widened"
    # 舍入容差（4 位小数 ≈1.2e-4）取代固定 1e-6，阶梯仍按递增顺序
    tols = [c[1] for c in be.query_calls]
    assert len(tols) == 2 and tols[0] > 1e-6 and tols[1] >= tols[0]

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
    a = asyncio.run(
        attribute_value("0.69", 0.69, 1, "total loss 0.69", be.query, be.judge)
    )
    assert a.status == "attributed" and a.method == "derived"
    assert len(a.sources) == 2  # 派生命中携带两个来源
    assert be.query_calls[2][2] is True  # 第三次查询 derived=True

    # 三级全 miss → untraceable
    be = FakeBackend([[], [], []])
    a = asyncio.run(attribute_value("9.99", 9.99, 1, "metric 9.99", be.query, be.judge))
    assert a.status == "untraceable" and a.method == "none"
    assert be.judge_calls == 0 and len(be.query_calls) == 3


def test_unique_hit_zero_overlap_warns():
    """同值异义护栏：唯一命中但上下文零重叠 → 降置信 0.6 + 警示（仍零 LLM）。"""
    be = FakeBackend(
        [
            [
                _match(
                    "value",
                    _mk("run-a", "train.log", 9, "77.37%", 0.7737, "PR-AUC = 77.37%"),
                )
            ]
        ]
    )
    a = asyncio.run(
        attribute_value(
            "77.37%",
            0.7737,
            3,
            "reaches 77.37% exact-match accuracy",
            be.query,
            be.judge,
        )
    )
    assert a.status == "attributed" and a.confidence == 0.6 and "零重叠" in a.reason
    assert be.judge_calls == 0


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


def test_refusal_vs_parse_failure():
    """index=-1（诚实拒判）与解析失败必须区分开（#28 走通发现混记丢诊断信息）。"""
    cands = [
        _match("value", _mk("run-a", "a.log", 1, "0.85", 0.85)),
        _match("value", _mk("run-b", "b.log", 2, "0.85", 0.85)),
    ]
    be = FakeBackend(
        [cands],
        judge_reply={
            "index": -1,
            "confidence": 0,
            "reason": "两个候选的 gallery 都对不上",
        },
    )
    a = asyncio.run(attribute_value("0.85", 0.85, 7, "acc 0.85", be.query, be.judge))
    assert a.status == "ambiguous" and "拒判" in a.reason and "gallery" in a.reason


def test_candidate_prerank():
    """候选爆炸时本地预排序截断：语义相关候选排前，只送 top_k 给裁判。"""
    from tracelib import rank_candidates

    noise = [
        _match("value", _mk("r", f"n{i}.log", i, "1", 1.0, "some noise"))
        for i in range(30)
    ]
    good = _match(
        "value", _mk("r", "eval.log", 9, "1", 1.0, "accuracy improvement over baseline")
    )
    matches = noise + [good]
    ranked = rank_candidates("accuracy gain of 1 point", matches)
    assert len(ranked) == 10
    assert ranked[0]["sources"][0]["file_path"] == "eval.log"


def test_context_terms_extraction():
    from tracelib import context_terms

    terms = context_terms("KGC-CLIP reaches 77.37% on the degraded benchmark")
    assert "kgc-clip" in terms and "degraded" in terms and "benchmark" in terms
    assert "the" not in terms and "on" not in terms
    assert not any(t.isdigit() for t in terms)


def test_bounded_attributions_truncates_ambiguous():
    """issue #48 ①：ambiguous 候选超 MAX_RESULT_SOURCES 截断并带计数标记。"""
    from tracelib import Attribution
    from worker import MAX_RESULT_SOURCES, bounded_attributions

    many_sources = [
        {
            "file_path": f"log{i}.txt",
            "line_no": i,
            "value_text": "1",
            "value_real": 1.0,
            "context": "",
            "run_id": "r",
            "task_id": "t",
        }
        for i in range(MAX_RESULT_SOURCES + 10)
    ]
    att = Attribution(
        value_text="1",
        value_real=1.0,
        draft_line=1,
        status="ambiguous",
        method="widened",
        sources=many_sources,
        confidence=0,
        reason="multi",
    )
    out = bounded_attributions([att])
    assert len(out[0]["sources"]) == MAX_RESULT_SOURCES
    assert out[0]["sources_truncated"] == MAX_RESULT_SOURCES + 10

    few = Attribution(
        value_text="2",
        value_real=2.0,
        draft_line=2,
        status="attributed",
        method="tight",
        sources=many_sources[:1],
        confidence=1,
        reason="",
    )
    out2 = bounded_attributions([few])
    assert "sources_truncated" not in out2[0]


def test_lifecycle_truncates_huge_result():
    """issue #48 ②：result_json 超字节上限换截断标记对象（合法 JSON）。"""
    from worker import MAX_EVENT_RESULT_BYTES, EventSink

    sink = EventSink("t", "tr")
    huge = "x" * (MAX_EVENT_RESULT_BYTES + 100)
    sink.lifecycle("DONE", "big", huge)
    ev = sink.events[0].lifecycle
    parsed = json.loads(ev.result_json)
    assert parsed["__truncated__"] is True
    assert parsed["original_bytes"] == len(huge.encode("utf-8"))
    assert len(ev.result_json.encode("utf-8")) < MAX_EVENT_RESULT_BYTES + 5000

    # 小结果原样保留（不触发截断）
    sink2 = EventSink("t", "tr")
    small = json.dumps({"a": 1})
    sink2.lifecycle("DONE", "ok", small)
    assert json.loads(sink2.events[0].lifecycle.result_json) == {"a": 1}
