# 跑通笔记 · langchain-samples/interrupt26-deepagents（Interrupt 2026 Workshop）

> 2026-12-01｜W1 issue #6｜仓库：https://github.com/langchain-samples/interrupt26-deepagents
> 形式：8 个 Part 的交互 notebook（`deep_agent.ipynb`）+ 可 `langgraph dev` 跑的生产形态 agent（`agent/`）
> 我们的跑法：无头执行 notebook（`jupyter nbconvert --execute`），两处适配见 §2。

---

## 1. 这个 workshop 教什么

用一个"研究 agent"把 Deep Agents 的八个核心能力逐个点亮：

| Part | 主题 | 关键 API / 机制 |
|---|---|---|
| 1 | 最小 deep agent | `create_deep_agent(model)` 零工具即带虚拟文件系统 + write_todos 规划 |
| 2 | 自定义工具 | `@tool(parse_docstring=True)`，docstring 即工具描述 |
| 3 | 四种 Backend | StateBackend（线程内）/ FilesystemBackend（真实磁盘）/ StoreBackend（跨线程）/ CompositeBackend（路由组合） |
| 4 | 研究子智能体 | `subagents=[{name, description, system_prompt, model}]`，上下文隔离；不传 tools 则继承父工具 |
| 5 | HITL 审批 | `interrupt_on={"write_file": {...}}` + `Command(resume={"decisions": [...]})` |
| 6 | 长期记忆 | CompositeBackend 把 `/memories/*` 路由到 StoreBackend，跨 thread 存活 |
| 7 | AGENTS.md + Skills | `memory=["/AGENTS.md"]` 常驻身份；`skills=["/skills/"]` 渐进披露（先列目录、用到再读 SKILL.md） |
| 8 | 收尾 | 生产形态：`agent/agent.py` + `langgraph.json` → `langgraph dev` 进 Studio |

## 2. 跑通时的两处适配（ScholarDesk 环境）

1. **模型**：workshop 默认 `openai:gpt-5.4` / `gpt-5.4-mini`；改为 `openai:deepseek-chat`（主、子智能体同款），`.env` 里 `OPENAI_BASE_URL=https://api.deepseek.com` 指向 DeepSeek 兼容端点。一行没改 notebook，只动 `utils/models.py`——**model 无关性（ADR-003 的选型理由之一）实测成立**。
2. **Tavily**：无 TAVILY_API_KEY，写了一个 20 行的 `tavily.py` shim，用 arXiv API 顶替搜索后端（接口形状一致：`search()` 返回 `{results: [{title, url, content}]}`）。notebook 零改动。**教训反向有用**：shim 能成立恰恰说明"工具是带契约的可插拔零件"——与我们统一接入层（设计文档 §10.3）同构。

## 3. 版本观察（重要）

workshop 锁定 **deepagents 0.5.3**，我们项目锁 **0.7.43**——deepagents 是 0.x，API 会漂移（ADR-003 已预警"锁版本、读 changelog"）。本次跑通以 workshop 自带的 uv.lock 为准；0.5→0.7 的差异点待 W2 用到底层能力时对照 changelog 核一遍（重点：backend API、interrupt_on、subagents 字段）。

## 4. 运行结果

无头执行 `jupyter nbconvert --execute`，全 8 个 Part 通过，关键实测记录：

| Part | 结果 | 证据 |
|---|---|---|
| 1 最小 agent | ✅ | 虚拟文件系统写入并读回 `/notes.md` |
| 2 自定义工具 | ✅ | arXiv shim 检索返回 LangChain 结果 |
| 3 Backend | ✅ | StateBackend 跨线程隔离（thread 2 看不到 thread 1 的文件）；FilesystemBackend 真实落盘（验证到磁盘文件内容） |
| 4 子智能体 | ✅ | 研究任务委派给子智能体，父循环只收综述结论 |
| 5 HITL | ✅ | `write_file` 触发中断（打印 allowed decisions：approve/edit/reject），`Command(resume=approve)` 恢复后文件写入成功 |
| 6 长期记忆 | ✅ | `/memories/findings.md` 经 StoreBackend 路由，thread 2 原样读回 |
| 7 AGENTS.md + Skills | ✅ 含一次"诚实的失败" | 见下 |

**意外收获的失效案例（evals 素材）**：Part 7 让 agent"研究 LangChain 这家公司"，arXiv shim 自然检索不到公司信息（返回的是微流体、太阳物理等不相关论文）。模型的处理堪称教科书："搜索工具持续返回不相关结果——与其继续重试或编造未经验证的说法，这里只基于公认常识写，并注明哪些无法验证。"这正是 lit-qa-bench 里"否定型/拒答题"想测的行为（评测设计 §3.1），也示范了失效分类的边界：这不是 `llm_wrong`，而是工具能力与任务不匹配——模型侧的透明声明是正确行为。**一条真实的失败分类案例，入库。**

**成本实测**：整本 notebook（约 10 次 LLM 调用，deepseek-chat 主+子智能体）跑完无感——验证了"开发全程用便宜模型"（评测设计 §4.0 机制 5）的可行性。

## 5. 对 ScholarDesk 的映射

- **Backend 四选一是我们 md 分层记忆（issue #23）的地基**：`/memories/*` → StoreBackend 跨会话，工作区文件 → FilesystemBackend 落真实磁盘（watchdog 监听的就是它）——CompositeBackend 一条路线路由全解决，W4 直接照抄这个拓扑；
- **interrupt_on 一行配置 = 权限门的底座侧接口**：我们的权限门在 Go 控制面（机制层隔离），Deep Agents 的 HITL 是智能体面的"最后一道询问"——两层不冲突：控制面管"能不能调这个集成/超没超预算"，HITL 管"这个具体动作要不要人看一眼"；
- **AGENTS.md 常驻 + Skills 渐进披露**：场景包（scene-packs/）的组织范式直接照此——AGENTS.md 写工作流纪律，SKILL.md 按需加载，符合"用到再加载，别全塞 prompt"（learn-claude-code s07 同款结论）；
- **子智能体不指定 tools 则继承父工具**：默认继承意味着权限边界要显式想——我们的 data_level_max 校验在接入层统一兜底，不依赖每个子智能体的配置自觉（确定性下沉的治理版）。

## 6. 结论

W1 issue #6 验收标准（跑通 + 笔记入库）。workshop 质量很高，是 Deep Agents 能力的"最小全集演示"；八个机制里对我们最值钱的是 §5 的四条映射。
