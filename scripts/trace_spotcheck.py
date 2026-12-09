#!/usr/bin/env python3
"""溯源准确率抽检（issue #33）：从溯源报告中随机抽 N 个数字，收集人工核对证据。

协议（预注册于报告头，结果不好看也不改）：
- 总体：溯源报告的 verdict 行（--report 指定）
- 抽样：random.seed(--seed)（首检用 33=issue 编号），不放回抽样，可复现
- 证据收集（纯确定性，零 token）：
  * 草稿上下文：draft-results.tex 中该数字所在行（判断渲染语义的依据）
  * attributed：直接读出处 file:line 原文 + 全语料字面搜索（含逗号/百分/÷100 变体）
  * ambiguous：全语料字面搜索，列出全部命中
  * untraceable：全语料字面搜索（含 ÷100 归一化变体），验证"确实没有"还是漏判
- verdict 对错由人（复核者）按证据判断，脚本只取证不下结论

用法：python3 scripts/trace_spotcheck.py [--seed 34] [--report <报告路径>] [--sample 20] > /tmp/spotcheck-evidence.md
"""

from __future__ import annotations

import argparse
import random
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DEFAULT_REPORT = REPO / "workspace" / "reports" / "trace-report-2026-12-07-143208.md"
DRAFT = REPO / "workspace" / "f4-bench" / "draft-results.tex"
LOGS = REPO / "workspace" / "f4-bench" / "logs"

ROW_RE = re.compile(
    r"^\| (?P<val>[^|]+) \| (?P<status>attributed|ambiguous|untraceable) \| (?P<src>[^|]+) \|$"
)
SRC_RE = re.compile(r"`(?P<file>[^:`]+):(?P<line>\d+)`")


def parse_report(report: Path) -> list[dict]:
    rows = []
    for line in report.read_text(encoding="utf-8").splitlines():
        m = ROW_RE.match(line.strip())
        if m:
            rows.append(
                {
                    "value": m.group("val").strip(),
                    "status": m.group("status"),
                    "source": m.group("src").strip(),
                }
            )
    return rows


def draft_contexts(value: str) -> list[str]:
    """草稿中含该数字的行（可能多行）。"""
    hits = []
    needle = value.replace(",", "")
    for i, line in enumerate(DRAFT.read_text(encoding="utf-8").splitlines(), 1):
        if value in line or (needle and needle in line.replace(",", "")):
            hits.append(f"L{i}: {line.strip()[:180]}")
    return hits[:3]


def literal_hits(value: str) -> list[str]:
    """全语料字面搜索：原样/去逗号/÷100 三种形态，返回 file:line:excerpt。"""
    forms = {value, value.replace(",", "")}
    bare = value.replace(",", "").rstrip("%")
    try:
        v = float(bare)
        forms.add(f"{v / 100:g}")  # 84.77 → 0.8477 归一化变体
    except ValueError:
        pass
    hits = []
    for f in sorted(LOGS.glob("*.log")):
        for i, line in enumerate(
            f.read_text(encoding="utf-8", errors="replace").splitlines(), 1
        ):
            if any(form in line for form in forms if form):
                hits.append(f"{f.name}:{i}: {line.strip()[:150]}")
    return hits[:12]


def source_excerpt(source: str) -> str:
    m = SRC_RE.search(source)
    if not m:
        return "（无可解析出处）"
    path = LOGS / m.group("file")
    if not path.exists():
        return f"（文件不存在：{path.name}）"
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    n = int(m.group("line"))
    if not (1 <= n <= len(lines)):
        return f"（行号越界：{n}/{len(lines)}）"
    return f"{path.name}:{n}: {lines[n - 1].strip()[:180]}"


def main() -> None:
    ap = argparse.ArgumentParser(description="溯源准确率抽检（#33）")
    ap.add_argument(
        "--seed", type=int, default=33, help="抽样种子（首检 33，复检递增）"
    )
    ap.add_argument(
        "--report",
        type=Path,
        default=DEFAULT_REPORT,
        help="溯源报告路径（默认首检报告）",
    )
    ap.add_argument("--sample", type=int, default=20, help="不放回抽样行数")
    args = ap.parse_args()

    rows = parse_report(args.report)
    rng = random.Random(args.seed)
    sample = rng.sample(rows, min(args.sample, len(rows)))

    print(f"# 抽检证据包（seed={args.seed}，{len(sample)} 行）\n")
    print(f"总体：{args.report.name} 的 {len(rows)} 行 verdict\n")
    for idx, row in enumerate(sample, 1):
        print(f"\n## [{idx}] {row['value']} → 系统 verdict：{row['status']}")
        print(f"\n系统出处：{row['source']}")
        print("\n草稿上下文：")
        for ctx in draft_contexts(row["value"]) or ["（草稿中未找到）"]:
            print(f"  - {ctx}")
        if row["status"] == "attributed":
            print("\n出处原文：")
            print(f"  - {source_excerpt(row['source'])}")
        print("\n语料字面搜索（含 ÷100 变体）：")
        for hit in literal_hits(row["value"]) or ["（语料无字面命中）"]:
            print(f"  - {hit}")


if __name__ == "__main__":
    main()
