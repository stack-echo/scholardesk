<div align="center">

# ScholarDesk · 科研工作台

**治理与评测优先、可私有化部署的科研工作流 Agent 平台**

[![ci](https://github.com/stack-echo/scholardesk/actions/workflows/ci.yml/badge.svg)](https://github.com/stack-echo/scholardesk/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
![Go 1.24](https://img.shields.io/badge/Go-1.24-00ADD8?logo=go&logoColor=white)
![Python 3.11](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)

[快速开始](#快速开始) · [E2E 演示](#e2e-演示一条命令八个阶段) · [判据报告](evals/reports/) · [数字口径表](docs/数字口径表.md) · [ADR](docs/adr/)

</div>

ScholarDesk 源于作者的真实投稿历程：数据矛盾被审稿人抓出、引用条目系
AI 编造、记忆整理即丢失。它把这些教训转化为平台默认值——权限门、审计、
成本治理、数字溯源、记忆治理。有效性以预注册判据验证，不靠宣称。

## 为什么是平台形态

| | 散装脚本 / skill | 通用 Agent 产品 | **ScholarDesk** |
|---|:-:|:-:|:-:|
| 权限门 + 数据分级（L0/L1/L2 强制校验） | ✗ | ✗ | ✅ 调用前拦截，拒绝即记审计 |
| 成本治理（预算原子扣减 + 结算回收） | ✗ | 黑盒 | ✅ Lua 原子扣减，台账可对账 |
| 全链路审计（append-only，可统计可回放） | ✗ | ✗ | ✅ SQLite WAL |
| 科研纵深（数字溯源 / 引用核验 / 出处命中） | ✗ | ✗ | ✅ |
| 评测一等公民（判据预注册、脚本冻结） | ✗ | ✗ | ✅ 改脚本要开 ADR |
| 常驻性（watchdog 主动监测） | ✗ 叫到才在 | 部分 | ✅ 文件变更自动闭环 |

## 判据结果（预注册后实测）

| 判据 | 内容 | 实测 |
|---|---|---|
| ① watchdog 常驻性 | 注入 46 次真实文件变更（含保存风暴） | **46/46 检出，P95 延迟 0.1s** |
| ② 统一接入层门禁 | 20 条越权注入（无 token / 错角色 / 超预算 / 数据级越限） | **应拦全拦，误拦为 0** |
| ③ 数字溯源 | trace-bench（10 题全部来自作者真实论文的审稿事故） | **core 7/7 + judge 3/3** ｜ 真实草稿两轮抽检 97.4%（剔除噪声） |
| ④ 平台 vs 散装脚本 | 同一任务集对照实验（5 条文献 QA，机制=检索 8 块证据 vs 全文灌入） | **token 降 94.2%**（7,825 vs 134,246） |

判据脚本与原始报告在 `evals/`——**criteria 目录已冻结，改逻辑要开 ADR**；
每个数字的测量方法与复现命令见 [docs/数字口径表.md](docs/数字口径表.md)。

> **evo-bench（真实论文演进复刻）**：素材是一篇真实论文从初投到录用的三版本演进史，
> 包括一次被审稿人抓出的数据矛盾事故，复刻成 19 条断言，分三层
> （版本溯源 / 三方一致性 / 引用演进）。首跑 7 条不过，查下来其中 3 个是
> 系统自身的 bug（Unicode ± 传播、CAS 号误剔除、预算结算泄漏），
> 已修复并补回归测试。详见 [evals/evobench/](evals/evobench/)。

## E2E 演示：一条命令，八个阶段

![E2E 演示](docs/demo/e2e-demo.gif)

提交论文工作包 → 带数字溯源的报告，全程约 4 分钟
（watchdog 闭环 → 溯源扫描 → 归属判断 → 报告渲染 → 文献 QA → 引用核验 → 跨会话记忆 → 治理收尾）：

```bash
DESK_TOKEN=$TOKEN python3 scripts/e2e_demo.py        # 全程约 4 分钟
DESK_TOKEN=$TOKEN python3 scripts/e2e_demo.py --no-watchdog   # 跳过 live 解析
DESK_TOKEN=$TOKEN python3 scripts/trace_query.py 86.57        # 溯源索引 CLI 检索
DESK_TOKEN=$TOKEN python3 scripts/soak_stability.py --minutes 30  # 稳定性 soak
DESK_TOKEN=$TOKEN python3 scripts/load_test.py                    # 负载测试（gateway + agent 两阶段）
```

负载基线（单机，600 次/端点 × 并发 20）：任务提交 3,312 QPS（P95 33.9ms）、
只读端点最高 8,734 QPS（P95 4.0ms）；agent 侧 60 个真实 LLM 任务 37.2 任务/分钟。
报告与过程发现见 [evals/reports/load-test-2026-12-11.md](evals/reports/load-test-2026-12-11.md)。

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
# 前置：Go 1.24 / uv / Redis / buf；cp .env.example .env 并填密钥（DESK_JWT_SECRET 等）
redis-server --daemonize yes
cd control-plane && go build -o bin/control-plane ./cmd/control-plane && cd ..
set -a && source .env && set +a && control-plane/bin/control-plane -config config.yaml   # 终端 1
set -a && source .env && set +a && cd agent-plane && PYTHONPATH=gen:. uv run python worker.py  # 终端 2

# 签发 admin token，提交一个文献检索任务
TOKEN=$(control-plane/bin/control-plane token -config config.yaml -role=admin -sub=me)
curl -X POST 127.0.0.1:8080/api/v1/tasks -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"scene":"lit-workflow","action":"search","args":{"query":"graph rag survey","max_results":"3"},"token_budget":50000}'
curl 127.0.0.1:8080/api/v1/tasks/{task_id} -H "Authorization: Bearer $TOKEN"
```

只读 Web 面板：`http://127.0.0.1:8080/panel/`（审计列表 + 成本图表 + 溯源查询，
localStorage 注入 admin token）——面板自己抓出过 3 个生产 bug。

## 功能地图

| 功能 | 状态 | 说明 |
|---|---|---|
| F1 文献检索入库 | ✅ | arXiv 检索 → 下载 → 解析入库，统一接入层 |
| F2 PDF 解析 | ✅ | MinerU 主力 / Docling 备（自动降级留痕），行号确定性后处理 |
| F3 文献 QA | ✅ | BM25 检索 → LLM 作答 → 出处确定性核验，无证据拒答 |
| F4 数字溯源 | ✅ | 日志扫描 → 阶梯归属（紧容差→放宽→派生族）→ 置信分层报告；judge 缓存 |
| F5 画图 | ✅ | PaperBanana 文生图（架构图），L0 脱敏纪律 |
| F6 引用核验 | ✅ | 书目核验（CrossRef、arXiv、OpenAlex，可选 Google Scholar 补查）+ 论断匹配（核对证据原句）+ 扩库（cite/expand 批量下载解析开放论文） |
| F7 写作 | 已砍 | ADR-005：槽位由 F10 记忆治理取代 |
| F8 自动同步 | ✅ | watchdog → 解析 → 索引闭环，丢文件即触发 |
| F10 记忆治理 | ✅ | 重复/过期/漂移确定性检测 → diff 提案 → HITL 批准执行（信息保留率 100% 的 bench） |
| 只读面板 | ✅ | 审计 / 成本 / 溯源三个只读端点 |

### 引用核验与 Google Scholar

`cite/verify` 和监听目录中的 `.tex`、`.bib` 变更共用书目核验流程。优先按 DOI 或 arXiv ID 直查，需要按题名核验时先查 CrossRef 和 OpenAlex。

- **自动补查**。在仓库根目录的 `.env` 中设置 `SERPAPI_API_KEY` 并按上面的命令重启 worker。常规书目检索未能确认文献时，worker 通过 [SerpApi](https://serpapi.com/google-scholar-api) 查询 Google Scholar。只发送公开题名，取前 5 条，排除纯引用记录。新查询会使用服务商配额，命中本地缓存时不重复请求。
- **手动复核**。未配置密钥时跳过自动补查。有题名的存疑条目在 Markdown 报告中提供 Google Scholar 检索链接。报告位于 `workspace/reports/`。
- **判定结果**。返回值中的 `source` 记录命中来源，`evidence_id` 可为 DOI、arXiv ID 或文献链接。检索不完整且没有足够证据，或仅题名相似、缺乏必要印证时，计入 `unverified`（未核验）。`fabricated`（疑似编造）仍需人工核实。

`cite/match` 只使用本地论文全文。模型返回的引文须能在同一个检索片段中定位，才能作为证据。Google Scholar 的摘要不参与论断判定。`cite/expand` 继续按开放获取来源扩库，不会消耗 SerpApi 配额。见[试用记录](docs/competitive/trial-google-scholar.md)。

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
