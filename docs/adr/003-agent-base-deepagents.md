# ADR-003: 智能体底座选 Deep Agents

状态: 已接受 | 日期: 2026-12-01（回填，决策实作于 2026-11-30 立项讨论）

## 背景

智能体面需要一个 harness。候选：自研编排（Chimera 1.0 已徒手写过多智能体编排）、LangGraph 直写、Deep Agents（官方三层定位：LangGraph = 运行时，LangChain = 框架，Deep Agents = harness）。

## 决策

智能体面基于 Deep Agents；需要自定义控制流的地方（如确定性评审流水线）直接落 LangGraph 图。版本锁死在 uv.lock，升级单独走 commit 并跑 evals 回归。

## 理由

- 与项目主题同构——我们造的就是 harness，用官方 harness 当底座可以讲"站在官方抽象上加治理层"；
- 内置能力全中需求：write_todos 规划、虚拟文件系统（md 记忆契合）、子智能体（上下文隔离）、Skills、HITL 审批（对接权限门）、MCP 适配器、RubricMiddleware；
- MIT 协议、模型无关（可用 DeepSeek/Qwen 控制成本）；
- 不自研编排：熟练度优先，精力放在治理层——徒手写过编排恰好是"知道它在解决什么问题"的证据。

## 后果

- deepagents 仍是 0.x，无稳定性承诺：锁版本、读 changelog；
- harness 有 token 开销（有实测显示同任务 token 消耗可达轻量方案 4 倍）——这恰好喂给成本治理功能做案例（判据④）。
