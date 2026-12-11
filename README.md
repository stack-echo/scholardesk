# ScholarDesk · 科研工作台

[![ci](https://github.com/stack-echo/scholardesk/actions/workflows/ci.yml/badge.svg)](https://github.com/stack-echo/scholardesk/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
![Go 1.24](https://img.shields.io/badge/Go-1.24-00ADD8?logo=go&logoColor=white)
![Python 3.11](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)

> 治理与评测优先、可私有化部署的科研工作流 Agent 工作台。
> Go 控制面管治理（权限门 / 审计 / 成本治理 / 数字溯源索引），Python 智能体面管干活。
> 用户零号是作者本人——每个功能都从真实的科研工作痛点出发，有 dogfooding 记录。

**一句话**：散装脚本 + 通用 Agent 产品各自缺的那一半，这里补齐——脚本没有治理，
通用产品没有科研纵深，ScholarDesk 把「权限门、全链路审计、成本治理、数字溯源、
记忆治理」做成平台默认值，并用预注册判据证明它确实更好用。

## 可验证的判据结果（预注册后实测）

| 判据 | 内容 | 实测 |
|---|---|---|
| ① watchdog 常驻性 | 注入 46 次真实文件变更（含保存风暴） | 检出 46/46，P95 延迟 0.1s |
| ② 统一接入层门禁 | 20 条越权注入（无 token / 错角色 / 超预算 / 数据级越限） | 应拦全拦，误拦为 0 |
| ③ 数字溯源 | trace-bench（全部来自作者真实论文的审稿事故） | core 7/7 + judge 3/3 ｜ 真实草稿两轮抽检 97.4%（剔除噪声） |
| ④ 平台 vs 散装脚本 | 同一任务集对照实验 | token 降 94.2%（7825 vs 134246） |

判据脚本与原始报告在 `evals/`（criteria 目录已冻结，改要开 ADR）。
每个对外数字的测量方法与复现命令见 [docs/数字口径表.md](docs/数字口径表.md)。

## 架构

```
┌────────────────────── Go 控制面 ──────────────────────┐
│ REST 网关（authz + 成本门禁）/ Redis Stream 任务队列    │
│ gRPC 事件服务（审计落库 / 溯源索引 / 成本结算）          │
│ watchdog 文件变更监听 / 超时任务回收器 / SQLite(WAL)     │
└──────────── gRPC + Protobuf 契约边界 ──────────────────┘
┌──────────────────── Python 智能体面 ───────────────────┐
│ worker：消费任务 → 统一接入层（注册表+数据分级校验）      │
│  → 场景执行 → 事件流上报（工具调用/进度/token 用量）      │
│ 场景：文献检索 / PDF 解析 / 文献 QA / 数字溯源 / 记忆治理 │
└────────────────────────────────────────────────────────┘
```

**数据分级（设计文档 §14）**：L0 公开可过 API；L1（在审论文）只走本地工具；
L2 永不进任何工具；未定级默认 L1。接入层在调用前强制校验，拒绝即记审计。

## 快速开始

```bash
# 前置：Go 1.24 / uv / Redis / buf；cp .env.example .env 并填密钥（RW_JWT_SECRET 等）
redis-server --daemonize yes
cd control-plane && go build -o bin/control-plane ./cmd/control-plane && cd ..
set -a && source .env && set +a && control-plane/bin/control-plane -config config.yaml   # 终端 1
cd agent-plane && PYTHONPATH=gen:. uv run python worker.py                                # 终端 2

# 签发 admin token，提交一个文献检索任务
TOKEN=$(control-plane/bin/control-plane token -config config.yaml -role=admin -sub=me)
curl -X POST 127.0.0.1:8080/api/v1/tasks -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"scene":"lit-workflow","action":"search","args":{"query":"graph rag survey","max_results":"3"},"token_budget":50000}'
curl 127.0.0.1:8080/api/v1/tasks/{task_id} -H "Authorization: Bearer $TOKEN"
```

只读 Web 面板：`http://127.0.0.1:8080/panel/`（审计列表 + 成本图表 + 溯源查询，
localStorage 注入 admin token）。

## E2E 演示：提交论文工作包 → 带数字溯源的报告

![E2E 演示](docs/demo/e2e-demo.gif)

一条命令跑完八个阶段（watchdog 闭环 → 溯源扫描 → 归属判断 → 报告渲染 →
文献 QA → 引用核验 → 跨会话记忆 → 治理收尾）：

```bash
RW_TOKEN=$TOKEN python3 scripts/e2e_demo.py        # 全程约 4 分钟
RW_TOKEN=$TOKEN python3 scripts/e2e_demo.py --no-watchdog   # 跳过 live 解析
RW_TOKEN=$TOKEN python3 scripts/trace_query.py 86.57        # 溯源索引 CLI 检索
RW_TOKEN=$TOKEN python3 scripts/soak_stability.py --minutes 30  # 稳定性 soak
```

溯源报告长这样（真实产出的开头）：

```markdown
# 数字溯源报告 2026-12-09-111251

- 草稿数字总数：200
- 可溯源：12 ｜ 存疑：136（含低置信警示件 112，建议人工核） ｜ 无法溯源：52
- LLM 归属判断次数：83（多候选才判断，结果缓存）
- 状态口径：conf≤0.6 的归属（零重叠警示/等价多行代表）渲染为存疑

| 数字 | 状态 | 出处 |
|---|---|---|
| 82.5\% | attributed | `decimer_qt3045_eval.log:29` |
| 2,294 | ambiguous | `decimer_qt3045_eval.log:15` |
| 2,381 | untraceable | — |
```

## 功能地图

| 功能 | 状态 | 说明 |
|---|---|---|
| F1 文献检索入库 | ✅ | arXiv 检索 → 下载 → 解析入库，统一接入层 |
| F2 PDF 解析 | ✅ | MinerU 主力 / Docling 备（自动降级留痕），行号确定性后处理 |
| F3 文献 QA | ✅ | BM25 检索 → LLM 作答 → 出处确定性核验，无证据拒答 |
| F4 数字溯源 | ✅ 旗舰 | 日志扫描 → 阶梯归属（紧容差→放宽→派生族）→ 报告；judge 缓存 |
| F5 画图 | ✅ | PaperBanana 文生图（架构图），L0 脱敏纪律 |
| F6 引用核验 | ✅ | 存在性核验（CrossRef/arXiv/OpenAlex 三源，零 LLM）+ claim-引用匹配（judge 判支撑度，证据原句可核验）+ 扩库（cite/expand：bib → arXiv 源解析 → 下载解析入库，幂等批处理） |
| F7 写作 | 已砍 | ADR-005：槽位由 F10 记忆治理取代 |
| F8 自动同步 | ✅ | watchdog → 解析 → 索引闭环，丢文件即触发 |
| F10 记忆治理 | ✅ | 重复/过期/漂移确定性检测 → diff 提案 → HITL 批准执行（信息保留率 100% 的 bench） |
| 只读面板 | ✅ | 审计 / 成本 / 溯源三个只读端点，面板自己抓出过 3 个生产 bug |

## 仓库结构

| 目录 | 内容 |
|---|---|
| `control-plane/` | Go 控制面（gateway / eventsrv / scheduler / watchdog / cost / store） |
| `agent-plane/` | Python 智能体面（worker / integrations / retriever / tracelib / memory*） |
| `proto/` | gRPC 契约（两面的唯一接口定义处，§6 冻结层） |
| `scripts/` | E2E 演示 / 溯源 CLI / 稳定性 soak |
| `evals/` | 判据脚本（criteria 冻结）/ 基准数据 / 对账报告 |
| `docs/` | 设计文档 / ADR / devlog（dogfooding 记录）/ 竞品精读 / 交接单 |

## 文档导航

- 设计权威：`docs/design/`（技术设计管字段级实现约定）
- 决策记录：`docs/adr/`（ADR-001~008，已定案不重开）
- 开发日志：`docs/devlog/`（每个 dogfooding 发现都有记录）
- 交接单：`docs/HANDOFF.md`（新会话读这一个文件即可接管）
- 版本沿革：`CHANGELOG.md`（各版本验收依据见 `evals/` 与 `docs/devlog/`）
