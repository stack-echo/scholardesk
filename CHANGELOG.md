# Changelog

本仓库遵循 [Conventional Commits](https://www.conventionalcommits.org/)，
版本号遵循语义化版本。各版本的验收依据见 `evals/` 与 `docs/devlog/`。

## [v1.0.0] - 2026-12-09

W5–W7：溯源旗舰功能、四判据对账、只读面板、记忆治理、E2E 演示与稳定性。

### Added

- **F4 数字溯源全链路**（旗舰）：`trace_entries` 表与确定性数字抽取（W5-#26）→
  `trace/attribute` 阶梯归属场景（W5-#27，ADR-006）→ 报告确定性渲染零 token
- **trace-bench 判据③**：10 题全部来自真实论文审稿事故，core 7/7 + judge 3/3；
  派生匹配收窄为乘积族（ADR-006 修订）
- **W6 四判据对账**：watchdog 检出 46/46 P95 0.1s ｜ 门禁 20/20 ｜ 溯源 core 7/7 ｜
  平台 vs 裸 agent 对照实验 token 降 94.2%（四判据全过，报告 `evals/reports/w6-criteria-2026-12-07.md`）
- **只读 Web 面板**（#37）：审计列表 + 成本图表 + 溯源查询三端点，内嵌 HTML 无外部依赖
- **F10 记忆治理**（#42，ADR-005）：重复/过期/漂移确定性检测 → diff 提案 → HITL 批准执行，
  bench 信息保留率 100%
- **E2E 演示**（#38）：`scripts/e2e_demo.py` 七阶段全链路 + `docs/demo/demo_run.sh` 录屏剪辑版
- **F5 画图**：PaperBanana generate 路线启用（VLM + 文生图经千问 MaaS），draw/diagram 场景
- **溯源工具链**：`trace_query.py` CLI、trace 索引幂等化（0005 迁移唯一索引）、
  `trace_spotcheck.py` 真实数据抽检（预注册判定协议）
- **长任务稳定性**（#36）：#48 崩溃形态三件套根修

### Fixed

- **#33 溯源准确率修复包**（三轮，复检达标 95%/剔除噪声 97.4%）：
  - A-D：LaTeX `\%`/千分位/±传播归一化、直接匹配零重叠分级、索引噪声过滤、出处自证
  - E/F：派生拒判改 untraceable、候选排序去短路、derived-scale 族移除、派生候选卫生过滤
  - G-N：整数形态近源值过滤、单位守卫（ms/s/GB 语境）、小整数多候选 ambiguous 零 LLM、
    judge 舍入容差不跨量纲、零重叠护栏补洞、judge 置信下限 0.5、同值等价类代表行 conf 0.6
  - 报告渲染层置信分层：conf≤0.6 的归属渲染为"存疑"（内部状态不动，冻结 bench 不受影响）
- 面板自查抓出三个生产 bug：cost_ledger 缺迁移（0004）、定价表单位错 1000 倍、
  token_usage 上报用集成名而非 model id
- W6 对账抓出假达标事故：判据④ 首轮 0 token 误判达标，根因数据分级合并语义，已修 + 回归测试
- 记忆治理 bench 抓出同分钟重复条目双删 bug（`re.sub` 加 `count=1`）
- judge 端点改千问 MaaS 兼容模式，qwen-max 正式就位（LitQA2 重判 6/7 与顶班裁判逐题一致）

### Documentation

- README 定稿（#39）：判据成绩、架构图、E2E GIF、功能地图
- 全仓对外口径统一清洗；W1–W4 小结落档
- 溯源判定协议与复检报告留档（`evals/reports/trace-spotcheck-*.md`）

## [v0.2.0] - 2026-12-06

W2–W4：治理内核收口 + F2/F3 功能 + watchdog/记忆/自动同步。

### Added

- **统一接入层收口**：invoke 四件事（数据级校验 → 调用 → 审计 → 成本）+ 注册表驱动降级链
- **成本治理**：Lua 原子预算扣减 + cost_ledger 台账
- **OTel 埋点穿通**：trace_id 全链 32-hex，gateway → Stream → agent → 事件/审计同 trace
- **authz 拒绝落审计**：authz_deny 写入钩子
- **F2 PDF 解析**：MinerU 主力 / Docling 兜底，10 篇真实论文 10/10 成功
- **F3 文献 QA**：lit-qa-bench 基线——拒答 100%、出处命中 97.4%
- **watchdog 文件监听**：fsnotify + 去抖 + 递归监听 + 任务入队（5 次连存合并为 1 事件）
- **md 分层记忆**（#23）与 **F8 自动同步闭环**（#24）
- HANDOFF 交接单机制：新会话一个文件接管全部上下文

### Fixed

- F1 真实验收：解析器对齐 arxiv-mcp 真实格式、path 指向真实落盘点

## [v0.1.0] - 2026-12-03

W1：仓库骨架、契约定义、双平面最小链路。

### Added

- 建仓：目录骨架、ADR-001~003、pre-commit 与 CI
- 设计定案落档：数据分级（§14）/ 界面形态（§15）/ 模型选型 / 工时熔断（§12.0）
- `rw.v1` 三 service proto 契约 + 两侧桩代码生成
- 控制面骨架：gateway + JWT 签发校验、authz 中间件（REST 面仅 admin）、
  scheduler（Redis Stream 投递/消费/ACK/重试）
- mcp_client：stdio 子进程生命周期管理
- **F1 文献检索端到端管道**（#14）：arXiv 检索 → 下载 → 解析入库
- 竞品精读：learn-claude-code / interrupt26 workshop / arxiv-mcp / zotero-mcp /
  Docling / MinerU 实测，注册表四集成转 enabled
- ADR-004（后端强化包 W6 条件触发）、ADR-005（F10 记忆治理取代 F7 槽位）

### Fixed

- CI 双失败：control-plane 补 main 包占位、agent 构建延迟化、pytest 配置与 arXiv 解析单测

[v1.0.0]: https://github.com/stack-echo/scholardesk/compare/v0.2.0...v1.0.0
[v0.2.0]: https://github.com/stack-echo/scholardesk/compare/v0.1.0...v0.2.0
[v0.1.0]: https://github.com/stack-echo/scholardesk/releases/tag/v0.1.0
