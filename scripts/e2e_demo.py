#!/usr/bin/env python3
"""E2E happy path 演示脚本（issue #38）：提交论文工作包 → 产出带数字溯源的报告。

演示叙事（八个阶段，对着设计文档 §15 的 CLI/TUI 形态）：
  0. 前置检查：gateway 活着、token 有效
  1. watchdog 闭环：丢一个 PDF 进 workspace/exp（受监视目录），平台自动解析+索引
     ——"提交论文包"的 live 形式，审计里留 authz+工具调用全程
  2. trace/scan：扫描实验日志目录（workspace/f4-bench/logs），数字条目入库
  3. trace/attribute：草稿数字（draft-results.tex）逐一归属，多候选才 LLM 判断
  4. 溯源报告渲染：attributions → workspace/reports/trace-report-<ts>.md
     （确定性渲染，零 token）
  5. qa/ask：对库内论文做一次带出处的文献问答（judge 定案：deepseek 被测）
  6. cite/verify：参考文献存在性核验（多源比对零 LLM；夹具 6 条覆盖
     实存/错配/疑似编造三档，含 arXiv id 抄错的真实案例形态）
  7. memory/write + recall：写一条结论，跨会话召回（索引从磁盘现建）
  8. 治理收尾：面板只读 API 拉审计/成本摘要，打印面板 URL——"治理不是口号，有数据"

用法：
  # 先起全栈（redis-server、控制面、worker；阶段 1 需 mineru 引擎就绪）
  TOKEN=$(/tmp/deskcp token -config config.yaml -role=admin -sub=demo)
  DESK_TOKEN=$TOKEN python3 scripts/e2e_demo.py
  DESK_TOKEN=$TOKEN python3 scripts/e2e_demo.py --no-watchdog   # 跳过 live 解析阶段
"""

import argparse
import json
import os
import shutil
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
GATEWAY = "http://127.0.0.1:8080"

WATCH_DIR = REPO / "workspace" / "exp"  # config.yaml watch_dirs 之一
DEMO_PDF_SRC = REPO / "workspace" / "papers" / "1810.04805.pdf"  # BERT（L0 已发表）
DRAFT = REPO / "workspace" / "f4-bench" / "draft-results.tex"
LOGS = REPO / "workspace" / "f4-bench" / "logs"
REPORTS_DIR = REPO / "workspace" / "reports"


def http(method: str, path: str, token: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(
        GATEWAY + path,
        method=method,
        data=json.dumps(body).encode() if body else None,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:300]
        raise SystemExit(f"HTTP {e.code} on {path}: {detail}")


def submit(
    token: str, scene: str, action: str, args: dict, budget: int = 100000
) -> str:
    data = http(
        "POST",
        "/api/v1/tasks",
        token,
        {"scene": scene, "action": action, "args": args, "token_budget": budget},
    )["data"]
    return data["task_id"]


def wait_task(token: str, task_id: str, timeout_s: int = 300) -> dict:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        data = http("GET", f"/api/v1/tasks/{task_id}", token)["data"]
        if data["state"] == "DONE":
            return data
        if data["state"] == "FAILED":
            raise SystemExit(f"task {task_id} FAILED: {data.get('detail')}")
        time.sleep(2)
    raise SystemExit(f"task {task_id} timeout after {timeout_s}s")


def result_of(task_data: dict) -> dict:
    """DONE 任务的 result_json：gateway 已反序列化为 dict，兼容老任务的 str。"""
    rj = task_data["result_json"]
    return rj if isinstance(rj, dict) else json.loads(rj)


def _derived_expr(value_text: str, sources: list[dict]) -> str:
    """派生归属渲染为表达式：value ≈ A × B（A 的出处行），合成常数/比例如实标注。"""
    if not sources:
        return "—"
    a = sources[0]
    a_ref = f"`{Path(a['file_path']).name}:{a['line_no']}`"
    b = sources[1] if len(sources) > 1 else None
    if b is None:
        return a_ref
    b_loc = b["file_path"]
    if b_loc == "<constant>":
        b_desc = f"× {b['value_text']}（整数倍常数，出处待人工确认）"
    elif b_loc == "<ratio>":
        b_desc = f"× {b['value_text']}（分割比例常数，协议出处待人工确认）"
    else:
        b_desc = f"× `{Path(b_loc).name}:{b['line_no']}`"
    return f"{value_text} ≈ {a['value_text']} {b_desc}（{a_ref}）"


def step(n: int, title: str) -> None:
    print(f"\n{'─' * 60}\n[阶段 {n}] {title}\n{'─' * 60}")


def render_trace_report(result: dict) -> Path:
    """attributions → 溯源报告 md（确定性渲染，零 token）。

    置信分层（#33 复检第三轮）：内部 status=attributed 且 conf≤0.6 的行
    （d6 零重叠警示件 / 等价多行代表件）在报告中渲染为"存疑"——系统的
    归因状态保留最佳猜测出处，但报告标签必须与系统自己表达的确信度对齐，
    不能把"建议人工核"的线索平铺成"可溯源"断言。
    """
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y-%m-%d-%H%M%S")
    path = REPORTS_DIR / f"trace-report-{ts}.md"
    atts = result["attributions"]

    def display_status(a: dict) -> str:
        if a["status"] == "attributed" and float(a.get("confidence", 1.0)) <= 0.6:
            return "ambiguous"
        return a["status"]

    n_ok = sum(1 for a in atts if display_status(a) == "attributed")
    n_warn = sum(
        1
        for a in atts
        if a["status"] == "attributed" and display_status(a) == "ambiguous"
    )
    n_amb = sum(1 for a in atts if a["status"] == "ambiguous")
    n_unt = sum(1 for a in atts if a["status"] == "untraceable")
    lines = [
        f"# 数字溯源报告 {ts}",
        "",
        f"- 草稿数字总数：{result['total']}",
        (
            f"- 可溯源：{n_ok} ｜ 存疑：{n_amb + n_warn}"
            f"（含低置信警示件 {n_warn}，建议人工核） ｜ 无法溯源：{n_unt}"
        ),
        f"- LLM 归属判断次数：{result['llm_judgments']}（多候选才判断，结果缓存）",
        "- 状态口径：conf≤0.6 的归属（零重叠警示/等价多行代表）渲染为存疑",
        "",
        "| 数字 | 状态 | 出处 |",
        "|---|---|---|",
    ]
    for a in atts:
        sources = a.get("sources") or []
        status = display_status(a)
        if a["status"] == "attributed" and sources:
            method = a.get("method", "")
            if method.startswith("derived"):
                # 修复D（#33 抽检根因 4）：派生归属渲染为表达式而非单出处——
                # 操作数只是乘积因子，当成"出处行"展示就是悬空出处
                expr = _derived_expr(a["value_text"], sources)
                src = expr
            else:
                s = sources[0]
                src = f"`{Path(s['file_path']).name}:{s['line_no']}`"
        elif sources:
            cands = "、".join(
                f"`{Path(s['file_path']).name}:{s['line_no']}`" for s in sources[:3]
            )
            src = f"候选 {len(sources)} 个：{cands}"
        else:
            src = "—"
        lines.append(f"| {a['value_text']} | {status} | {src} |")
    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--no-watchdog", action="store_true", help="跳过阶段 1 的 live 解析"
    )
    args = ap.parse_args()
    token = os.environ.get("DESK_TOKEN") or ""
    if not token:
        raise SystemExit("需要 DESK_TOKEN（admin）环境变量")

    step(0, "前置检查")
    http("GET", "/api/v1/audits?limit=1", token)  # 端点活着且 token 有效
    print("gateway 活着，token 有效 ✓")

    demo_pdf = WATCH_DIR / "e2e-demo.pdf"
    if not args.no_watchdog:
        step(1, "watchdog 闭环：丢 PDF 进受监视目录 → 自动解析+索引")
        shutil.copy2(DEMO_PDF_SRC, demo_pdf)
        print(f"已丢入 {demo_pdf.relative_to(REPO)}，等待平台自动闭环……")
        # watchdog 投递 sync/file-changed；解析分钟级，给它宽限
        md_out = REPO / "workspace" / "papers" / f"{demo_pdf.stem}.md"
        deadline = time.time() + 420
        while time.time() < deadline and not md_out.exists():
            time.sleep(5)
        if not md_out.exists():
            raise SystemExit(
                "watchdog 闭环超时：md 产物未出现（mineru 引擎就绪了吗？）"
            )
        print(f"产物就位：{md_out.relative_to(REPO)} ✓（全过程已进审计）")

    step(2, "trace/scan：扫描实验日志，数字条目入库")
    tid = submit(token, "trace", "scan", {"path": str(LOGS), "run_id": "e2e-demo"})
    scan_result = result_of(wait_task(token, tid))
    print(f"抽取 {scan_result['count']} 个数字条目 ✓")

    step(3, "trace/attribute：草稿数字逐一归属（多候选才 LLM 判断）")
    tid = submit(token, "trace", "attribute", {"path": str(DRAFT)}, budget=200000)
    attr_result = result_of(wait_task(token, tid, timeout_s=600))
    print(
        f"总数 {attr_result['total']}：可溯源 {attr_result['attributed']} ｜ "
        f"存疑 {attr_result['ambiguous']} ｜ 无法溯源 {attr_result['untraceable']} ✓"
    )

    step(4, "溯源报告渲染（确定性，零 token）")
    report = render_trace_report(attr_result)
    print(f"报告落盘：{report.relative_to(REPO)} ✓")

    step(5, "qa/ask：库内文献 QA（带出处，deepseek 被测）")
    tid = submit(
        token,
        "qa",
        "ask",
        {
            "question": "What problem does the Transformer architecture solve in sequence transduction, and what mechanism does it use instead of recurrence?",
            "data_level": "L0",
        },
    )
    qa = result_of(wait_task(token, tid))
    sup = len(qa["citations_supported"])
    print(f"回答 {len(qa['answer'])} 字，引证 {sup}/{len(qa['citations'])} 处可核验 ✓")

    step(6, "cite/verify：参考文献存在性核验（零 LLM，证据可点击）")
    fixture = REPO / "docs" / "demo" / "demo-refs.bib"
    tid = submit(token, "cite", "verify", {"path": str(fixture)})
    cv = result_of(wait_task(token, tid))
    print(
        f"{cv['total']} 条：实存 {cv['verified']} ｜ 信息错配 {cv['mismatch']}"
        f"（错年份/arXiv id 抄错） ｜ 疑似编造 {cv['fabricated']}"
        f" ｜ 未核验 {cv.get('unverified', 0)} ｜ 解析不全 {cv['unparseable']}"
    )
    for v in cv["verdicts"]:
        if v["status"] != "verified":
            note = v["notes"][0] if v["notes"] else ""
            print(f"  ⚠ {v['key']}: {v['status']}（{note[:60]}）")

    step(7, "memory：写一条结论 → 跨会话召回")
    tid = submit(
        token,
        "memory",
        "write",
        {
            "topic": "E2E 演示",
            "content": (
                f"E2E 演示（{time.strftime('%Y-%m-%d %H:%M')}）："
                f"溯源 {attr_result['attributed']}/{attr_result['total']} 可溯源，"
                f"QA 引证 {sup}/{len(qa['citations'])} 可核验。"
            ),
            "title": "E2E happy path 跑通",
        },
    )
    wait_task(token, tid)
    tid = submit(token, "memory", "recall", {"query": "E2E 演示 溯源结果"})
    rec = result_of(wait_task(token, tid))
    print(f"召回到 {len(rec['hits'])} 条记忆（索引从磁盘现建，无进程态）✓")

    step(8, "治理收尾：面板只读 API（审计 + 成本）")
    # 面板端点是 writeJSON 裸返回（非 writeOK 包装），与 tasks 端点不同
    audits = http("GET", "/api/v1/audits?limit=5", token)["data"]
    cost = http("GET", "/api/v1/cost/summary", token)
    total = cost["total"]
    print(f"最近 {len(audits)} 条审计已可查询 ✓")
    print(
        f"成本摘要：{total['calls']} 次调用，"
        f"token {total['tokens_in']}+{total['tokens_out']}，"
        f"${total['price_micro'] / 1e6:.4f} ✓"
    )
    print(f"面板：{GATEWAY}/panel/（localStorage 注入 admin token 后查看）")

    print(
        f"\n{'═' * 60}\nE2E happy path 全绿 ✓  报告：{report.relative_to(REPO)}\n{'═' * 60}"
    )
    # 演示素材清理提示（不自动删：现场演示后人工确认）
    print("提示：演示素材 workspace/exp/e2e-demo.pdf 与其解析产物可按需清理。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
