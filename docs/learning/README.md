# 学习资料 · 总索引

> 与《技术栈》清单一一对应的教学资源集。原则：**官方文档优先，中文教程辅助，动手仓库收尾**。
> 整理日期：2026-11-30。链接均经检索确认存在；教程类内容时效性强，读时以官方文档为准。

## 使用顺序（对齐 W1-W8）

| 阶段 | 读什么 | 目标 |
|---|---|---|
| W1 | 01（Deep Agents 快速上手 + workshop 仓库）、06 精读指引 | 跑通第一个 deep agent |
| W1-W2 | 02（MCP） | 能写自己的 MCP server |
| W2-W3 | 04（Go 控制面） | gRPC 契约 + 骨架 |
| W3-W4 | 03（评测与观测） | evalscope 基线 + trace 穿通 |
| W4 起 | 05（科研工具） | 按需接入，用前翻一次 |

## 文件

- `01-智能体底座.md` — Deep Agents / LangGraph
- `02-MCP.md` — MCP 协议与 server 开发
- `03-评测与观测.md` — evalscope / DeepEval / Langfuse / OTel
- `04-Go控制面.md` — gRPC / Gin / Redis / OTel-Go / fsnotify
- `05-科研工具.md` — MinerU / Docling / PaperBanana / 文献 MCP
- `06-学习路线参考.md` — 2026 AI 应用工程师路线图 + 自检清单

## 三条纪律

1. **官方 quickstart 跑通 > 看十篇教程**。每个技术只允许"跑通官方示例 → 读一篇中文综述 → 用到项目里"三步。
2. 教程里的模型名、价格、免费额度经常过时，以官方文档/控制台为准。
3. 遇到教程与官方文档冲突，信官方文档。
