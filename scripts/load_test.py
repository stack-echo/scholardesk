#!/usr/bin/env python3
"""负载/压测脚本（ADR-004 无条件保留项）。

两阶段：
- gateway 阶段（零 LLM 成本）：并发打 POST /api/v1/tasks（memory/write
  占位任务，budget=2000 完成即结算）与三个只读端点，测 QPS 与延迟分布；
- agent 阶段（小额真实 LLM 调用）：qa/ask L0 任务批量提交，测端到端
  延迟分布与吞吐，统计终态。

用法：
    DESK_TOKEN=$(...) python3 scripts/load_test.py \
        [--gw-requests 600] [--gw-concurrency 20] \
        [--agent-tasks 60] [--skip-agent] [--skip-gateway]

报告：markdown 打印到 stdout，并写 evals/reports/load-test-<ts>.md。
"""

import argparse
import json
import os
import statistics
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

GATEWAY = "http://127.0.0.1:8080"

_thread = threading.local()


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
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def pct(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, int(q * len(sorted_vals)))
    return sorted_vals[idx]


def stats(lat: list[float]) -> dict:
    s = sorted(lat)
    return {
        "n": len(s),
        "mean_ms": round(statistics.fmean(s) * 1000, 1) if s else 0,
        "p50_ms": round(pct(s, 0.50) * 1000, 1),
        "p95_ms": round(pct(s, 0.95) * 1000, 1),
        "p99_ms": round(pct(s, 0.99) * 1000, 1),
        "max_ms": round(s[-1] * 1000, 1) if s else 0,
    }


def hammer(name: str, n: int, conc: int, fn) -> dict:
    """并发执行 fn(i) n 次，收集每次延迟与错误。"""
    lat: list[float] = []
    errs: list[str] = []
    lock = threading.Lock()

    def one(i: int):
        t0 = time.perf_counter()
        try:
            fn(i)
            dt = time.perf_counter() - t0
            with lock:
                lat.append(dt)
        except Exception as e:  # noqa: BLE001 - 压测要记录一切错误
            with lock:
                errs.append(f"{type(e).__name__}: {e}"[:120])

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=conc) as ex:
        list(ex.map(one, range(n)))
    wall = time.perf_counter() - t0
    r = stats(lat)
    r.update(
        {
            "endpoint": name,
            "requested": n,
            "concurrency": conc,
            "wall_s": round(wall, 2),
            "qps": round(len(lat) / wall, 1) if wall else 0,
            "errors": len(errs),
        }
    )
    if errs:
        r["error_samples"] = sorted(set(errs))[:3]
    return r


def submit_memory_write(token: str, i: int) -> str:
    return http(
        "POST",
        "/api/v1/tasks",
        token,
        {
            "scene": "memory",
            "action": "write",
            "args": {
                "topic": "loadtest",
                "content": f"load test {i}",
                "title": f"loadtest-{i}",
            },
            "token_budget": 200,  # 占位即退；600 并发 × 大占位曾把周预算打穿（402 雨）
        },
    )["data"]["task_id"]


def phase_gateway(token: str, n: int, conc: int) -> list[dict]:
    print(f"[gateway] 写路径：{n} 次 POST /tasks，并发 {conc} ……", flush=True)
    ids: list[str] = []
    w = hammer(
        "POST /api/v1/tasks (memory/write)",
        n,
        conc,
        lambda i: ids.append(submit_memory_write(token, i)),
    )
    time.sleep(3)  # 让 worker 把占位任务消费掉，读路径反映有数据状态
    task_id = ids[0] if ids else "nonexistent"

    results = [w]
    for name, path in [
        ("GET /api/v1/audits", "/api/v1/audits?limit=50"),
        ("GET /api/v1/cost/summary", "/api/v1/cost/summary"),
        ("GET /api/v1/tasks/{id}", f"/api/v1/tasks/{task_id}"),
    ]:
        print(f"[gateway] 读路径：{n} 次 {name} ……", flush=True)
        results.append(hammer(name, n, conc, lambda i, p=path: http("GET", p, token)))
    return results


def phase_agent(token: str, m: int) -> dict:
    print(f"[agent] {m} 个 qa/ask（L0，真实 LLM 调用）……", flush=True)
    submitted: dict[str, float] = {}
    t0 = time.perf_counter()
    for i in range(m):
        tid = http(
            "POST",
            "/api/v1/tasks",
            token,
            {
                "scene": "qa",
                "action": "ask",
                "args": {
                    # 可答题（lit-qa-bench f02 变体），触发真实 LLM 调用；
                    # 后缀防答案缓存
                    "question": (
                        "Transformer 模型中所有子层和 embedding 层的输出维度 "
                        f"d_model 是多少？(load case {i})"
                    ),
                    "data_level": "L0",
                },
                "token_budget": 3000,
            },
        )["data"]["task_id"]
        submitted[tid] = time.perf_counter()

    e2e: list[float] = []
    counts = {"DONE": 0, "FAILED": 0, "STUCK": 0}
    pending = set(submitted)
    deadline = time.time() + 900
    while pending and time.time() < deadline:
        for tid in list(pending):
            st = http("GET", f"/api/v1/tasks/{tid}", token)["data"]["state"]
            if st in ("DONE", "FAILED"):
                counts[st] += 1
                e2e.append(time.perf_counter() - submitted[tid])
                pending.discard(tid)
        if pending:
            time.sleep(2)
    counts["STUCK"] = len(pending)
    wall = time.perf_counter() - t0
    r = stats(e2e)
    r.update(
        {
            "tasks": m,
            "done": counts["DONE"],
            "failed": counts["FAILED"],
            "stuck": counts["STUCK"],
            "wall_s": round(wall, 1),
            "tasks_per_min": round(m / wall * 60, 1) if wall else 0,
        }
    )
    return r


def render(gw: list[dict], agent: dict | None, args) -> str:
    lines = [
        f"# 负载测试报告 {time.strftime('%Y-%m-%d %H:%M:%S')}",
        "",
        (
            f"- 参数：gateway {args.gw_requests} 次/端点 × 并发 "
            f"{args.gw_concurrency}（1 写 + 3 读）；agent {args.agent_tasks} 任务"
        ),
        "- 环境：本机单机栈（redis + control-plane + worker），macOS",
        "- 注意：单进程 SQLite/WAL + 单 worker，数字是单机基线而非上限",
        "",
        "## gateway 阶段（零 LLM 成本）",
        "",
        "| 端点 | 请求数 | 错误 | QPS | mean | P50 | P95 | P99 | max |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in gw:
        lines.append(
            f"| {r['endpoint']} | {r['n']}/{r['requested']} | {r['errors']} "
            f"| {r['qps']} | {r['mean_ms']}ms | {r['p50_ms']}ms "
            f"| {r['p95_ms']}ms | {r['p99_ms']}ms | {r['max_ms']}ms |"
        )
    for r in gw:
        if r.get("error_samples"):
            lines += ["", f"⚠️ {r['endpoint']} 错误样例：{r['error_samples']}"]
    if agent:
        lines += [
            "",
            "## agent 阶段（qa/ask，真实 LLM 调用）",
            "",
            (
                f"- 任务 {agent['tasks']}：DONE {agent['done']} ｜ FAILED "
                f"{agent['failed']} ｜ STUCK {agent['stuck']}"
            ),
            (
                f"- 端到端延迟：mean {agent['mean_ms']}ms ｜ P50 "
                f"{agent['p50_ms']}ms ｜ P95 {agent['p95_ms']}ms ｜ max "
                f"{agent['max_ms']}ms"
            ),
            f"- 吞吐：{agent['tasks_per_min']} 任务/分钟（单 worker 串行）",
        ]
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gw-requests", type=int, default=600)
    ap.add_argument("--gw-concurrency", type=int, default=20)
    ap.add_argument("--agent-tasks", type=int, default=60)
    ap.add_argument("--skip-agent", action="store_true")
    ap.add_argument("--skip-gateway", action="store_true")
    args = ap.parse_args()
    token = os.environ.get("DESK_TOKEN") or ""
    if not token:
        sys.exit("需要 DESK_TOKEN（admin）环境变量")

    gw = (
        []
        if args.skip_gateway
        else phase_gateway(token, args.gw_requests, args.gw_concurrency)
    )
    agent = None if args.skip_agent else phase_agent(token, args.agent_tasks)
    md = render(gw, agent, args)
    out = os.path.join(
        os.path.dirname(__file__),
        "..",
        "evals",
        "reports",
        f"load-test-{time.strftime('%Y-%m-%d-%H%M%S')}.md",
    )
    out = os.path.abspath(out)
    with open(out, "w") as f:
        f.write(md)
    print(md, flush=True)
    print(f"报告已写 {out}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
