#!/usr/bin/env python3
"""lit-qa-bench 基线运行器（F3，评测设计 §3.1）。

用法：python3 evals/run_qa_bench.py
产出：evals/reports/qa-baseline-YYYY-MM-DD.{json,md}

口径（诚实标注）：
- 拒答正确率：确定性（negative 题型就该拒答）
- 出处命中率：引用的 (paper,page) 在检索证据内的比例——自动代理指标，
  人工判定仍是金标准（评测设计 §2 的≥80% 目标最终以人工为准）
- gold 关键词命中率：弱代理（答案正确率的 judge 评审在 qwen key 就位后补）
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "agent-plane"))
sys.path.insert(0, str(REPO / "agent-plane" / "gen"))

from desk.v1 import task_pb2  # noqa: E402

from integrations import IntegrationHub  # noqa: E402
from worker import EventSink, run_qa_ask  # noqa: E402

BENCH = REPO / "evals" / "lit-qa-bench" / "bench.jsonl"
REPORTS = REPO / "evals" / "reports"


def load_env() -> None:
    env = REPO / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            if "=" in line and not line.startswith("#"):
                k, _, v = line.partition("=")
                import os

                os.environ.setdefault(k.strip(), v.strip())


def gold_hit(answer: str, gold: str) -> bool:
    """弱代理：gold 的数字 token 全命中 + 其余 token ≥50% 命中。
    CJK 长词按 bigram 拆开算重合（"分类任务第一名" vs 答案 "分类竞赛第一名"
    这类同义改写不该全灭——r2 实测误杀）。仍是下界代理：正确率金标准是
    judge/人工（评测设计 §2），本指标只看趋势。"""
    tokens = re.findall(r"[\d.,]+%?|[A-Za-z][\w.-]{2,}|[一-鿿]+", gold)
    keys: list[str] = []
    for t in tokens:
        if re.fullmatch(r"[一-鿿]+", t) and len(t) > 2:
            keys.extend(t[i : i + 2] for i in range(len(t) - 1))
        elif len(t) > 1:
            keys.append(t)
    if not keys:
        return False
    numeric = [t for t in keys if re.fullmatch(r"[\d.,]+%?", t)]
    other = [t for t in keys if t not in numeric]
    low = answer.lower()
    if any(t.lower().rstrip("%") not in low for t in numeric):
        return False
    hits = sum(1 for t in other if t.lower() in low)
    return not other or hits / len(other) >= 0.5


async def main() -> None:
    load_env()
    hub = IntegrationHub(REPO / "integrations.yaml")
    items = [
        json.loads(line) for line in BENCH.read_text().splitlines() if line.strip()
    ]
    results = []
    total_in = total_out = 0

    for item in items:
        task = task_pb2.TaskRequest(
            task_id=f"bench-{item['id']}",
            scene="qa",
            action="ask",
            args={"question": item["question"], "data_level": "L0"},
            token_budget=20000,
        )
        sink = EventSink(task.task_id, "bench")
        out = json.loads(await run_qa_ask(task, hub, sink))
        for ev in sink.events:
            if ev.WhichOneof("payload") == "token_usage":
                total_in += ev.token_usage.input_tokens
                total_out += ev.token_usage.output_tokens

        if item["type"] == "negative":
            correct = out["refused"]
            cite_ok = None
        else:
            correct = not out["refused"] and gold_hit(
                out["answer"], item["gold_answer"]
            )
            cited = len(out["citations"])
            cite_ok = len(out["citations_supported"]) / cited if cited else 0.0
        results.append(
            {**item, "response": out, "correct": correct, "cite_hit": cite_ok}
        )
        print(
            f"{item['id']}: correct={correct} cite_hit={cite_ok} refused={out['refused']}"
        )

    await hub.close()

    answered = [r for r in results if r["type"] != "negative"]
    negatives = [r for r in results if r["type"] == "negative"]
    cited_total = sum(len(r["response"]["citations"]) for r in answered)
    supported_total = sum(len(r["response"]["citations_supported"]) for r in answered)
    summary = {
        "date": str(date.today()),
        "bench": "lit-qa-bench v1 (20 条: 事实8/定位6/否定6)",
        "model": "deepseek-chat",
        "n": len(results),
        "refusal_accuracy": sum(r["correct"] for r in negatives) / len(negatives),
        "answer_keyword_hit": sum(r["correct"] for r in answered) / len(answered),
        "citation_hit_rate": (supported_total / cited_total) if cited_total else None,
        "tokens": {"input": total_in, "output": total_out},
    }

    REPORTS.mkdir(parents=True, exist_ok=True)
    stem = REPORTS / f"qa-baseline-{date.today()}"
    stem.with_suffix(".json").write_text(
        json.dumps({"summary": summary, "items": results}, ensure_ascii=False, indent=2)
    )
    md = ["# lit-qa-bench 基线报告", ""]
    md += [f"- 日期/模型：{summary['date']} / {summary['model']}"]
    md += [
        f"- 拒答正确率：{summary['refusal_accuracy']:.0%}（{len(negatives)} 条否定型）"
    ]
    md += [
        f"- 答案关键词命中率（弱代理）：{summary['answer_keyword_hit']:.0%}（{len(answered)} 条）"
    ]
    ch = summary["citation_hit_rate"]
    md += [
        f"- 出处命中率（自动代理）：{f'{ch:.0%}' if ch is not None else 'N/A'}（{supported_total}/{cited_total}）"
    ]
    md += [
        f"- token 消耗：in={total_in}, out={total_out}",
        "",
        "| id | 题型 | 正确 | 出处命中 | 拒答 |",
        "|---|---|---|---|---|",
    ]
    for r in results:
        md.append(
            f"| {r['id']} | {r['type']} | {'✅' if r['correct'] else '❌'} | "
            f"{r['cite_hit'] if r['cite_hit'] is not None else '-'} | {r['response']['refused']} |"
        )
    stem.with_suffix(".md").write_text("\n".join(md) + "\n")
    print("\n== 汇总 ==")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"报告: {stem}.md / .json")


if __name__ == "__main__":
    asyncio.run(main())
