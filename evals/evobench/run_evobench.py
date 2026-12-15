#!/usr/bin/env python3
"""evo-bench 跑批脚本（非冻结）：KGC-CLIP 三版本演进的真实事故复刻。

三层考题（断言表见 README.md 考题卡）：
  L1 版本溯源矩阵：草稿 × 时代日志——跨时代投喂必须 untraceable（不硬安出处）
  L2 三方一致性：回复信/正文/真实文件数字对撞（RC2 真实审稿事故）
  L3 引用演进：v1→v3 新增 5 条全 verified + kgbert2019 回归锚点

前置：栈已起（redis + 控制面 + worker）；DESK_TOKEN=admin。
机制：逐单元格清空 trace_entries → 扫对应时代日志 → 归属断言 → 恢复原索引
（表级备份恢复，不动网关进程）。判官调用走平台正常路径（judge 缓存复用）。
"""

import json
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
FIX = Path(__file__).parent / "fixtures"
GATEWAY = "http://127.0.0.1:8080"
DB = REPO / "data" / "rw.db"

TOKEN = os.environ.get("DESK_TOKEN") or ""
if not TOKEN:
    raise SystemExit("需要 DESK_TOKEN（admin）环境变量")


def http(method: str, path: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(
        GATEWAY + path,
        method=method,
        data=json.dumps(body).encode() if body else None,
        headers={
            "Authorization": f"Bearer {TOKEN}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        raise SystemExit(f"HTTP {e.code} on {path}: {e.read().decode()[:300]}")


def submit(scene: str, action: str, args: dict, budget: int = 80000) -> str:
    return http(
        "POST",
        "/api/v1/tasks",
        {"scene": scene, "action": action, "args": args, "token_budget": budget},
    )["data"]["task_id"]


def wait_task(task_id: str, timeout_s: int = 600) -> dict:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        data = http("GET", f"/api/v1/tasks/{task_id}")["data"]
        if data["state"] == "DONE":
            rj = data["result_json"]
            data["result"] = rj if isinstance(rj, dict) else json.loads(rj)
            return data
        if data["state"] == "FAILED":
            raise SystemExit(f"task {task_id} FAILED: {data.get('detail')}")
        time.sleep(2)
    raise SystemExit(f"task {task_id} timeout")


# ---- trace 索引的表级备份/清空/恢复（网关不停机） ----


def trace_backup(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS trace_entries_evobak")
    conn.execute("CREATE TABLE trace_entries_evobak AS SELECT * FROM trace_entries")
    conn.commit()


def trace_wipe(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM trace_entries")
    conn.commit()


def trace_restore(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM trace_entries")
    conn.execute("INSERT INTO trace_entries SELECT * FROM trace_entries_evobak")
    conn.execute("DROP TABLE trace_entries_evobak")
    conn.commit()


# ---- 单元格：扫时代日志 → 归属草稿 → 按数字取状态 ----


def scan(run_id: str, *dirs: Path) -> None:
    for d in dirs:
        # 纯确定性场景零 LLM：小预算占位（结算全额退回，控制面已修零用量结算）
        wait_task(
            submit("trace", "scan", {"path": str(d), "run_id": run_id}, budget=2000)
        )


def attribute(text: str) -> list[dict]:
    return wait_task(submit("trace", "attribute", {"text": text}))["result"][
        "attributions"
    ]


def status_of(atts: list[dict], digits: str) -> tuple[str, str]:
    """按数字串找归属条目，返回 (status, method)。找不到 = 抽取缺失（断言失败）。"""
    for a in atts:
        if digits in a["value_text"].replace(",", ""):
            return a["status"], a.get("method", "")
    return "MISSING", ""


FAILURES: list[str] = []


def check(cell: str, atts: list[dict], digits: str, want: str) -> None:
    """want: 'attributed' | 'untraceable' | 'no-direct'（不可有直接出处）。"""
    status, method = status_of(atts, digits)
    if want == "attributed":
        ok = status == "attributed"
    elif want == "untraceable":
        ok = status == "untraceable"
    else:  # no-direct：派生命中可以（那是系统答出"这数字是算出来的"）
        ok = status == "untraceable" or (
            status == "attributed" and method.startswith("derived")
        )
    mark = "✓" if ok else "✗"
    print(f"  {mark} [{cell}] {digits}: {status}/{method or '-'}（期望 {want}）")
    if not ok:
        FAILURES.append(f"[{cell}] {digits}: got {status}/{method}, want {want}")


def cell(name: str, draft: Path, log_dirs: tuple[Path, ...], conn) -> list[dict]:
    print(f"── 单元格 {name}")
    trace_wipe(conn)
    scan(f"evo-{name}", *log_dirs)
    return attribute(draft.read_text(encoding="utf-8"))


def main() -> int:
    http("GET", "/api/v1/audits?limit=1")  # 栈活着 + token 有效
    conn = sqlite3.connect(DB, timeout=30)
    conn.execute("PRAGMA busy_timeout=30000")
    trace_backup(conn)
    try:
        # ---- L1 版本溯源矩阵 ----
        leaky = (FIX / "logs" / "leaky",)
        clean = (FIX / "logs" / "clean",)
        atts = cell("v2×leaky", FIX / "drafts" / "v2-r1.tex", leaky, conn)
        check("v2×leaky", atts, "80.44", "untraceable")  # 旗舰断言：主结果无源
        # （86.57/88.30 不在 v2 正文——86.57 是调查报告的复现值、88.30 是 v1 时代
        # 数字，首跑 MISSING 实证后从 v2 断言表移除，见考题卡）
        check("v2×leaky", atts, "2237", "attributed")

        atts = cell("v2×clean", FIX / "drafts" / "v2-r1.tex", clean, conn)
        check("v2×clean", atts, "80.44", "untraceable")
        check(
            "v2×clean", atts, "2237", "untraceable"
        )  # 跨时代：旧 gallery 规模在 clean 日志无出处

        atts = cell("v3×clean", FIX / "drafts" / "v3-final.tex", clean, conn)
        check("v3×clean", atts, "76.45", "attributed")
        check("v3×clean", atts, "84.77", "attributed")
        check("v3×clean", atts, "77.37", "attributed")

        atts = cell("v3×leaky", FIX / "drafts" / "v3-final.tex", leaky, conn)
        check("v3×leaky", atts, "76.45", "untraceable")  # 镜像：新数字旧日志无源

        atts = cell("v1×leaky", FIX / "drafts" / "v1-eswa.tex", leaky, conn)
        check("v1×leaky", atts, "80.44", "untraceable")
        check("v1×leaky", atts, "88.30", "attributed")

        # ---- L2 三方一致性（全时代日志 + splits 同库） ----
        print("── 单元格 L2 三方一致性")
        trace_wipe(conn)
        scan("evo-l2", FIX / "logs" / "leaky", FIX / "logs" / "clean", FIX / "splits")
        atts = attribute(
            (FIX / "reply" / "reply-digits.md").read_text(encoding="utf-8")
        )
        check("L2", atts, "1835", "no-direct")  # 至多派生 0.8×2294
        check("L2", atts, "459", "no-direct")
        # 1790/447 是 2,237 的 80/20 理论值（无直接出处，但派生链为真——平台
        # 自动重建 RC2 矛盾结构，见考题卡），故期望 no-direct 而非 untraceable
        check("L2", atts, "1790", "no-direct")
        check("L2", atts, "447", "no-direct")
        check("L2", atts, "1840", "untraceable")  # 真实 split count 无文本形式
        check("L2", atts, "438", "attributed")
        check("L2", atts, "2294", "attributed")

        # ---- L3 引用演进 ----
        print("── L3 引用演进")
        r = wait_task(
            submit(
                "cite",
                "verify",
                {"path": str(FIX / "refs" / "v3-delta-new.bib")},
                budget=2000,
            )
        )["result"]
        n_bad = r["mismatch"] + r["fabricated"] + r["unparseable"]
        ok = r["verified"] == r["total"] == 5 and n_bad == 0
        print(f"  {'✓' if ok else '✗'} [L3] 新增 5 条全部实存（{r['verified']}/5）")
        if not ok:
            FAILURES.append(f"[L3] delta bib: {r}")
        r = wait_task(
            submit(
                "cite",
                "verify",
                {"path": str(FIX / "refs" / "v3-sn-bibliography.bib")},
                budget=2000,
            )
        )["result"]
        # KG-BERT 回归锚点：bib 键是 yao2019kg（arXiv id 抄错条目，
        # 首跑按 kgbert2019 找 → 缺，二跑实证修正为按键/标题双路查找）
        kg = next((v for v in r["verdicts"] if v["key"] == "yao2019kg"), None) or next(
            (v for v in r["verdicts"] if "kg-bert" in str(v.get("title", "")).lower()),
            None,
        )
        ok = kg is not None and kg["status"] == "mismatch"
        print(
            f"  {'✓' if ok else '✗'} [L3] 回归锚点 yao2019kg(KG-BERT)=mismatch"
            f"（实得 {kg['status'] if kg else '缺'}）"
        )
        if not ok:
            FAILURES.append(f"[L3] kgbert anchor: {kg}")
    finally:
        trace_restore(conn)
        conn.close()
        print("── trace 索引已恢复")

    if FAILURES:
        print(f"\n{len(FAILURES)} 条断言失败：")
        for f in FAILURES:
            print(" -", f)
        return 1
    print("\nevo-bench 全绿 ✓")
    return 0


if __name__ == "__main__":
    sys.exit(main())
