# 02 · MCP 协议与 Server 开发

## 必做

### 1. 官方文档 ⭐
- 英文：https://modelcontextprotocol.io
- 中文社区版：https://mcpcn.com/docs/ （含"搭建 MCP 服务器 / 构建客户端 / Inspector 调试 / OAuth 2.1 授权 / 上线前安全检查"完整路径）
- 学习路径：MCP 是什么 → 架构与角色（Host/Client/Server）→ 三原语（Tools/Resources/Prompts）→ 搭建第一个 server → Inspector 调试

### 2. 《MCP 编程极速入门》（中文，GitHub）⭐ 动手首选
- https://github.com/liaokongVFX/MCP-Chinese-Getting-Started-Guide
- 内容：FastMCP 写 server（`@mcp.tool()` 装饰器）→ Inspector 可视化调试（`mcp dev` 或 `npx @modelcontextprotocol/inspector`）→ 手写 MCP client 接 DeepSeek → Prompt/Resource 原语
- 照做一遍约半天，做完就会写 server + client

### 3. 官方 python-sdk 示例
- https://github.com/modelcontextprotocol/python-sdk — examples/clients/simple-chatbot 是官方多轮对话 client 样板

## 中文辅助

- 阿里云开发者《MCP 从入门到实战》：https://developer.aliyun.com/article/1738402 — Host/Server/Tool 角色与"发现→决策→执行→总结"四步讲得最清楚
- 腾讯云《如何自己开发一个 MCP Server（2026）》：https://developer.cloud.tencent.com/article/2698667 — 生产注意事项：错误处理、输入验证、最小权限
- SegmentFault《MCP 协议从入门到实战（2026）》：https://segmentfault.com/a/1190000048091574 — 附 6 周行动路线图（FastMCP→ReAct→完整 server→真实业务→鉴权监控→容器化部署）

## Go 侧（差异化弹药）

- mcp-go：https://github.com/mark3labs/mcp-go — 用 Go 写 MCP server；控制面可以把"治理事件"也暴露为 MCP 工具，面试可讲

## 面试弹药提炼

- MCP vs Function Calling：FC 是模型 API 的一次性调用约定；MCP 是带生命周期/发现机制/传输层的协议（工具描述即提示工程，写在 description 里）
- stdio vs SSE/HTTP 传输的取舍：本地零配置 vs 远程可鉴权
- 上下文保活与工具发现的工程细节是 2026 教程里公认的落地难点
