# 试用笔记 · zotero-mcp（W1 #7）

> 2026-12-01｜状态建议：trial → **enabled**（F1 文献库联动）｜协议：MIT（待核实）｜data_level_max: L1（本地库）

**试用方式**：同 arxiv-mcp 的 stdio 接法。前提条件：Zotero 桌面端必须运行（本地 API 在 127.0.0.1:23119）。

**结果**：连通并真实读到我的本地库（检索 "agent" 返回 OneKE 等条目，含 key、citation key、作者、来源）。工具三个：`zotero_search_items`（前缀匹配，多词取交集）、`zotero_item_metadata`、`zotero_item_fulltext`——没有 list_collections，先搜后取的交互模式。

**坑（两个，都是集成治理的活案例）**：① 不显式设 `ZOTERO_LOCAL=true` 时默认走 Web API，无 key 直接报 `Error executing tool`——**错误消息不含原因**，调试靠猜；② 工具集与网上文档描述不一致（无 list 工具），list_tools 结果才是事实源。两条都验证了 §10.2 纪律的正确性：命令/环境变量必须写进注册表，不许靠默认。

**结论**：本地模式零配置直连可用；`zotero_item_fulltext` 若能取回附件全文，可为 F3 提供文献库直通管道（待 W2 验证）。
