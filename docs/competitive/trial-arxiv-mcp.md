# 试用笔记 · arxiv-mcp（W1 #7）

> 2026-12-01｜状态建议：trial → **enabled**（F1 主力）｜协议：MIT（待核实）｜data_level_max: L0

**试用方式**：mcp SDK 经 stdio 连接（`uv tool run arxiv-mcp-server`），list_tools + 真实调用 `search_papers("graph retrieval augmented generation survey")`。

**结果**：一次连通。工具清单含 `search_papers` / `download_paper` / `list_papers` / `read_paper`，覆盖"检索→下载→入库→精读"全链路——F1 所需的四个动作它全有。检索返回结构化 JSON（标题/作者/摘要/日期），直接可用。检索质量在线：GraphRAG 综述（2501.13958，Boci Peng 等）排在首位，与上午 quickstart 里裸调 arXiv API 的结果一致。

**坑**：无 `uvx` 二进制（Kimi 内置 uv 只有 `uv`），stdio 启动命令要写 `uv tool run`。W2 mcp-client 的命令模板照此。

**结论**：检索+下载+读取一体，免去自己拼 arXiv API；F1 直接用它，不自研。
