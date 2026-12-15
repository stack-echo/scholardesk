#!/usr/bin/env python3
"""判据④对照实验（issue #43）：同一任务集，「平台」vs「裸 agent+skill」两形态比 token。

- 平台形态：POST qa/ask（检索 8 块证据 → LLM），token 从 audit_records 的
  token_usage 事件取真值（invoke 第四件事）
- 裸形态：模拟 skill 工作流——整篇论文 md 塞进 prompt + 静态指令（skill 的典型
  形态就是"教 agent 读全文"），直接调 deepseek，token 从响应 usage 取
- 达标线（W6 对账用，本脚本只出数字）：平台 token 降 ≥30%

数据分级：任务集全部 L0 公开论文（paper_levels.yaml），两种形态都合法过 API。
冻结：任务集见 contrast_tasks.jsonl；报告头部记录论文 md 的 sha256——语料漂移即失效。
从仓库根目录运行；需要栈在跑 + DEEPSEEK_API_KEY。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.request

GATEWAY = os.environ.get("DESK_HTTP_ADDR", "http://127.0.0.1:8080")
DB = os.environ.get("DESK_DB", "data/desk.db")
API_KEY = os.environ.get("DEEPSEEK_API_KEY", "")
SECRET = os.environ.get("DESK_JWT_SECRET", "")
TASKS = "evals/criteria/contrast_tasks.jsonl"
MODEL = "deepseek-chat"
BARE_MAX_CHARS = (
    60000  # 裸形态全文上限（截断是诚实模拟：skill 形态下 context 装不下更多）
)

if not API_KEY or not SECRET:
    sys.exit(
        "需要 DEEPSEEK_API_KEY 和 DESK_JWT_SECRET（set -a && source .env && set +a）"
    )

BARE_SYSTEM = """你是科研问答助手。用户会给你一篇论文的完整正文和问题。
通读全文后回答问题，并指出答案在文中的大致位置。（skill 形态：无检索、无预算、无出处核验）"""


# admin token（HS256 stdlib 签发）
def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


_now = int(time.time())
_h = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
_p = _b64(
    json.dumps(
        {"role": "admin", "sub": "contrast", "iat": _now, "exp": _now + 3600}
    ).encode()
)
ADMIN = f"{_h}.{_p}.{_b64(hmac.new(SECRET.encode(), f'{_h}.{_p}'.encode(), hashlib.sha256).digest())}"


def http_json(req: urllib.request.Request) -> tuple[int, dict]:
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def platform_run(question: str) -> tuple[int, int]:
    """平台形态：返回 (tokens_in, tokens_out)（审计真值）。"""
    req = urllib.request.Request(
        GATEWAY + "/api/v1/tasks",
        method="POST",
        data=json.dumps(
            {
                "scene": "qa",
                "action": "ask",
                "args": {"question": question, "data_level": "L0"},
                "token_budget": 20000,
            }
        ).encode(),
    )
    req.add_header("Authorization", f"Bearer {ADMIN}")
    req.add_header("Content-Type", "application/json")
    _, body = http_json(req)
    task_id = body["data"]["task_id"]

    deadline = time.time() + 90
    while time.time() < deadline:
        req = urllib.request.Request(GATEWAY + f"/api/v1/tasks/{task_id}")
        req.add_header("Authorization", f"Bearer {ADMIN}")
        _, body = http_json(req)
        if body["data"]["state"] in ("DONE", "FAILED"):
            break
        time.sleep(3)
    if body["data"]["state"] != "DONE":
        raise RuntimeError(f"platform task failed: {task_id}")

    db = sqlite3.connect(DB)
    row = db.execute(
        "SELECT COALESCE(SUM(tokens_in),0), COALESCE(SUM(tokens_out),0)"
        " FROM audit_records WHERE task_id=? AND type='token_usage'",
        (task_id,),
    ).fetchone()
    db.close()
    return row[0], row[1]


def bare_run(question: str, paper_md: str) -> tuple[int, int]:
    """裸 agent+skill 形态：全文塞 prompt，直接调 API。"""
    req = urllib.request.Request(
        "https://api.deepseek.com/chat/completions",
        method="POST",
        data=json.dumps(
            {
                "model": MODEL,
                "messages": [
                    {"role": "system", "content": BARE_SYSTEM},
                    {
                        "role": "user",
                        "content": f"论文全文：\n{paper_md}\n\n问题：{question}",
                    },
                ],
            }
        ).encode(),
    )
    req.add_header("Authorization", f"Bearer {API_KEY}")
    req.add_header("Content-Type", "application/json")
    status, body = http_json(req)
    if status != 200:
        raise RuntimeError(f"deepseek error: {status} {body}")
    usage = body["usage"]
    return usage["prompt_tokens"], usage["completion_tokens"]


tasks = [json.loads(line) for line in open(TASKS, encoding="utf-8") if line.strip()]
rows = []
hashes = {}
for t in tasks:
    md_path = f"workspace/papers/{t['paper']}.md"
    text = open(md_path, encoding="utf-8").read()
    hashes[t["paper"]] = hashlib.sha256(text.encode()).hexdigest()[:12]

    p_in, p_out = platform_run(t["question"])
    b_in, b_out = bare_run(t["question"], text[:BARE_MAX_CHARS])
    rows.append(
        {
            "id": t["id"],
            "paper": t["paper"],
            "platform": p_in + p_out,
            "bare": b_in + b_out,
        }
    )
    print(
        f"{t['id']} [{t['paper']}]  平台 {p_in + p_out} token  裸 {b_in + b_out} token"
    )

tp = sum(r["platform"] for r in rows)
tb = sum(r["bare"] for r in rows)
reduction = (1 - tp / tb) * 100 if tb else 0.0
# ADR-008 完整性护栏（v1.1）：任一侧 0 token = 测量无效（那侧根本没调 LLM），
# 不得判定达标/不达标——0 token 算出 -100% 达标是 2026-12-07 假达标事故的根因
invalid_reason = ""
if tp == 0:
    invalid_reason = "平台侧合计 0 token：平台未执行 LLM 调用，本次测量无效"
elif tb == 0:
    invalid_reason = "裸侧合计 0 token：对照组未执行 LLM 调用，本次测量无效"
if invalid_reason:
    verdict = "INVALID"
else:
    verdict = "达标" if reduction >= 30 else "不达标"

report = (
    f"""# 判据④对照实验报告（{time.strftime("%Y-%m-%d %H:%M")}，脚本 v1.1 / ADR-008 完整性护栏）

- 模型：{MODEL}；任务集：contrast_tasks.jsonl（5 条，全 L0）
- 语料指纹：{json.dumps(hashes, ensure_ascii=False)}
- 平台形态合计：{tp} token；裸形态合计：{tb} token
- **token 变化：-{reduction:.1f}%**（达标线 ≥30% 降）→ 判定：**{verdict}**
- {"⚠️ " + invalid_reason if invalid_reason else "完整性护栏：两侧均有真实 LLM 调用，测量有效"}

| 任务 | 论文 | 平台 token | 裸 token |
|---|---|---|---|
"""
    + "\n".join(
        f"| {r['id']} | {r['paper']} | {r['platform']} | {r['bare']} |" for r in rows
    )
    + "\n"
)

out = f"evals/reports/criteria4-contrast-{time.strftime('%Y-%m-%d')}.md"
open(out, "w", encoding="utf-8").write(report)
print(f"\n平台 {tp} vs 裸 {tb}（-{reduction:.1f}%），判定：{verdict}。报告 → {out}")
if verdict == "INVALID":
    # ADR-008：测量无效必须让调用方（CI/对账流程）非零感知，不许静默通过
    raise SystemExit(f"INVALID: {invalid_reason}")
