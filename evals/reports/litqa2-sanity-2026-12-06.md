# LitQA2 公开全文子集 sanity check（2026-12-06，issue #44）

- 数据源：futurehouse/LAB-Bench LitQA2，opensource 子集抽样 12（seed=42）
- 全文：EuropePMC OA 全文；judge：deepseek-reasoner（异家裁判，结果缓存 judge.jsonl）
- 管线：全文入库 → 平台 qa/ask（L0）→ judge 判定
- **结果：6/7 正确（86%）**——sanity 性质，不承担达标责任；
  参考系：4 选 1 随机基线 25%，LitQA2 论文人类专家约 70%
