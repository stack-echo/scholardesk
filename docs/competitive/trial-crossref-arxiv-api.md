# 集成试用笔记：crossref / arxiv-api（F6a，2026-12-09）

> ADR-007：数据源外挂、判定自持。两个集成均为 `kind: http`（HttpIntegration，
> 只支持 GET——只读数据源收窄即安全边界），data_level_max=L0（只出域参考文献
> 元数据：标题/作者/年份，公开信息）。

## crossref（https://api.crossref.org）

- 用途：F6a 存在性核验主力。DOI 直查 `GET /works/{doi}`；书目检索
  `GET /works?query.bibliographic=<标题+首作者>&rows=5`
- 免费无密钥；礼貌池建议带 User-Agent mailto，场景内串行 + 0.3s 间隔
- **试用发现（重要）**：书目检索对名篇会返回高标题相似度的**衍生版本**
  （"Attention is all you need" top 命中是 2025 年重印版，DOI 10.65215/*，
  而非 NeurIPS 2017 原版）——纯按标题相似度选候选会把真文献误判"信息错配"。
  对策：候选排序分 = 标题相似 + 0.05×作者吻合 + 0.05×年份 ±1
  （citeverify._candidate_score，回归测试 test_candidate_score_prefers_original_over_reprint）
- 404 语义：`/works/{doi}` 查无返回 404，HttpIntegration 归一为空文本
  （查无是业务语义不是错误），核验层判 fabricated

## arxiv-api（https://export.arxiv.org）

- 用途：带 eprint/arXiv id 的条目直查 `GET /api/query?id_list=<id>`（Atom XML）
- 与 arxiv-mcp 分工：mcp 管检索/下载（F1），本集成只做 id 存在性核验（F6a）
- 返回快、无需密钥；解析见 citeverify.parse_arxiv_feed

## 结论

两者转 enabled。真实冒烟：KGC-CLIP 最终版 sn-bibliography.bib 64 条全量核验
（结果见 devlog 2026-12-09）。响应缓存在 workspace/.cite-cache/（重跑零请求）。
