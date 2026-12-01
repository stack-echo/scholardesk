# 精读笔记 · shareAI-lab/learn-claude-code

> 2026-12-01｜W1 issue #4｜仓库：https://github.com/shareAI-lab/learn-claude-code ｜MIT｜约 8.1 万 star
> 精读范围：主 README + 新版 17 章主线（s01-s17）全部章节 README，重点章（s01/03/04/06/08/09/10/12/14/16/17）逐段读，其余章（s02/05/07/11/13/15）读主线概述。
> 一句话定位：**从零手搓 agent harness 的教学仓库**——不是"照抄源码"，而是"理解核心设计，然后自己构建"。

---

## 1. 核心心智模型（本仓库最有价值的部分）

**Agency 来自模型，Harness 让 agency 落地。** "开发 Agent"只有两种本义：训练模型，或构建 harness。绝大多数人（包括本项目）做的是后者：

```
Harness = Tools + Knowledge + Observation + Action Interfaces + Permissions
```

对"提示词水管工"的批判很锋利：把 LLM 调用用 if-else 和节点图串起来不是 agent，是"有着宏大妄想的 shell 脚本"、GOFAI 的现代还魂。**Claude Code 的优雅在于它没做的事**——不替模型做判断，给模型工具/知识/上下文管理/权限边界，然后让开。

**对本项目的意义**：这正是 ScholarDesk 的立身之本——我们就是 harness 工程（且比教学仓库多一层 Go 治理面）。面试话术可直接引这条线："我精读过 harness 的从零实现，所以清楚 Deep Agents 每个抽象在解决什么问题"（方案弹药库 #3 的素材）。

## 2. 17 章机制地图

| 章 | 机制 | 一句话 |
|---|---|---|
| s01 | Agent Loop | 一个 while True + 一个 bash 工具 = 最小 agent，30 行 |
| s02 | Tool Use | 加工具 = 往 dispatch map 注册 handler，循环不动 |
| s03 | **Permission** | 三道闸门：硬拒绝 → 规则匹配 → 用户审批 |
| s04 | **Hooks** | 四事件（UserPromptSubmit/PreToolUse/PostToolUse/Stop），扩展挂在外面，循环保持干净 |
| s05 | TodoWrite | 先列计划再动手；整表替换契约 |
| s06 | **Subagent** | 全新 messages[]，只回最终文本；隔离的是消息不是进程 |
| s07 | Skill Loading | 技能先列目录、用到再展开，不全塞 system prompt |
| s08 | **Context Compact** | 四步压缩：转存 → 裁剪 → 替换旧结果 → 摘要（成本/信息损失递增排序） |
| s09 | **Memory** | 一记忆一文件 + 索引 + 选择性召回 + 整理合并 |
| s10 | **Task System** | 任务落盘 `.tasks/*.json`，blockedBy 依赖图，claim/complete 状态机 |
| s11 | Background Tasks | 慢操作丢后台线程，完成后注入通知 |
| s12 | **Cron Scheduler** | 到期入队、Agent 空闲交付、durable 持久化、至少一次语义 |
| s13 | Agent Teams | 持久队友 + 收件箱 + 原子认领 + 任务绑定 worktree |
| s14 | **MCP** | 工具发现、`mcp__{server}__{tool}` 命名空间、**宿主侧权限策略** |
| s15 | Integrated Harness | 所有机制归到同一个循环 |
| s16 | **Workflow Runtime** | 编排形状固定就写进代码；journal + 稳定调用键 → 断点续跑 |
| s17 | **Goal Loop** | 模型想停 ≠ 目标完成；独立判断器读对话决定继续/结束 |

## 3. 重点章精读要点

### s03 Permission —— 三道闸门
硬拒绝表（`rm -rf /`、`sudo`）→ 规则匹配（工作区外访问、破坏性命令正则）→ 用户审批。教学代码自己声明：deny list 是字符串匹配，"不能视为完整的安全边界"。**注意它的权限判断跑在 agent 进程内的循环里**——这是教学简化，不是架构主张。

### s04 Hooks —— 挂在外面
PreToolUse 返回非 None 即阻止执行；Stop hook 返回消息则强制循环继续（s17 goal loop 就靠这个）。循环只调 `trigger_hooks()`。**权限、日志、副作用都是 hook，不是循环的一部分。**

### s06 Subagent —— 隔离的是消息
子 agent 用全新 messages[]、共享 WORKDIR 和 hooks、只回最终文本、不许再委派（SUB_TOOLS 无 task）。对应 Deep Agents 内置子智能体；Anthropic 多智能体研究系统靠上下文隔离把内部评测提升 90.2%（方案第四节已引）。

### s08 Context Compact —— 确定性优先的样板
四步按"信息损失 × 调用成本"升序排列：① 大结果转存磁盘留路径+预览；② snip 裁剪（保护 tool_use/tool_result 配对——孤立的 tool_result 会让下一次 API 请求直接无效）；③ micro_compact 把旧结果替换成 `[saved at <path>]`；④ 才轮到模型摘要。前三步零 API 调用、完全可恢复。**这与我们的"确定性下沉"（ADR-002）是同构思想在上下文层的体现**——先免费手段，后付费手段。Deep Agents 的 SummarizationMiddleware 是这套的工业版。

### s09 Memory —— 选择性存储，不是 transcript 备份
- 存储：`.memory/*.md` 一记忆一文件（YAML frontmatter：name/description/type），`MEMORY.md` 索引；
- 召回：先让轻量模型调用从索引选 ≤5 条（失败降级关键词匹配），再加载正文；build_system 声明"记忆是背景知识，与当前请求冲突时以当前请求为准"；
- 提取：回合结束后模型产候选，**scope 检查**——`persistent` 才入库，`current_task` 级（"这次别创建文件"）拒绝，防临时指令泄漏成永久规则；
- 整理：达阈值后合并去重，先快照再替换，失败回滚。
→ 我们 W4 的 md 分层记忆（issue #23）直接参考这套四子系统（筛选/提取/整理/召回）。

### s10 Task System —— todo 与 task 的分层
TodoWrite 是 Agent 自己的执行清单（进程内）；Task System 是可认领、可追踪、跨会话的任务图（落盘、blockedBy、owner）。两阶段建图（先建节点再补边）是因为同一条回复里的并发工具调用拿不到彼此的运行时 ID。**对应我们的分层：Deep Agents 的 write_todos = s05，控制面 scheduler + tasks 表（Redis Stream + SQLite）= s10 的工业化。**

### s12 Cron —— "用完即走"型 harness 的天花板
作者自己写明边界："Agent 进程关闭后，调度线程也会停止；需要在 Agent 关闭时仍按时执行，应使用系统 crontab / systemd timer / 外部调度服务。"**这句话就是我们平台形态判决书上的证人证词**：会话内 cron 解决不了常驻性，判据①（watchdog）和 arXiv 每日追踪在结构上只有常驻控制面能承载（方案 v1.5 的论证，s12 是现成佐证）。

### s14 MCP —— 不信任 server 自报
`readOnlyHint`/`destructiveHint` 来自 server，不作授权依据；宿主侧维护 `MCP_HOST_POLICY`（(server, tool) → allow/confirm），未配置默认要确认。工具命名 `mcp__{server}__{tool}`，规范化后查冲突与 64 字符上限；工具输入错误包成 tool_result 喂回模型而不是崩循环。**宿主侧策略不信任集成方自报 = 我们统一接入层 data_level_max 校验（§14）的同款设计**，W2 的 mcp-client（issue #13）照此做。

### s16 Workflow Runtime —— 编排形状固定就写进代码
- 模型决定单步，脚本决定编排；`Workflow` 作为一个工具进入主循环，背后是宿主注册的可信脚本；
- 原语：`agent({schema})`（结构化输出，不合法重试一次）、`parallel`（等齐屏障）、`pipeline`（不等齐，逐项流动）、`phase/log/workflow`（嵌套仅一层）；
- **journal 断点续跑**：每次 agent() 按调用内容（kind|label|prompt|schema）算稳定哈希做 key——不能用完成顺序当 key（并发下两次跑会错位）。resume 时未改调用直接命中缓存；
- 失败分支先等其他分支收尾再抛错，保证 journal 完整可续。
→ 方案里"确定性评审流水线直接落 LangGraph 图"的理论依据就在这章；journal 的稳定 key 设计可原样搬到我们的持久缓存（增量处理）。

### s17 Goal Loop —— 独立判断器
模型不再调工具只代表本轮想停；Goal Stop hook 把"目标是否完成"交给**另一次独立模型调用**（无工具、只读对话、按具体结果判断、不信口头宣称）。后台任务未完时 defer 不判断；判断失败则交还控制权而不是假装成功。→ 与我们的评测纪律同构：judge 与被测系统分离（评测设计 v1.3 已升级为"异家强模型"）；失效时不宣称成功的原则也一致。

## 4. 对 ScholarDesk 的映射与行动项

| 课程机制 | 我们的对应物 | 差异/增量 |
|---|---|---|
| s01 循环 | Deep Agents（LangGraph 运行时） | 用现成 harness，精力放治理层 |
| s03 三道闸门 | 控制面 authz + 数据级校验 | **移出 agent 进程**：治理面与执行面机制层隔离（技术设计 §10），agent 角色连 AuditService 都不能调 |
| s04 hooks | 统一接入层 invoke 四件事（§10.3） | hook 平台化：审计/成本/分级校验是架构默认值 |
| s05 todo / s10 task | write_todos / 控制面 scheduler | 分层已在底座+控制面各就各位 |
| s06 子智能体 | Deep Agents 内置 | 直接用，不重复造 |
| s08 压缩 | Deep Agents SummarizationMiddleware | 思想同源：确定性优先 |
| s09 记忆 | W4 md 分层记忆（#23） | 借四子系统设计；落到 Deep Agents 文件后端 |
| s12 cron | 控制面常驻 + watchdog | **教学仓库自证盲区 = 我们的生态位**（判据①） |
| s14 MCP | mcp-client（#13）+ 注册表 | 宿主侧策略 + 命名空间 + 错误不出工具边界 |
| s16 workflow | LangGraph 确定性流水线 + 持久缓存 | journal 稳定 key 设计直接借鉴 |
| s17 goal loop | evals 的 LLM-as-judge | 判断器独立；v1.3 升级为异家模型 |

**面试可用的一句话**："learn-claude-code 把 harness 拆成 17 个机制逐个讲透，但它自己也承认 cron/权限在会话内的天花板——我的工作台就是把这些机制放进一个常驻 Go 控制面，加上它们没有的治理层。"

## 5. 遗留问题（不阻塞）

- [ ] s02/05/07/11/13/15 只读了主线概述，W2 写 mcp-client 前值得补读 s14 的 code.py 细节（模拟 server → 真实 stdio transport 的差异）；
- [ ] s13 的 worktree 任务隔离对"投稿前 CI 门禁"场景可能有启发，W8 前用不到；
- [ ] 姊妹仓库 claw0（心跳 + cron + IM 通道的常驻 harness）与我们的控制面常驻思路重合，可作竞品精读候补。
