#!/usr/bin/env python3
"""rw trace query 交互（issue #34）：人肉检索溯源索引的 CLI 入口。

面板 /api/v1/trace/query 的薄包装——纯检索（直查 + 派生族），不走 worker
的归属判断场景。论文里的百分数直接输原值（86.57），端点自动 /100 归一。

用法：
  DESK_TOKEN=$(...) python3 scripts/trace_query.py 86.57
  DESK_TOKEN=$(...) python3 scripts/trace_query.py 459 --tol 1e-3
  DESK_TOKEN=$(...) python3 scripts/trace_query.py 0.8657 --json
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

GATEWAY = "http://127.0.0.1:8080"


def short(path: str) -> str:
    """长绝对路径只显示文件名（面板同源，人读只要定位）。"""
    return Path(path).name


def main() -> int:
    ap = argparse.ArgumentParser(description="溯源索引人肉检索（直查+派生族）")
    ap.add_argument("value", type=float, help="目标数字（百分数可输原值，如 86.57）")
    ap.add_argument("--tol", type=float, default=1e-6, help="相对容差（默认 1e-6）")
    ap.add_argument("--json", action="store_true", help="输出原始 JSON")
    args = ap.parse_args()

    token = os.environ.get("DESK_TOKEN") or ""
    if not token:
        sys.exit("需要 DESK_TOKEN（admin）环境变量")

    url = f"{GATEWAY}/api/v1/trace/query?value={args.value}&rel_tol={args.tol}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            result = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        sys.exit(f"HTTP {e.code}: {e.read().decode(errors='replace')[:200]}")

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    if result.get("normalized_percent"):
        print(f"（已按 tracelib 语义归一：{args.value} → {args.value / 100}）")
    direct = result["direct"]
    print(f"\n直查命中 {len(direct)} 条：")
    seen_direct: set[tuple] = set()
    shown = 0
    for r in direct:
        key = (r["file_path"], r["line_no"], r["value_text"])
        if key in seen_direct:
            continue  # 多 run_id 批次重复条目，显示层去重（#47 幂等键含 run_id）
        seen_direct.add(key)
        if shown >= 20:
            break
        shown += 1
        print(f"  {short(r['file_path'])}:{r['line_no']}  {r['value_text']}")
        if r["context"]:
            print(f"    └ {r['context'][:100]}")

    seen_pair: set[tuple] = set()
    pairs = []
    for d in result["derived"]:
        key = (
            d["method"],
            d["a"]["file_path"],
            d["a"]["line_no"],
            d["b"]["file_path"],
            d["b"]["line_no"],
        )
        if key not in seen_pair:
            seen_pair.add(key)
            pairs.append(d)
    print(f"\n派生族命中 {len(pairs)} 条（去重后，原始 {len(result['derived'])}）：")
    for d in pairs[:20]:
        print(
            f"  [{d['method']}] {short(d['a']['file_path'])}:{d['a']['line_no']}"
            f" × {short(d['b']['file_path'])}:{d['b']['line_no']}"
        )
    if not direct and not pairs:
        print("  无命中——放宽 --tol 或确认数字已扫描入库。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
