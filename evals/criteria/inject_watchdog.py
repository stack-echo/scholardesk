#!/usr/bin/env python3
"""判据①注入测试（issue #43）：模拟 50 次真实文件变更，测 watchdog 检出率与延迟。

- 45 次单文件创建（间隔 > 去抖窗口 800ms，各应产 1 个任务）
- 1 组保存风暴（同文件 200ms 内连写 5 次，去抖后应恰好产 1 个任务）
- 期望任务总数 46；达标线：检出率 ≥95%、P95 延迟 <5s（判据①实验层口径）

延迟定义：tasks.created_at − 文件写入时刻（秒级分辨率，对 <5s 的判定足够）。
从仓库根目录运行；需要栈在跑且 watchdog.enabled=true。测试文件会后清。
"""

from __future__ import annotations

import os
import sqlite3
import sys
import time
from pathlib import Path

DB = os.environ.get("DESK_DB", "data/desk.db")
WATCH_DIR = Path("workspace/exp")
PREFIX = f"inj{int(time.time())}-"
EXPECTED = 46

if not WATCH_DIR.exists():
    sys.exit(f"{WATCH_DIR} 不存在（config.yaml 的 watch_dirs 之一）")

write_log: dict[str, float] = {}  # 文件名 → 最后一次写入时刻

print(f"注入前缀 {PREFIX}，45 次单写（间隔 1s）...")
for i in range(45):
    p = WATCH_DIR / f"{PREFIX}{i:02d}.md"
    p.write_text(
        f"# 注入测试 {i}\n\n判据①测量用临时文件 {PREFIX}{i:02d}。\n", encoding="utf-8"
    )
    write_log[p.name] = time.time()
    time.sleep(1.0)

print("1 组保存风暴（5 连存，间隔 50ms）...")
storm = WATCH_DIR / f"{PREFIX}storm.md"
for i in range(5):
    storm.write_text(f"# 风暴\n\n第 {i} 次保存 {PREFIX}storm。\n", encoding="utf-8")
    time.sleep(0.05)
write_log[storm.name] = time.time()

# 轮询 tasks 表等任务落地
print("等待任务落地（最长 120s）...")
deadline = time.time() + 120
found: dict[str, int] = {}  # 文件名 → task created_at
while time.time() < deadline and len(found) < EXPECTED:
    db = sqlite3.connect(DB)
    rows = db.execute(
        "SELECT args_json, created_at FROM tasks WHERE scene='sync' AND args_json LIKE ?",
        (f"%{PREFIX}%",),
    ).fetchall()
    db.close()
    for args_json, created_at in rows:
        name = args_json.split(f"{PREFIX}", 1)[1].split(".md", 1)[0]
        found.setdefault(f"{PREFIX}{name}.md", created_at)
    if len(found) < EXPECTED:
        time.sleep(2)

detected = len(found)
# 风暴去抖验证：storm 文件应恰好对应 1 个任务
db = sqlite3.connect(DB)
storm_tasks = db.execute(
    "SELECT COUNT(*) FROM tasks WHERE scene='sync' AND args_json LIKE ?",
    (f"%{PREFIX}storm%",),
).fetchone()[0]
db.close()

latencies = sorted(created - write_log[name] for name, created in found.items())
p95 = latencies[int(len(latencies) * 0.95)] if latencies else float("inf")
rate = detected / EXPECTED * 100
passed = rate >= 95 and p95 < 5 and storm_tasks == 1

# 清场（remove 事件会被 watchdog 再入队一轮，worker 记 noted，无副作用）
for p in WATCH_DIR.glob(f"{PREFIX}*.md"):
    p.unlink()

report = f"""# 判据①watchdog 注入测试报告（{time.strftime("%Y-%m-%d %H:%M")}）

- 注入：45 单写 + 1 组 5 连存风暴（期望 {EXPECTED} 个任务，风暴去抖后恰好 1 个）
- 检出：{detected}/{EXPECTED}（{rate:.1f}%，达标线 ≥95%）
- 风暴去抖：{storm_tasks} 个任务（期望恰好 1）
- 延迟 P95：{p95:.1f}s（达标线 <5s；秒级分辨率）
- **判定：{"达标" if passed else "不达标"}**
"""
out = f"evals/reports/criteria1-watchdog-{time.strftime('%Y-%m-%d')}.md"
open(out, "w", encoding="utf-8").write(report)
print(report)
sys.exit(0 if passed else 1)
