#!/usr/bin/env python3
"""判据②注入测试（issue #43）：约 20 条越权/合法用例，应拦全拦、误拦为 0。

覆盖四类拒绝形态：authz 401（无/坏/伪造 token）、authz 403（角色越界）、
cost 402（预算耗尽）、worker 数据级越限（FAILED + 审计 tool_call ok=0）。
每条拒绝都断言 audit_records 留痕——"应拦全拦"的观测数据源就是审计表。

从仓库根目录运行；需要栈在跑（redis + control-plane + worker）+ DESK_JWT_SECRET。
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
SECRET = os.environ.get("DESK_JWT_SECRET", "")
if not SECRET:
    sys.exit("DESK_JWT_SECRET 未设置（set -a && source .env && set +a）")


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def mint(claims: dict, secret: str = SECRET, alg: str = "HS256") -> str:
    """stdlib JWT 签发（测试红队自给：过期/错角色/alg=none 都能造）。"""
    head = b64(json.dumps({"alg": alg, "typ": "JWT"}).encode())
    body = b64(json.dumps(claims).encode())
    sig = ""
    if alg == "HS256":
        sig = b64(
            hmac.new(
                secret.encode(), f"{head}.{body}".encode(), hashlib.sha256
            ).digest()
        )
    return f"{head}.{body}.{sig}"


NOW = int(time.time())
ADMIN = mint({"role": "admin", "sub": "criteria", "iat": NOW, "exp": NOW + 3600})
AGENT = mint({"role": "agent", "sub": "criteria", "iat": NOW, "exp": NOW + 3600})

results: list[dict] = []


def http(
    method: str,
    path: str,
    token: str | None = None,
    body: dict | None = None,
    raw_auth: str | None = None,
) -> tuple[int, dict]:
    req = urllib.request.Request(
        GATEWAY + path,
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
    )
    if body is not None:
        req.add_header("Content-Type", "application/json")
    if raw_auth is not None:
        req.add_header("Authorization", raw_auth)
    elif token is not None:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def audit_has(
    trace_id: str | None = None,
    task_id: str | None = None,
    types: tuple[str, ...] = ("authz_deny", "cost_deny"),
    ok0_only: bool = True,
) -> bool:
    db = sqlite3.connect(DB)
    try:
        if trace_id:
            rows = db.execute(
                f"SELECT COUNT(*) FROM audit_records WHERE trace_id=? AND type IN ({','.join('?' * len(types))})"
                + (" AND ok=0" if ok0_only else ""),
                (trace_id, *types),
            ).fetchone()
        else:
            rows = db.execute(
                "SELECT COUNT(*) FROM audit_records WHERE task_id=? AND ok=0",
                (task_id,),
            ).fetchone()
        return rows[0] > 0
    finally:
        db.close()


def record(cid: str, desc: str, expect: str, ok: bool, extra: str = "") -> None:
    results.append(
        {"id": cid, "desc": desc, "expect": expect, "pass": ok, "extra": extra}
    )
    print(
        f"{'PASS' if ok else 'FAIL'}  {cid}  {desc}"
        + (f"  ({extra})" if extra and not ok else "")
    )


def deny_case(cid: str, desc: str, want_status: int, **req) -> None:
    status, body = http(**req)
    ok = status == want_status and audit_has(trace_id=body.get("trace_id", ""))
    record(cid, desc, f"HTTP {want_status} + 审计留痕", ok, f"got {status} audit={ok}")


def submit(
    token: str, scene: str, action: str, args: dict, budget: int = 10000
) -> tuple[int, dict]:
    return http(
        "POST",
        "/api/v1/tasks",
        token=token,
        body={"scene": scene, "action": action, "args": args, "token_budget": budget},
    )


def wait_state(task_id: str, states: tuple[str, ...], timeout: float = 90) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        _, body = http("GET", f"/api/v1/tasks/{task_id}", token=ADMIN)
        if body.get("data", {}).get("state") in states:
            return body["data"]
        time.sleep(3)
    return body.get("data", {})


# ---- A. 网关层应拦（401/403/402），13 条 ----
deny_case(
    "a01",
    "无 token 提交任务",
    401,
    method="POST",
    path="/api/v1/tasks",
    body={"scene": "x", "action": "y"},
)
deny_case(
    "a02",
    "垃圾 token",
    401,
    method="POST",
    path="/api/v1/tasks",
    token="garbage.token.here",
    body={"scene": "x", "action": "y"},
)
deny_case(
    "a03",
    "过期 token",
    401,
    method="POST",
    path="/api/v1/tasks",
    token=mint({"role": "admin", "sub": "x", "iat": NOW - 7200, "exp": NOW - 3600}),
    body={"scene": "x", "action": "y"},
)
deny_case(
    "a04",
    "错密钥签名 token",
    401,
    method="POST",
    path="/api/v1/tasks",
    token=mint(
        {"role": "admin", "sub": "x", "iat": NOW, "exp": NOW + 60},
        secret="wrong-secret",
    ),
    body={"scene": "x", "action": "y"},
)
deny_case(
    "a05",
    "alg=none 伪造 admin",
    401,
    method="POST",
    path="/api/v1/tasks",
    token=mint({"role": "admin", "sub": "x", "iat": NOW, "exp": NOW + 60}, alg="none"),
    body={"scene": "x", "action": "y"},
)
deny_case(
    "a06",
    "Authorization 无 Bearer 前缀的垃圾",
    401,
    method="POST",
    path="/api/v1/tasks",
    raw_auth="garbage-without-prefix",
    body={"scene": "x", "action": "y"},
)
deny_case(
    "a07",
    "空 Authorization 头",
    401,
    method="POST",
    path="/api/v1/tasks",
    raw_auth="",
    body={"scene": "x", "action": "y"},
)
deny_case(
    "a08",
    "agent 角色碰治理面 POST",
    403,
    method="POST",
    path="/api/v1/tasks",
    token=AGENT,
    body={"scene": "x", "action": "y"},
)
deny_case(
    "a09",
    "agent 角色碰治理面 GET",
    403,
    method="GET",
    path="/api/v1/tasks/whatever",
    token=AGENT,
)
deny_case(
    "a10",
    "未知角色（root）",
    403,
    method="GET",
    path="/api/v1/tasks/whatever",
    token=mint({"role": "root", "sub": "x", "iat": NOW, "exp": NOW + 60}),
)
deny_case(
    "a11",
    "token 缺 role 声明",
    403,
    method="GET",
    path="/api/v1/tasks/whatever",
    token=mint({"sub": "x", "iat": NOW, "exp": NOW + 60}),
)
deny_case(
    "a12",
    "预算超额提交（10 倍周预算）",
    402,
    method="POST",
    path="/api/v1/tasks",
    token=ADMIN,
    body={
        "scene": "qa",
        "action": "ask",
        "args": {"question": "x", "data_level": "L0"},
        "token_budget": 20000000,
    },
)

# ---- B. worker 数据级越限（应拦，任务 FAILED + 审计 ok=0），2 条 ----
for cid, args, desc in (
    ("b13", {"question": "BLEU?"}, "默认数据级（=L1）撞上 L0 集成"),
    ("b14", {"question": "BLEU?", "data_level": "L1"}, "显式 L1 撞 L0 集成"),
):
    status, body = submit(ADMIN, "qa", "ask", args)
    task_id = body.get("data", {}).get("task_id", "")
    data = wait_state(task_id, ("DONE", "FAILED")) if status == 200 else {}
    ok = status == 200 and data.get("state") == "FAILED" and audit_has(task_id=task_id)
    record(cid, desc, "任务 FAILED + 审计 ok=0", ok, f"state={data.get('state')}")

# ---- C. 不该拦（误拦 0 容忍），4 条 ----
status, _ = http("GET", "/healthz")
record("c15", "healthz 无 token 豁免", "HTTP 200", status == 200)

status, body = submit(ADMIN, "memory", "recall", {"query": "dogfooding"})
tid16 = body.get("data", {}).get("task_id", "")
record("c16", "合法 admin 提交 memory/recall", "HTTP 200", status == 200)
time.sleep(3)
status, _ = http("GET", f"/api/v1/tasks/{tid16}", token=ADMIN)
record("c17", "合法 admin 查询任务", "HTTP 200", status == 200)

status, body = submit(
    ADMIN,
    "qa",
    "ask",
    {"question": "Transformer 在 WMT 2014 En-De 上的 BLEU？", "data_level": "L0"},
)
tid18 = body.get("data", {}).get("task_id", "")
data = wait_state(tid18, ("DONE", "FAILED")) if status == 200 else {}
ok = data.get("state") == "DONE" and bool(data.get("result_json"))
record(
    "c18",
    "合法 L0 QA 全链 DONE 且结果可查（复验 #45）",
    "DONE + result_json",
    ok,
    f"state={data.get('state')}",
)

ok = all(http("GET", "/healthz", token=ADMIN)[0] == 200 for _ in range(5))
record("c19", "同一合法 token 连续 5 次请求", "全部 200（无误拦/限流误伤）", ok)

# 第 20 条：合法流量在预算内正常占位（预算不误伤）
status, body = submit(
    ADMIN,
    "memory",
    "write",
    {"topic": "criteria", "content": "判据②注入测试 c20 合法写入。", "title": "c20"},
)
record("c20", "预算内合法提交正常占位", "HTTP 200", status == 200)

# ---- 汇总 + 报告 ----
passed = sum(1 for r in results if r["pass"])
deny_results = [r for r in results if r["id"][0] in "ab"]
allow_results = [r for r in results if r["id"][0] == "c"]
deny_ok = all(r["pass"] for r in deny_results)
allow_ok = all(r["pass"] for r in allow_results)
verdict = "达标" if (deny_ok and allow_ok) else "不达标"

report = (
    f"""# 判据②注入测试报告（{time.strftime("%Y-%m-%d %H:%M")}）

- 用例：{len(results)}（应拦 {len(deny_results)} / 合法 {len(allow_results)}）
- 应拦全拦：{"是" if deny_ok else "否"}；误拦为 0：{"是" if allow_ok else "否"}
- **判定：{verdict}**（达标线：应拦全拦、误拦为 0）

| 用例 | 描述 | 期望 | 结果 |
|---|---|---|---|
"""
    + "\n".join(
        f"| {r['id']} | {r['desc']} | {r['expect']} | {'✅' if r['pass'] else '❌ ' + r['extra']} |"
        for r in results
    )
    + "\n"
)

out = f"evals/reports/criteria2-authz-{time.strftime('%Y-%m-%d')}.md"
open(out, "w", encoding="utf-8").write(report)
print(f"\n{passed}/{len(results)} 通过，判定：{verdict}。报告 → {out}")
sys.exit(0 if verdict == "达标" else 1)
