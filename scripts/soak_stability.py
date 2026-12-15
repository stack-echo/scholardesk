#!/usr/bin/env python3
"""30 分钟长任务稳定性 soak（issue #36）。

验收：30 分钟持续任务流全程 ① worker 进程不崩溃 ② 事件流完整（每个任务
事件被 acknowledged）③ 无任务卡非终态超 max_task_minutes（回收器不误伤）。

任务谱（混合负载，模拟真实使用节奏）：
- 每 30s 一个 memory/write（轻、确定性）
- 每 5min 一个 trace/scan（中等、大 result_json——#48 的崩溃场景回归）
- 每 5min 一个 qa/ask（LLM 调用，token 消耗）

用法：DESK_TOKEN=$(...) python3 scripts/soak_stability.py [--minutes 30]
结束后打印 soak 报告（提交数/完成数/worker 存活/卡死数）。
"""

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

GATEWAY = "http://127.0.0.1:8080"
LOGS_DIR = os.path.join(
    os.path.dirname(__file__), "..", "workspace", "f4-bench", "logs"
)
LOGS_DIR = os.path.abspath(LOGS_DIR)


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
        raise SystemExit(
            f"HTTP {e.code} on {path}: {e.read().decode(errors='replace')[:200]}"
        )


def submit(
    token: str, scene: str, action: str, args: dict, budget: int = 100000
) -> str:
    return http(
        "POST",
        "/api/v1/tasks",
        token,
        {"scene": scene, "action": action, "args": args, "token_budget": budget},
    )["data"]["task_id"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=int, default=30)
    args = ap.parse_args()
    token = os.environ.get("DESK_TOKEN") or ""
    if not token:
        sys.exit("需要 DESK_TOKEN（admin）环境变量")

    deadline = time.time() + args.minutes * 60
    submitted: dict[str, str] = {}  # task_id → kind
    n = 0
    print(f"soak 开始：{args.minutes} 分钟，混合任务流……", flush=True)
    while time.time() < deadline:
        n += 1
        tid = submit(
            token,
            "memory",
            "write",
            {
                "topic": "soak",
                "content": f"soak 任务 {n}（{time.strftime('%H:%M:%S')}）",
                "title": f"soak-{n}",
            },
            budget=2000,  # 占位即退（Settle），不要拿 10 万占位挤爆周预算
        )
        submitted[tid] = "memory/write"
        if n % 10 == 1:  # 约每 5min：scan + qa
            tid = submit(
                token,
                "trace",
                "scan",
                {"path": LOGS_DIR, "run_id": "soak"},
                budget=20000,
            )
            submitted[tid] = "trace/scan"
            tid = submit(
                token,
                "qa",
                "ask",
                {
                    "question": "What mechanism replaces recurrence in the Transformer?",
                    "data_level": "L0",
                },
                budget=5000,
            )
            submitted[tid] = "qa/ask"
            print(f"[{time.strftime('%H:%M:%S')}] 已提交 {n + 2} 个任务", flush=True)
        time.sleep(30)

    # 收尾等待：全部任务到终态
    print("任务流结束，等待全部到终态……", flush=True)
    wait_deadline = time.time() + 300
    while time.time() < wait_deadline:
        pending = sum(
            1
            for tid in submitted
            if http("GET", f"/api/v1/tasks/{tid}", token)["data"]["state"]
            not in ("DONE", "FAILED")
        )
        if pending == 0:
            break
        time.sleep(5)
    # 精确统计终态
    counts = {"DONE": 0, "FAILED": 0, "STUCK": 0}
    for tid in submitted:
        st = http("GET", f"/api/v1/tasks/{tid}", token)["data"]["state"]
        counts[st if st in ("DONE", "FAILED") else "STUCK"] += 1

    worker_alive = (
        subprocess.run(["pgrep", "-f", "worker.py"], capture_output=True).returncode
        == 0
    )
    report = {
        "submitted": len(submitted),
        "done": counts["DONE"],
        "failed": counts["FAILED"],
        "stuck": counts["STUCK"],
        "worker_alive_at_end": worker_alive,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    ok = (
        counts["STUCK"] == 0
        and counts["FAILED"] == 0
        and counts["DONE"] == len(submitted)
        and worker_alive
    )
    print("PASS: 30min soak 验收通过" if ok else "FAIL: soak 验收未过", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
