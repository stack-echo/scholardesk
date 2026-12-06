#!/usr/bin/env python3
"""OmniDocBench 50 页子集 × MinerU（issue #44，W3 L3 欠债补考）。

两阶段：
  --parse   抽样 50 页（seed 42）→ mineru 逐页解析 → predictions.jsonl（慢，后台跑）
  --score   predictions.jsonl + GT → End2EndEvaluator（evalscope 官方评分器）→ 报告

对照口径说明（诚实注记）：官方榜单跑的是 OmniDocBench 981 页全量+特定版本；
我们是 50 页随机子集+本机 MinerU 4.3.0，数字只作量级对照，不做精确排名声明。

运行（仓库根目录）：
  evals/.venv/bin/python evals/run_omnidoc_bench.py --parse   # 需要 mineru server 就绪
  evals/.venv/bin/python evals/run_omnidoc_bench.py --score
"""

from __future__ import annotations

import argparse
import base64
import json
import random
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SAMPLE_N = 50
SEED = 42
WORK = Path("evals/omnidoc")  # gitignore 外的中间产物目录（页面图 + 预测）
PRED = WORK / "predictions.jsonl"


def load_dataset():
    from datasets import load_dataset

    return load_dataset("ouyanglinke/OmniDocBench_tsv", split="train")


def cmd_parse() -> None:
    ds = load_dataset()
    idx = random.Random(SEED).sample(range(len(ds)), SAMPLE_N)
    WORK.mkdir(parents=True, exist_ok=True)

    done = set()
    if PRED.exists():
        done = {json.loads(line)["idx"] for line in PRED.open()}

    with PRED.open("a", encoding="utf-8") as out:
        for n, i in enumerate(idx):
            if i in done:
                continue
            rec = ds[i]
            png = WORK / f"page-{i}.png"
            if not png.exists():
                png.write_bytes(base64.b64decode(rec["image"]))
            t0 = time.time()
            with tempfile.TemporaryDirectory(prefix=f"odb-{i}-") as tmp:
                out_path = Path(tmp) / f"page-{i}.md"
                # 图片输入不支持 -p 页码参数（仅 PDF），probe 实测踩坑
                cmd = ["mineru", "parse", str(png), "-o", str(out_path)]
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
                md = ""
                if out_path.is_file():
                    md = out_path.read_text(encoding="utf-8")
                else:  # 兜底：产物目录形态（与 worker 的 rglob 逻辑同款）
                    mds = sorted(
                        Path(tmp).rglob("*.md"), key=lambda p: p.stat().st_mtime
                    )
                    if mds:
                        md = mds[-1].read_text(encoding="utf-8")
            ok = bool(md.strip()) and proc.returncode == 0
            out.write(
                json.dumps({"idx": i, "md": md, "ok": ok}, ensure_ascii=False) + "\n"
            )
            out.flush()
            print(
                f"[{n + 1}/{SAMPLE_N}] page {i}: {'ok' if ok else 'FAIL'} "
                f"({time.time() - t0:.0f}s, {len(md)} chars)",
                flush=True,
            )


def cmd_score() -> None:
    from evalscope.benchmarks.omnidoc_bench.legacy.end2end_eval import End2EndEvaluator

    ds = load_dataset()
    preds = {json.loads(line)["idx"]: json.loads(line) for line in PRED.open()}
    if len(preds) < SAMPLE_N:
        sys.exit(f"预测不足：{len(preds)}/{SAMPLE_N}，先跑 --parse")

    references, predictions = [], []
    for i in sorted(preds):
        references.append(json.loads(ds[i]["answer"]))
        predictions.append(preds[i]["md"])

    metrics = {
        "text_block": {"metric": ["Edit_dist", "BLEU", "METEOR"]},
        "display_formula": {"metric": ["Edit_dist"]},
        "table": {"metric": ["TEDS", "Edit_dist"]},
        "reading_order": {"metric": ["Edit_dist"]},
    }
    t0 = time.time()
    result = End2EndEvaluator(
        prediction=predictions,
        reference=references,
        metrics=metrics,
        match_method="quick_match",
    ).score()

    lines = [
        f"# OmniDocBench 50 页子集 × MinerU 4.3.0（{time.strftime('%Y-%m-%d')}，issue #44）",
        "",
        f"- 抽样：seed={SEED}，{SAMPLE_N}/981 页；评分器：evalscope End2EndEvaluator（quick_match）",
        f"- 解析成功率：{sum(1 for p in preds.values() if p['ok'])}/{SAMPLE_N}",
        "",
        "| 指标 | 值 |",
        "|---|---|",
    ]
    for k, v in sorted(result.items()):
        lines.append(f"| {k} | {v:.4f} |" if isinstance(v, float) else f"| {k} | {v} |")
    lines += [
        "",
        "对照口径：官方榜单是 981 页全量+特定版本；本表是 50 页随机子集+本机 4.3.0，",
        "只作量级对照，不做精确排名声明。",
    ]
    out = f"evals/reports/omnidoc-mineru-{time.strftime('%Y-%m-%d')}.md"
    Path(out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"评分耗时 {time.time() - t0:.0f}s，报告 → {out}")
    print("\n".join(lines))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["parse", "score"])
    args = ap.parse_args()
    {"parse": cmd_parse, "score": cmd_score}[args.mode.replace("--", "")]()
