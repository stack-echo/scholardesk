# 技术栈文档夹（科研工作台项目）

> 版本：v1.0｜日期：2026-11-30
> 用途：项目所需技术的集中参考。每个文件对应一层技术，内含：定位、官方资源（仓库地址与协议已经 GitHub API 核实）、核心概念、最小上手路径、集成点、面试考点、坑。
> 使用方式：按 W1—W8 的顺序阅读，不要试图一次全读完；**项目驱动，用到哪层读哪层**。

## 分层与文件索引

| 文件 | 内容 | 何时读 |
|---|---|---|
| 01-智能体底座.md | Deep Agents / LangGraph / LangChain | W1（最先读） |
| 02-MCP与工具生态.md | MCP 协议、Python SDK、mcp-go | W1—W2 |
| 03-评测与观测.md | evalscope、deepeval、RAGAS、Langfuse | W2—W4 |
| 04-Go控制面.md | Gin、gRPC、go-redis、OTel、JWT、fsnotify | W2—W3 |
| 05-科研工具集成.md | MinerU、Docling、GROBID、文献 MCP、PaperBanana、引用核验、向量库 | W3—W6 |
| 06-参考项目精读.md | learn-claude-code、Crush、new-api、paper-workbench 等 | 持续，每晚睡前读源码 |

## 学习总原则（重申）

1. 深度标准 = 能讲清"设计决策 + tradeoff + 失效条件"，不是源码级（Go 本身除外）；
2. 每学一个件，立刻装进项目用一次；
3. 官方文档 > 二手教程；二手教程只用于入门破冰（前 30 分钟）。

## 优先级速览

- **P0（不会就无法开工）**：Deep Agents、MCP 基础、Gin/gRPC 复习；
- **P1（W4 前必须会）**：evalscope、Langfuse、fsnotify（watchdog）、向量库基础；
- **P2（边做边学）**：MinerU/Docling、PaperBanana 集成、引用核验工具试用、LiteLLM；
- **P3（了解即可）**：RAGAS/deepeval 概念、GROBID、tectonic。
