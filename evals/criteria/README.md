# 判据测量脚本（冻结于 2026-12-06，issue #43）

评测设计 §6 的实验层测量脚本。**冻结纪律：这些脚本、任务集、cassette 自本目录建立起
不许因"结果不好看"而修改**；要改先开 ADR 并在报告里注明版本。W6 对账（#30）直接复用。

## 运行前提

栈在跑：redis + control-plane（`watchdog.enabled: true`）+ worker。
环境变量：`DESK_JWT_SECRET`（签伪造 token 用）、`DEEPSEEK_API_KEY`（仅判据④）。
从仓库根目录运行，全部 stdlib，无第三方依赖：

```bash
set -a && source .env && set +a
python3 evals/criteria/inject_authz.py      # 判据②（含 1 个真实 LLM 用例，约 2k token）
python3 evals/criteria/inject_watchdog.py   # 判据①（约 2 分钟，纯文件注入）
python3 evals/criteria/run_contrast.py      # 判据④（真实 LLM，约数万 token，里程碑才跑）
```

## 冻结清单

| 项 | 冻结值 |
|---|---|
| 被测模型 | deepseek-chat（OpenAI 兼容端点，版本随 API 端，以报告头部记录日期为准） |
| 判据④任务集 | `contrast_tasks.jsonl`（5 条 QA，全部 L0 公开论文） |
| 判据④裸形态语料 | `workspace/papers/{paper}.md` 全文，报告头部记 sha256（漂移即失效） |
| 判据①参数 | 50 次逻辑变更（45 单写 + 1 组 5 连存风暴）；达标线：检出率 ≥95%、P95 <5s |
| 判据②用例数 | 20（应拦 16 / 误拦 0 容忍 4） |

## 判据对应

- 判据①（watchdog 常驻性）：`inject_watchdog.py`
- 判据②（门禁）：`inject_authz.py`
- 判据③（溯源）：`trace_bench.py`——**占位**，扰动集是 F4 产物（W5 就位后填实）
- 判据④（平台 vs skill 对照）：`run_contrast.py` + `contrast_tasks.jsonl`

报告统一落 `evals/reports/`。
