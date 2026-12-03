# ScholarDesk · 科研工作台

> 治理与评测优先、可私有化部署的科研工作流 Agent 工作台。
> Go 控制面（权限门 / 审计 / 成本治理）+ Python 智能体面（Deep Agents / LangGraph），gRPC + Protobuf 契约边界。
> 用户零号是作者自己（dogfooding）。

## 为什么不用现成的通用工作台

1. 造工作台的能力 > 会用工作台；
2. 数据主权：私有化部署，数据不出域；在审论文内容不进模型 API，只走本地解析；
3. 治理层是通用产品的盲区：权限门、全链路审计、成本治理、内置评测；
4. 垂直深度：科研工作流（文献精读、实验追踪、数字溯源）没有现成工作台覆盖。

## 架构

```
┌─────────────────────────── Go 控制面 ───────────────────────────┐
│ API 网关 / 会话与任务调度 / 权限门（危险操作确认） / 审计日志      │
│ 成本治理（token 预算、模型路由）/ Redis 异步队列 / OTel 追踪       │
└─────────────── gRPC + Protobuf 契约边界 ─────────────────────────┘
┌────────────────────────── Python 智能体面 ───────────────────────┐
│ Deep Agents（LangGraph 运行时）：规划、虚拟文件系统、子智能体      │
│ MCP 工具接入 / Skills 按需加载 / md 文件分层记忆 / 上下文工程      │
└──────────────────────────────────────────────────────────────────┘
┌────────────────────────── 场景包机制 ────────────────────────────┐
│ v1 科研场景包：数字溯源（旗舰）、画图（集成）、引用核验（集成）、   │
│ 非防御性写作（特色）、arXiv 检索精读、论文笔记、实验追踪            │
└──────────────────────────────────────────────────────────────────┘
```

## 仓库结构

| 目录 | 内容 |
|---|---|
| `control-plane/` | Go 控制面（go.mod） |
| `agent-plane/` | Python 智能体面（uv / pyproject.toml） |
| `proto/` | gRPC 契约（两面的唯一接口定义处） |
| `scene-packs/` | 场景包 |
| `evals/` | 评测脚本与基准数据 |
| `docs/` | 设计文档 / ADR / devlog / 竞品精读 / 背景调研 |

## 快速开始

```bash
# 前置：Go 1.24 / uv / Redis（brew install redis）/ buf；cp .env.example .env 并填密钥
make redis        # 起 Redis（docker compose；或本地 redis-server）
make server       # 终端 1：控制面（HTTP :8080 + gRPC :50051，仅 127.0.0.1）
make worker       # 终端 2：agent 面 worker（消费任务队列）

# 发一个 F1 文献检索任务（签发 admin token → 提交 → 查状态）
TOKEN=$(control-plane/bin/control-plane token -config config.yaml -role=admin)
curl -X POST 127.0.0.1:8080/api/v1/tasks -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"scene":"lit-workflow","action":"search","args":{"query":"graph rag survey","max_results":"3"}}'
curl 127.0.0.1:8080/api/v1/tasks/{task_id} -H "Authorization: Bearer $TOKEN"
```

任务全程落审计（`data/rw.db` 的 `audit_records` 表），入库文献可查（`papers` 表）。

## 文档导航

- 设计权威：`docs/design/`（技术设计管字段级实现约定）
- 流程规范：`docs/process.md`
- 决策记录：`docs/adr/`
- 开发日志（dogfooding 记录）：`docs/devlog/`
- 背景与调研：`docs/background/`
