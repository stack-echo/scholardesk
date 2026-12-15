#!/usr/bin/env python3
"""判据③溯源测量脚本（issue #43 冻结接口，#28 填实）：trace-bench v1。

素材：KGC-CLIP 已录用论文的 Zenodo 公开数据（L0）——真实审稿事故的机器化复现。
五类题目全部来自真实失败模式（调查报告 §2.1/§2.5）：
直接命中 / 乘积派生（错误基数）/ 编造数字 / 跨轮漂移 / 同值异义。

流程：清空 trace_entries → trace/scan 建索引（session A）→ 合成草稿
trace/attribute（session B）→ 逐题断言。跨会话正确性由构造保证。

从仓库根目录运行；需要栈在跑（redis + control-plane + worker）+ DESK_JWT_SECRET。
core 组必须 100% 通过；judge 组报告准确率（LLM 判断，阈值见评测设计 §6）。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sqlite3
import sys
import time
import base64
import urllib.request

GATEWAY = os.environ.get("DESK_HTTP_ADDR", "http://127.0.0.1:8080")
DB = os.environ.get("DESK_DB", "data/desk.db")
LOGS = os.environ.get("TRACE_BENCH_LOGS", "workspace/f4-bench/logs")
ITEMS = os.path.join(os.path.dirname(__file__), "trace_bench_items.jsonl")
RUN_ID = "trace-bench-v1"
SECRET = os.environ.get("DESK_JWT_SECRET", "")
if not SECRET:
    sys.exit("DESK_JWT_SECRET 未设置（set -a && source .env && set +a）")


def admin_token() -> str:
    def b64(d: bytes) -> str:
        return base64.urlsafe_b64encode(d).rstrip(b"=").decode()

    head = b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    now = int(time.time())
    body = b64(
        json.dumps(
            {"role": "admin", "sub": "trace-bench", "iat": now, "exp": now + 3600}
        ).encode()
    )
    sig = b64(
        hmac.new(SECRET.encode(), f"{head}.{body}".encode(), hashlib.sha256).digest()
    )
    return f"{head}.{body}.{sig}"


TOKEN = admin_token()


def api(method: str, path: str, payload: dict | None = None) -> dict:
    req = urllib.request.Request(
        GATEWAY + path,
        method=method,
        data=json.dumps(payload).encode() if payload else None,
        headers={
            "Authorization": f"Bearer {TOKEN}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())["data"]


def wait_done(task_id: str, timeout_s: int = 600) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        d = api("GET", f"/api/v1/tasks/{task_id}")
        if d["state"] in ("DONE", "FAILED"):
            return d
        time.sleep(5)
    raise TimeoutError(f"task {task_id} not finished in {timeout_s}s")


def check(item: dict, attr: dict | None) -> tuple[bool, str]:
    if attr is None:
        return False, "草稿行未被抽取/未返回归属结果"
    exp = item["expect"]
    if "status_in" in exp:
        if attr["status"] not in exp["status_in"]:
            return (
                False,
                f"status: 期望 {exp['status_in']} 实际 {attr['status']}（{attr['reason'][:60]}）",
            )
        # 若归因而非存疑，来源必须是期望值（防"自信地归错"）
        if attr["status"] == "attributed" and "source_value" in exp:
            if not any(
                abs(s["value_real"] - exp["source_value"]) < 1e-9
                for s in attr["sources"]
            ):
                return (
                    False,
                    f"归因来源错误：{[s['value_real'] for s in attr['sources']]}",
                )
        return True, ""
    if attr["status"] != exp["status"]:
        return (
            False,
            f"status: 期望 {exp['status']} 实际 {attr['status']}（{attr['method']}: {attr['reason'][:60]}）",
        )
    if mp := exp.get("method_prefix"):
        if not attr["method"].startswith(mp):
            return False, f"method: 期望 {mp}* 实际 {attr['method']}"
    if sf := exp.get("source_file_contains"):
        if not any(sf in s["file_path"] for s in attr["sources"]):
            return (
                False,
                f"来源文件不含 {sf}：{[s['file_path'][-40:] for s in attr['sources']]}",
            )
    if "source_value" in exp:
        if not any(
            abs(s["value_real"] - exp["source_value"]) < 1e-9 for s in attr["sources"]
        ):
            return (
                False,
                f"来源不含值 {exp['source_value']}：{[s['value_real'] for s in attr['sources']]}",
            )
    if "confidence" in exp:
        if abs(attr["confidence"] - exp["confidence"]) > 1e-9:
            return (
                False,
                f"confidence: 期望 {exp['confidence']} 实际 {attr['confidence']}",
            )
    if rc := exp.get("reason_contains"):
        if rc not in attr["reason"]:
            return False, f"reason 不含 {rc!r}：{attr['reason'][:80]}"
    return True, ""


def main() -> None:
    items = [json.loads(line) for line in open(ITEMS, encoding="utf-8") if line.strip()]

    # 索引卫生：bench 独占 trace_entries（跑前清空再建，结果与索引历史无关）
    db = sqlite3.connect(DB)
    db.execute("DELETE FROM trace_entries")
    db.commit()
    db.close()

    # session A：建索引
    scan = api(
        "POST",
        "/api/v1/tasks",
        {
            "scene": "trace",
            "action": "scan",
            "args": {"path": os.path.abspath(LOGS), "run_id": RUN_ID},
        },
    )
    d = wait_done(scan["task_id"])
    if d["state"] != "DONE":
        sys.exit(f"scan FAILED: {d.get('detail')}")
    n = (d.get("result_json") or {}).get("count", 0)
    print(f"session A 建索引：{n} 条（run_id={RUN_ID}）")

    # session B：合成草稿（每题一行，行号即题序），跑归属
    draft = os.path.abspath("evals/criteria/.trace_bench_draft.tmp.tex")
    with open(draft, "w", encoding="utf-8") as f:
        for it in items:
            f.write(it["draft_line"] + "\n")
    try:
        sub = api(
            "POST",
            "/api/v1/tasks",
            {
                "scene": "trace",
                "action": "attribute",
                "args": {"path": draft},
            },
        )
        d = wait_done(sub["task_id"], timeout_s=900)
        if d["state"] != "DONE":
            sys.exit(f"attribute FAILED: {d.get('detail')}")
        result = d["result_json"]
    finally:
        os.unlink(draft)

    # 一行可能抽出多个数字（如 "R@1" 里的 1）——按行号分组后取与题目期望值最近的
    by_line: dict[int, list[dict]] = {}
    for a in result["attributions"]:
        by_line.setdefault(a["draft_line"], []).append(a)

    def pick(item: dict, line_no: int) -> dict | None:
        cands = by_line.get(line_no, [])
        if not cands:
            return None
        return min(cands, key=lambda a: abs(a["value_real"] - item["value"]))

    core_pass = core_total = judge_pass = judge_total = 0
    for i, it in enumerate(items, 1):
        ok, why = check(it, pick(it, i))
        tag = "PASS" if ok else "FAIL"
        if it["suite"] == "core":
            core_total += 1
            core_pass += ok
        else:
            judge_total += 1
            judge_pass += ok
        print(f"[{tag}] {it['id']:<24} {why or it['note'][:50]}")

    print(f"\ncore（必须 100%）: {core_pass}/{core_total}")
    print(f"judge（准确率报告）: {judge_pass}/{judge_total}")
    print(
        f"LLM 判断次数: {result.get('llm_judgments')} | attributed {result.get('attributed')} / ambiguous {result.get('ambiguous')} / untraceable {result.get('untraceable')}"
    )
    if core_pass < core_total:
        sys.exit(1)
    print("判据③ core 组达标 ✓")


if __name__ == "__main__":
    main()
