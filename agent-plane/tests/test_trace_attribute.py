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
    # 候选异值（同值等价类的选择会被压到 0.6 警示层，见下方专门测试）
    cands = [
        _match("value", _mk("run-a", "a.log", 1, "0.85", 0.85)),
        _match("value", _mk("run-b", "b.log", 2, "0.8504", 0.8504)),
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
        [
            [],
            [
                _match(
                    "value",
                    _mk("run-a", "a.log", 1, "0.4123", 0.4123, ctx="train loss row"),
                )
            ],
        ]
    )
    a = asyncio.run(
        attribute_value("0.4124", 0.4124, 1, "train loss 0.4124", be.query, be.judge)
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
    """index=-1（诚实拒判）与解析失败必须区分开（#28 走通发现混记丢诊断信息）。

    候选用异值：同值等价类在 #33 第三轮起走等价兜底（attributed 警示层），
    语义冲突拒判的 ambiguous 语义由异值候选承载。
    """
    cands = [
        _match("value", _mk("run-a", "a.log", 1, "0.85", 0.85)),
        _match("value", _mk("run-b", "b.log", 2, "0.8504", 0.8504)),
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


def test_tolerance_hit_zero_overlap_downgraded():
    """修复B（#33 抽检根因2）：容差带内近似命中 + 零上下文重叠 → ambiguous。
    复刻抽检 [11]：草稿 0.466（OOG 相似度）唯一命中 Macro F1=46.65%（0.4665 容差内）。"""
    be = FakeBackend(
        [
            [
                _match(
                    "value",
                    _mk(
                        "run-a",
                        "train.log",
                        118,
                        "46.65%",
                        0.4665,
                        "Macro F1 = 46.65% | PR-AUC = 49.06%",
                    ),
                )
            ]
        ]
    )
    a = asyncio.run(
        attribute_value(
            "0.466",
            0.466,
            81,
            "median OOG similarity 0.466; AUROC 0.835 for separation",
            be.query,
            be.judge,
        )
    )
    assert a.status == "ambiguous" and "近似值" in a.reason and a.confidence == 0.0
    assert be.judge_calls == 0


def test_derived_hit_zero_overlap_exempt():
    """派生命中豁免修复B降级：操作数与草稿零词汇重叠是合法模式
    （trace-bench d3 实证：真身 2294×0.2 的上下文是中文"实体数"）。"""
    be = FakeBackend(
        [
            [],  # tight miss
            [],  # widened miss
            [
                _match(
                    "derived-ratio",
                    _mk("run-a", "a.log", 1, "2,294", 2294.0, "实体数 2294"),
                    _mk("run-a", "<ratio>", 0, "0.2", 0.2, "分割比例常数"),
                )
            ],
        ]
    )
    a = asyncio.run(
        attribute_value(
            "459",
            459.0,
            1,
            "The letter claimed 459 test identities",
            be.query,
            be.judge,
        )
    )
    assert a.status == "attributed" and a.method == "derived"
    assert a.confidence == 0.6 and "零重叠" in a.reason


def test_judge_pick_source_self_check():
    """修复D（#33 抽检根因4）：裁判所选候选的来源值与目标不符 → 出处自证失败降级。
    复刻抽检 [14]：132 被判到不含 132 的进度条行（66.0M 是乘积因子不是出处）。
    （修复F 后小候选集也打分排序：good 的上下文含草稿词 "median" 排 [0]，
    bad 零重叠排 [1]——裁判选 [1]=bad 才触发自证失败。）"""
    bad = _match(
        "value", _mk("run-a", "a.log", 330, "66.0", 66.0, "66.0M/108M progress")
    )
    good = _match("value", _mk("run-b", "b.log", 2, "132", 132.0, "median 132 ms"))
    be = FakeBackend(
        [[bad, good]],
        judge_reply={"index": 1, "confidence": 0.9, "reason": "选错候选"},
    )
    a = asyncio.run(
        attribute_value("132", 132.0, 86, "median 132 ms latency", be.query, be.judge)
    )
    assert a.status == "ambiguous" and "自证失败" in a.reason

    # 裁判选对（来源值与目标相符）→ 正常 attributed
    be2 = FakeBackend(
        [[bad, good]],
        judge_reply={"index": 0, "confidence": 0.9, "reason": "选对"},
    )
    a2 = asyncio.run(
        attribute_value("132", 132.0, 86, "median 132 ms latency", be2.query, be2.judge)
    )
    assert a2.status == "attributed" and a2.sources[0]["file_path"] == "b.log"


def test_derived_refusal_untraceable():
    """修复E（#33 复检 d7）：派生阶段裁判拒判 → untraceable（拒判语义是
    "无有效出处"，此时前两级已无直接命中，等价于没找到）。
    复刻 d7：1840 不在日志，23×80 巧合乘积被裁判否决。"""
    cands = [
        _match(
            "derived-product",
            _mk("run-a", "a.log", 1, "23", 23.0, "23:5x 时间戳"),
            _mk("run-a", "b.log", 2, "80.00", 80.0, "K3=80.00"),
        ),
        _match(
            "derived-scale",
            _mk("run-a", "a.log", 1, "23", 23.0, "23:5x 时间戳"),
            _mk("run-a", "<constant>", 0, "80", 80.0, "整数倍常数"),
        ),
    ]
    be = FakeBackend(
        [[], [], cands],  # tight/widened miss → derived hits
        judge_reply={"index": -1, "confidence": 0, "reason": "候选均为日志时间戳/常数"},
    )
    a = asyncio.run(
        attribute_value(
            "1840",
            1840.0,
            12,
            "Molecule-disjoint training used 1840 identities",
            be.query,
            be.judge,
        )
    )
    assert a.status == "untraceable" and a.method == "derived"
    assert a.sources == [] and "否决" in a.reason


def test_direct_refusal_still_ambiguous():
    """修复E边界：非派生阶段（直接命中）裁判拒判仍是 ambiguous——值确实
    存在于日志，语义冲突是真歧义，交人审（不升级为 untraceable）。
    候选用异值（同值等价类走等价兜底，见 test_judge_rejection_equivalence_fallback）。"""
    cands = [
        _match("value", _mk("run-a", "a.log", 1, "0.85", 0.85)),
        _match("value", _mk("run-b", "b.log", 2, "0.8504", 0.8504)),
    ]
    be = FakeBackend(
        [cands],
        judge_reply={"index": -1, "confidence": 0, "reason": "gallery 都对不上"},
    )
    a = asyncio.run(attribute_value("0.85", 0.85, 7, "acc 0.85", be.query, be.judge))
    assert a.status == "ambiguous" and "拒判" in a.reason


def test_rank_small_set_scored():
    """修复F（#33 复检 d3 翻转根因）：候选 ≤top_k 时同样打分排序——
    大操作数 ratio（真身 2294×0.2）必须压过小操作数 scale 噪声（27×17），
    排序质量与候选数量无关。"""
    from tracelib import rank_candidates

    scale = _match(
        "derived-scale",
        _mk(
            "run-a", "eval_matrix_run4.log", 18, "27", 27.0, "eval_matrix run @ T21:32"
        ),
        _mk("run-a", "<constant>", 0, "17", 17.0, "整数倍常数"),
    )
    ratio = _match(
        "derived-ratio",
        _mk("run-a", "decimer_qt3045_eval.log", 15, "2,294", 2294.0, "实体数 2294"),
        _mk("run-a", "<ratio>", 0, "0.2", 0.2, "分割比例常数"),
    )
    # Go 推送顺序：scale 在前；两边与草稿词汇均零重叠 → bonus 决胜
    ranked = rank_candidates(
        "The letter also claimed 459 test identities.", [scale, ratio]
    )
    assert ranked[0]["sources"][0]["file_path"] == "decimer_qt3045_eval.log"
    assert len(ranked) == 2


# ---- #33 复检第三轮：巧合命中的确定性前置过滤 ----


def test_int_form_rejects_decimal_source():
    """整数形态草稿值只接受近整数源值：17 不得归属 "Loss: 17.0022"。"""
    be = FakeBackend(
        [
            [
                _match(
                    "value",
                    _mk(
                        "run-a",
                        "train.log",
                        20,
                        "17.0022",
                        17.0022,
                        ctx="epoch loss row",
                    ),
                )
            ]
        ]
    )
    a = asyncio.run(
        attribute_value("17", 17.0, 1, "blur kernel 17 extreme", be.query, be.judge)
    )
    assert a.status == "untraceable"  # 直接两级被滤、派生无候选
    assert be.judge_calls == 0


def test_int_form_accepts_integer_source():
    """整数对整数不受影响：2151 → "2151" 正常归属。"""
    be = FakeBackend(
        [
            [
                _match(
                    "value",
                    _mk(
                        "run-a",
                        "train.log",
                        5,
                        "2151",
                        2151.0,
                        ctx="aligned chemical entities pool",
                    ),
                )
            ]
        ]
    )
    a = asyncio.run(
        attribute_value(
            "2,151", 2151.0, 1, "chemical entities pool 2151", be.query, be.judge
        )
    )
    assert a.status == "attributed" and a.confidence == 1.0


def test_unit_guard_rejects_percent_candidate():
    """草稿单位 s/ms/GB 时剔除百分数候选："0.72 s" 不得归属 "72.25%"。"""
    be = FakeBackend(
        [
            [
                _match(
                    "value",
                    _mk(
                        "run-a", "eval.log", 201, "72.25%", 0.7225, ctx="graph r@10 row"
                    ),
                )
            ]
        ]
    )
    a = asyncio.run(
        attribute_value(
            "0.72", 0.72, 1, "clean images mean 0.72 s median", be.query, be.judge
        )
    )
    assert a.status == "untraceable"
    assert be.judge_calls == 0


def test_unit_guard_passes_nonpercent_candidate():
    """单位守卫只挡百分数：带 s 的草稿值仍可归属非百分来源。"""
    be = FakeBackend(
        [
            [
                _match(
                    "value",
                    _mk(
                        "run-a",
                        "eval.log",
                        9,
                        "0.72",
                        0.72,
                        ctx="clean latency seconds row",
                    ),
                )
            ]
        ]
    )
    a = asyncio.run(
        attribute_value(
            "0.72", 0.72, 1, "clean latency mean 0.72 s", be.query, be.judge
        )
    )
    assert a.status == "attributed"


def test_small_int_zero_overlap_skips_judge():
    """小整数多候选全零重叠 → ambiguous 且不消耗裁判调用。"""
    srcs = [
        _match(
            "value",
            _mk("run-a", f"t{i}.log", 11, "10", 10.0, ctx=f"stage one epochs {i}"),
        )
        for i in range(3)
    ]
    be = FakeBackend([srcs], judge_reply={"index": 0, "confidence": 0.9, "reason": "x"})
    a = asyncio.run(
        attribute_value("10", 10.0, 1, "latency about 10 ms on gpu", be.query, be.judge)
    )
    assert a.status == "ambiguous"
    assert be.judge_calls == 0


def test_judge_low_confidence_treated_as_rejection():
    """裁判低置信（<0.5）选择按拒判处理：直接阶段 → ambiguous。

    候选用异值：同值等价类的低置信选择走等价兜底（attributed 警示层），
    本测试钉的是"候选可区分但裁判拿不准"的 ambiguous 语义。
    """
    be = FakeBackend(
        [
            [
                _match(
                    "value",
                    _mk("run-a", "a.log", 1, "77.01%", 0.7701, ctx="eval row alpha"),
                ),
                _match(
                    "value",
                    _mk("run-a", "b.log", 2, "77.04%", 0.7704, ctx="eval row beta"),
                ),
            ]
        ],
        judge_reply={"index": 0, "confidence": 0.4, "reason": "无法区分"},
    )
    a = asyncio.run(
        attribute_value(
            "77.01%", 0.7701, 1, "noise extreme alpha beta", be.query, be.judge
        )
    )
    assert a.status == "ambiguous" and "拒判" in a.reason


def test_unique_hit_few_terms_gets_warning():
    """唯一命中但草稿行提不出有效术语（表格行）→ 按零重叠处理：conf 0.6 警示。"""
    be = FakeBackend(
        [
            [
                _match(
                    "value",
                    _mk(
                        "run-a", "a.log", 265, "80.08%", 0.8008, ctx="macro pr-auc row"
                    ),
                )
            ]
        ]
    )
    a = asyncio.run(
        attribute_value(
            "80.08%", 0.8008, 1, "5 (Moderate) & 81.15 & 80.08 \\", be.query, be.judge
        )
    )
    assert a.status == "attributed" and a.confidence == 0.6
    assert "零重叠" in a.reason


def test_judge_rejection_equivalence_fallback():
    """等价类兜底：裁判拒判但全部候选值精确相等 → 取首位代表，conf 0.6 警示层。"""
    cands = [
        _match("value", _mk("run-a", "a.log", 1, "86.57%", 0.8657, ctx="eval row one")),
        _match("value", _mk("run-a", "b.log", 2, "86.57%", 0.8657, ctx="eval row two")),
    ]
    be = FakeBackend(
        [cands],
        judge_reply={"index": -1, "confidence": 0, "reason": "语义等价无法唯一确定"},
    )
    a = asyncio.run(
        attribute_value(
            "86.57%", 0.8657, 1, "clean query set accuracy", be.query, be.judge
        )
    )
    assert a.status == "attributed" and a.confidence == 0.6
    assert "等价" in a.reason


def test_judge_rejection_mixed_values_stays_ambiguous():
    """候选值不全等（跨刻度/容差带混合）→ 兜底不适用，照常 ambiguous。"""
    cands = [
        _match("value", _mk("run-a", "a.log", 1, "83.45%", 0.8345, ctx="eval row one")),
        _match("value", _mk("run-a", "b.log", 2, "83.50%", 0.8350, ctx="eval row two")),
    ]
    be = FakeBackend(
        [cands], judge_reply={"index": -1, "confidence": 0, "reason": "跨刻度不吻合"}
    )
    a = asyncio.run(
        attribute_value("0.835", 0.835, 1, "oog similarity median", be.query, be.judge)
    )
    assert a.status == "ambiguous" and "拒判" in a.reason


def test_judge_pick_equivalence_class_capped():
    """同值等价类的裁判选择压 conf 0.6 警示层（seed37 [7] 实证：等价行间
    裁判没有值层面判别证据，任何选择都只是代表行）。"""
    cands = [
        _match("value", _mk("run-a", "a.log", 1, "88.43%", 0.8843, ctx="eval row one")),
        _match("value", _mk("run-b", "b.log", 2, "88.43%", 0.8843, ctx="eval row two")),
    ]
    be = FakeBackend(
        [cands], judge_reply={"index": 0, "confidence": 0.9, "reason": "语义吻合"}
    )
    a = asyncio.run(
        attribute_value(
            "88.43%", 0.8843, 1, "pristine eval row one", be.query, be.judge
        )
    )
    assert a.status == "attributed" and a.confidence == 0.6
    assert "等价" in a.reason
