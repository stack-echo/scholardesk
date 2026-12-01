# 02 MCP 与工具生态

## MCP 协议本身

- 官方站：modelcontextprotocol.io（规范 + 教程）
- 一句话：Agent ↔ 工具/数据源之间的开放协议（"AI 应用的 USB-C"）。三个原语：**Tools**（可调函数）、**Resources**（可读数据）、**Prompts**（模板）。
- 必懂概念：server/client 架构、stdio 与 HTTP 两种传输、工具 schema 声明（JSON Schema）、会话生命周期。
- 最小上手：用 Python SDK 写一个"返回当前时间"的 toy server（15 分钟），再用 Claude Code / Deep Agents 客户端连上它。

## Python 侧：modelcontextprotocol/python-sdk

- 仓库：`modelcontextprotocol/python-sdk`（25K star，MIT）
- 用 FastMCP 高层 API：装饰器声明工具，几行一个 server。
- 本项目角色：科研工具（arXiv 检索、引用核验等）若用 Python 实现，以 MCP server 形式挂进 Deep Agents。

## Go 侧：mark3labs/mcp-go

- 仓库：`mark3labs/mcp-go`（9.3K star，MIT，活跃）
- 本项目角色（关键）：**控制面治理工具的 MCP 化用 Go 写**——权限门、审计查询、成本统计本身也暴露为 MCP 工具；"用 Go 写 MCP server"是差异化弹药（社区 MCP server 绝大多数是 Python/TS）。
- 顺带：`mcp-go` 也可用于实现"MCP 代理网关"（v1.4 的可选锐化方向）：转发 + 拦截 + 记录。

## 现成科研 MCP（直接集成，见 05 文件）

- `blazickjp/arxiv-mcp-server`（3.3K，Apache-2.0）
- `54yyyu/zotero-mcp`（6.1K，MIT）

## 面试考点

1. MCP 和 Function Calling 的关系：Function Calling 是模型能力（输出结构化调用意图），MCP 是工具供给协议（标准化工具的发现、描述、调用）——一个在模型侧，一个在供给侧；
2. 为什么 MCP 比"每家自定义插件格式"好：写一次 server，所有兼容客户端可用（我们自己的 Deep Agents、Claude Code、DSH 都能接）——可移植性本身就是叙事；
3. MCP 的安全风险：工具描述投毒、权限过宽——正好引出我们的权限门设计。

## 坑

- stdio 传输下 server 崩溃会拖死客户端会话——生产用 HTTP 传输 + 超时与重试；
- 工具描述（description）是提示词的一部分，写得差模型就用不好——描述即提示工程。
