# ADR-009: 冻结层改名 rw → desk（外部评审 P0 项）

状态: 已接受 | 日期: 2026-12-15

## 背景

项目对外名称为 ScholarDesk，但内部代号仍是早期的 `rw`：proto 包
`rw.v1`、Redis 键 `rw:stream:tasks` / `rw:cost:budget:u0` / `rw:task:*`、
环境变量 `RW_JWT_SECRET` / `RW_TOKEN`。外部评审（2026-12-15 仓库通读）
将其列为 P0：clone 者第一眼会问"为什么满仓库 rw"；项目无外部用户，
现在改是成本最低的时机。

这些标识全部位于技术设计 §6 冻结层（proto 包名、Stream 键名、Redis 键），
按纪律须以 ADR 记录变更——本 ADR 即该程序。

## 决策

全量改名 `rw` → `desk`：

| 面 | 变更 |
|---|---|
| proto | `package rw.v1` → `desk.v1`；`proto/rw/v1/` → `proto/desk/v1/`；go_package 同步；buf 双侧重新生成 |
| Redis 键 | `rw:stream:tasks(.dlq)` → `desk:stream:tasks(.dlq)`；`rw:cost:budget:u0` → `desk:cost:budget:u0`；`rw:task:reserved:` / `rw:task:used:` → `desk:task:*` |
| 环境变量 | `RW_JWT_SECRET` → `DESK_JWT_SECRET`；脚本用 `RW_TOKEN` → `DESK_TOKEN`；config.yaml 注释同步 |
| 可见文档 | README / HANDOFF / 快速开始等前瞻文档同步改 |
| 运行时迁移 | 停栈 → `RENAME` 迁移存活 Redis 键（预算余额保留）→ 起栈冒烟 |

**不改**：devlog 与 ADR-001~008 等历史记录中的 `rw` 字样——它们是日期化的
事实记录，改写即伪造历史；本 ADR 之后的文档一律用新名。

## 理由

- 改名纯属标识符替换，无语义变化，风险可控；双侧门禁（Go test / ruff+pytest）
  + 全仓 grep 扫描兜底；
- 一次性疼痛换长久的对外一致性——越拖，devlog、报告、外部引用里的旧名越多；
- 历史记录不改名是有意的：单一事实源纪律下，当日记录保持当日事实。

## 后果

- 技术设计 §6 的冻结清单更新为新键名/包名（改名后冻结继续生效）；
- 本地 `.env`（不入库）需同步改 `DESK_JWT_SECRET`；运行中的栈须迁移后重启；
- 任何合入中的分支须 rebase。
