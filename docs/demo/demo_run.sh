#!/usr/bin/env bash
# 录屏用的精选演示（issue #39 README GIF）：~90 秒浓缩全链路。
# 不是验收脚本——验收是 scripts/e2e_demo.py；这只是录屏节奏优化的剪辑版。
# 前置：栈已起（redis + 控制面 + worker），RW_TOKEN 已 export。
set -e

say() { printf "\n\033[1;36m▸ %s\033[0m\n" "$1"; sleep 1.5; }

say "ScholarDesk E2E 演示 · 提交论文工作包 → 带数字溯源的报告"
sleep 1

say "① 溯源扫描：实验日志数字条目入库（幂等，重复扫描自动跳过）"
TID=$(curl -s -X POST http://127.0.0.1:8080/api/v1/tasks \
  -H "Authorization: Bearer $RW_TOKEN" -H 'Content-Type: application/json' \
  -d "{\"scene\":\"trace\",\"action\":\"scan\",\"args\":{\"path\":\"$PWD/workspace/f4-bench/logs\",\"run_id\":\"demo\"},\"token_budget\":20000}" \
  | python3 -c "import sys,json;print(json.load(sys.stdin)['data']['task_id'])")
for i in $(seq 1 30); do
  S=$(curl -s -H "Authorization: Bearer $RW_TOKEN" http://127.0.0.1:8080/api/v1/tasks/$TID \
    | python3 -c "import sys,json;print(json.load(sys.stdin)['data']['state'])")
  [ "$S" = "DONE" ] && break; sleep 2
done
echo "  → scan DONE（$(sqlite3 data/rw.db 'SELECT COUNT(*) FROM trace_entries') 条索引）"
sleep 1.5

say "② 溯源检索：论文里的 86.57% 出自哪行日志？"
python3 scripts/trace_query.py 86.57 2>/dev/null | head -8
sleep 3

say "③ 引用核验：文献表 6 条 → 三档判定（零 LLM，证据可点击）"
C=$(curl -s -X POST http://127.0.0.1:8080/api/v1/tasks \
  -H "Authorization: Bearer $RW_TOKEN" -H 'Content-Type: application/json' \
  -d "{\"scene\":\"cite\",\"action\":\"verify\",\"args\":{\"path\":\"$PWD/docs/demo/demo-refs.bib\"},\"token_budget\":20000}" \
  | python3 -c "import sys,json;print(json.load(sys.stdin)['data']['task_id'])")
for i in $(seq 1 60); do
  S=$(curl -s -H "Authorization: Bearer $RW_TOKEN" http://127.0.0.1:8080/api/v1/tasks/$C \
    | python3 -c "import sys,json;print(json.load(sys.stdin)['data']['state'])")
  [ "$S" = "DONE" ] && break; sleep 2
done
curl -s -H "Authorization: Bearer $RW_TOKEN" http://127.0.0.1:8080/api/v1/tasks/$C \
  | python3 -c "
import sys, json
d = json.load(sys.stdin)['data']['result_json']
print(f\"  → {d['total']} 条：实存 {d['verified']} ｜ 信息错配 {d['mismatch']} ｜ 疑似编造 {d['fabricated']}\")
for v in d['verdicts']:
    if v['status'] != 'verified':
        note = v['notes'][0] if v['notes'] else ''
        print(f\"  ⚠ {v['key']}: {v['status']}（{note[:58]}）\")"
sleep 3.5

say "④ 记忆：写入一条结论 → 跨会话召回（索引从磁盘现建）"
W=$(curl -s -X POST http://127.0.0.1:8080/api/v1/tasks \
  -H "Authorization: Bearer $RW_TOKEN" -H 'Content-Type: application/json' \
  -d '{"scene":"memory","action":"write","args":{"topic":"demo","content":"GIF 演示日：判据④ 实测 token 降 94.2%。","title":"demo"},"token_budget":2000}' \
  | python3 -c "import sys,json;print(json.load(sys.stdin)['data']['task_id'])")
sleep 4
R=$(curl -s -X POST http://127.0.0.1:8080/api/v1/tasks \
  -H "Authorization: Bearer $RW_TOKEN" -H 'Content-Type: application/json' \
  -d '{"scene":"memory","action":"recall","args":{"query":"判据 token 降幅"},"token_budget":2000}' \
  | python3 -c "import sys,json;print(json.load(sys.stdin)['data']['task_id'])")
sleep 4
curl -s -H "Authorization: Bearer $RW_TOKEN" http://127.0.0.1:8080/api/v1/tasks/$R \
  | python3 -c "
import sys, json
d = json.load(sys.stdin)['data']
hits = d.get('result_json', {}).get('hits', [])
print(f'  → 召回 {len(hits)} 条：' + (hits[0]['text'][:60] if hits else '（空）'))"
sleep 2

say "⑤ 治理收尾：成本台账（每次 LLM 调用按定价表结算）"
curl -s -H "Authorization: Bearer $RW_TOKEN" http://127.0.0.1:8080/api/v1/cost/summary \
  | python3 -c "
import sys, json
t = json.load(sys.stdin)['total']
print(f\"  → {t['calls']} 次调用，{t['tokens_in']}+{t['tokens_out']} tokens，\${t['price_micro']/1e6:.4f}\")"
sleep 2

say "✔ 全部完成 · 面板：http://127.0.0.1:8080/panel/"
sleep 4
