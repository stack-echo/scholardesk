#!/usr/bin/env python3
"""LitQA2 公开全文子集 sanity check（issue #44，W3 L3 欠债补考）。

目的：只验管线通畅（取全文 → 入库 → qa/ask → judge），不承担达标责任。
三阶段（仓库根目录运行；--run 需要栈在跑）：
  --fetch   抽样 opensource 题 → EuropePMC 取 OA 全文 → workspace/papers/ + L0 登记
  --run     逐题走平台 qa/ask（真实 API）
  --judge   qwen-max 判对错（异家裁判纪律；结果缓存 judge.jsonl）

数据源：futurehouse/LAB-Bench LitQA2（含 canary：本数据不入任何训练语料）。
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

N_SAMPLE = 12
SEED = 42
GATEWAY = os.environ.get("DESK_HTTP_ADDR", "http://127.0.0.1:8080")
DB = os.environ.get("DESK_DB", "data/desk.db")
PAPERS = Path("workspace/papers")
CACHE = Path("evals/litqa2/judge.jsonl")
JUDGE_MODEL = os.environ.get("JUDGE_MODEL", "qwen-max")
# 裁判端点按模型家系选（异家裁判纪律）：
# qwen 系走千问 MaaS 兼容端点（dashscope 直连需另开模型权限，本账号不可用）；
# deepseek 系走 deepseek 官方端点
JUDGE_URL = (
    "https://api.deepseek.com/chat/completions"
    if JUDGE_MODEL.startswith("deepseek")
    else os.environ.get(
        "QWEN_BASE_URL", "https://maas.qianwenaiapi.com/compatible-mode/v1"
    )
    + "/chat/completions"
)

SECRET = os.environ.get("DESK_JWT_SECRET", "")
QWEN_KEY = os.environ.get("QWEN_API_KEY", "")
DEEPSEEK_KEY = os.environ.get("DEEPSEEK_API_KEY", "")


def http_json(
    url: str, body: dict | None = None, token: str | None = None, timeout: int = 60
) -> tuple[int, dict]:
    req = urllib.request.Request(
        url, data=json.dumps(body).encode() if body is not None else None
    )
    if body is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def admin_token() -> str:
    now = int(time.time())
    h = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    p = _b64(
        json.dumps(
            {"role": "admin", "sub": "litqa2", "iat": now, "exp": now + 3600}
        ).encode()
    )
    s = _b64(hmac.new(SECRET.encode(), f"{h}.{p}".encode(), hashlib.sha256).digest())
    return f"{h}.{p}.{s}"


def load_questions() -> list[dict]:
    from datasets import load_dataset  # evals/.venv 提供

    ds = load_dataset("futurehouse/LAB-Bench", "LitQA2", split="train")
    opensource = [r for r in ds if r["is_opensource"] and r["sources"]]
    random.Random(SEED).shuffle(opensource)
    return opensource[:N_SAMPLE]


def fetch_fulltext(doi: str) -> str | None:
    """DOI → EuropePMC OA 全文（XML 粗转文本）；非 OA/取不到返回 None。"""
    q = urllib.parse.quote(f'DOI:"{doi}"')
    url = f"https://www.ebi.ac.uk/europepmc/webservices/rest/search?query={q}&resultType=core&format=json"
    try:
        _, data = http_json(url, timeout=30)
    except Exception:
        return None
    hits = data.get("resultList", {}).get("result", [])
    if not hits:
        return None
    hit = hits[0]
    if hit.get("isOpenAccess") != "Y" or not hit.get("pmcid"):
        return None
    xml_url = (
        f"https://www.ebi.ac.uk/europepmc/webservices/rest/{hit['pmcid']}/fullTextXML"
    )
    try:
        with urllib.request.urlopen(xml_url, timeout=60) as r:
            xml = r.read().decode("utf-8", "ignore")
    except Exception:
        return None
    # 粗转文本：去标签留段落（sanity check 不需要精致排版）
    text = re.sub(r"<[^>]+>", "\n", xml)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text if len(text) > 2000 else None


def cmd_fetch() -> None:
    PAPERS.mkdir(parents=True, exist_ok=True)
    levels_path = PAPERS / "levels.yaml"
    levels = levels_path.read_text() if levels_path.exists() else "levels:\n"
    got = []
    for q in load_questions():
        stem = f"litqa2-{q['id'][:8]}"
        md = PAPERS / f"{stem}.md"
        if md.exists():
            got.append((q, stem))
            continue
        doi = q["sources"][0].replace("https://doi.org/", "")
        text = fetch_fulltext(doi)
        if not text:
            print(f"SKIP {stem}（全文取不到/非 OA）: {doi}")
            continue
        md.write_text(text, encoding="utf-8")
        if f"{stem}:" not in levels:
            levels += f"  {stem}: L0\n"  # OA 公开全文，登记 L0
        got.append((q, stem))
        print(f"OK   {stem} ← {doi}（{len(text)} chars）")
        time.sleep(1)  # 对 EuropePMC 客气点
    levels_path.write_text(levels, encoding="utf-8")
    Path("evals/litqa2").mkdir(parents=True, exist_ok=True)
    with open("evals/litqa2/questions.jsonl", "w", encoding="utf-8") as f:
        for q, stem in got:
            f.write(
                json.dumps(
                    {
                        "id": q["id"],
                        "stem": stem,
                        "question": q["question"],
                        "ideal": q["ideal"],
                        "distractors": q["distractors"],
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
    print(f"\n取到 {len(got)}/{N_SAMPLE} 篇全文")


def cmd_run() -> None:
    token = admin_token()
    out = Path("evals/litqa2/answers.jsonl")
    done = {json.loads(line)["id"] for line in out.open()} if out.exists() else set()
    questions = [json.loads(line) for line in open("evals/litqa2/questions.jsonl")]
    for q in questions:
        if q["id"] in done:
            continue
        choices = [q["ideal"], *q["distractors"]]
        random.Random(0).shuffle(choices)  # 固定顺序，正确项位置不泄露
        letters = "ABCDEFGH"
        text = (
            q["question"]
            + "\n"
            + "\n".join(f"{letters[i]}. {c}" for i, c in enumerate(choices))
        )
        status, body = http_json(
            f"{GATEWAY}/api/v1/tasks",
            token=token,
            body={
                "scene": "qa",
                "action": "ask",
                "args": {"question": text, "data_level": "L0"},
                "token_budget": 30000,
            },
        )
        task_id = body["data"]["task_id"]
        deadline = time.time() + 120
        data = {}
        while time.time() < deadline:
            _, body = http_json(f"{GATEWAY}/api/v1/tasks/{task_id}", token=token)
            data = body["data"]
            if data["state"] in ("DONE", "FAILED"):
                break
            time.sleep(3)
        answer = ""
        if data.get("result_json"):
            answer = data["result_json"].get("answer", "")
        with out.open("a", encoding="utf-8") as f:
            f.write(
                json.dumps(
                    {
                        "id": q["id"],
                        "stem": q["stem"],
                        "choices": choices,
                        "answer": answer,
                        "state": data.get("state"),
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
        print(f"{q['id'][:8]}: {data.get('state')} answer={answer[:80]!r}")


JUDGE_PROMPT = """判断被测回答是否选中了正确答案。只输出 JSON：{"correct": true/false}
规则：回答给出与 ideal 相同的选项内容（无论字母编号）即 correct；拒答/选错/含糊均为 false。"""


def cmd_judge() -> None:
    judge_key = DEEPSEEK_KEY if JUDGE_MODEL.startswith("deepseek") else QWEN_KEY
    if not judge_key:
        sys.exit(f"{JUDGE_MODEL} 的 key 未设置")
    questions = {
        q["id"]: q
        for q in (json.loads(line) for line in open("evals/litqa2/questions.jsonl"))
    }
    cache = {}
    if CACHE.exists():
        cache = {json.loads(line)["id"]: json.loads(line) for line in CACHE.open()}
    answers = [json.loads(line) for line in open("evals/litqa2/answers.jsonl")]
    n_correct = 0
    with CACHE.open("a", encoding="utf-8") as f:
        for a in answers:
            if a["id"] in cache:
                correct = cache[a["id"]]["correct"]
            else:
                q = questions[a["id"]]
                _, body = http_json(
                    JUDGE_URL,
                    token=judge_key,
                    body={
                        "model": JUDGE_MODEL,
                        "messages": [
                            {"role": "system", "content": JUDGE_PROMPT},
                            {
                                "role": "user",
                                "content": json.dumps(
                                    {
                                        "question": q["question"],
                                        "ideal": q["ideal"],
                                        "answer": a["answer"],
                                    },
                                    ensure_ascii=False,
                                ),
                            },
                        ],
                    },
                )
                text = body["choices"][0]["message"]["content"]
                m = re.search(r"\{[^}]+\}", text, re.S)
                correct = json.loads(m.group(0))["correct"] if m else False
                f.write(
                    json.dumps(
                        {"id": a["id"], "correct": correct, "judge": JUDGE_MODEL},
                        ensure_ascii=False,
                    )
                    + "\n"
                )
                f.flush()
            n_correct += bool(correct)
            print(f"{a['id'][:8]}: {'✅' if correct else '❌'}")

    n = len(answers)
    acc = n_correct / n * 100 if n else 0
    report = f"""# LitQA2 公开全文子集 sanity check（{time.strftime("%Y-%m-%d")}，issue #44）

- 数据源：futurehouse/LAB-Bench LitQA2，opensource 子集抽样 {N_SAMPLE}（seed={SEED}）
- 全文：EuropePMC OA 全文；judge：{JUDGE_MODEL}（异家裁判，结果缓存 judge.jsonl）
- 管线：全文入库 → 平台 qa/ask（L0）→ judge 判定
- **结果：{n_correct}/{n} 正确（{acc:.0f}%）**——sanity 性质，不承担达标责任；
  参考系：4 选 1 随机基线 25%，LitQA2 论文人类专家约 70%
"""
    out = f"evals/reports/litqa2-sanity-{time.strftime('%Y-%m-%d')}.md"
    Path(out).write_text(report, encoding="utf-8")
    print(f"\n{n_correct}/{n}（{acc:.0f}%）。报告 → {out}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["fetch", "run", "judge"])
    args = ap.parse_args()
    {"fetch": cmd_fetch, "run": cmd_run, "judge": cmd_judge}[args.mode]()
