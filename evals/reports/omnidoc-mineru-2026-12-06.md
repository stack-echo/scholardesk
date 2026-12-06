# OmniDocBench 50 页子集 × MinerU 4.3.0（2026-12-06，issue #44）

- 抽样：seed=42，50/981 页；评分器：evalscope End2EndEvaluator（quick_match）
- 解析成功率：50/50

| 指标 | 值 |
|---|---|
| display_formula_CDM_CH | nan |
| display_formula_CDM_EN | nan |
| display_formula_Edit_dist_CH | 0.3556 |
| display_formula_Edit_dist_EN | nan |
| overall_CH | 0.7983 |
| overall_EN | 0.8942 |
| reading_order_Edit_dist_CH | 0.1156 |
| reading_order_Edit_dist_EN | 0.0000 |
| table_Edit_dist_CH | 0.3792 |
| table_Edit_dist_EN | 0.2200 |
| table_TEDS_CH | 0.9444 |
| table_TEDS_EN | 0.9163 |
| text_block_Edit_dist_CH | 0.2801 |
| text_block_Edit_dist_EN | 0.2335 |

对照口径：官方榜单是 981 页全量+特定版本；本表是 50 页随机子集+本机 4.3.0，
只作量级对照，不做精确排名声明。

## 官方参照（量级对照用，口径不同勿精确比较）

| 参照 | 口径 | 数值 |
|---|---|---|
| OmniDocBench 原论文（MinerU，981 页全量，edit-dist 口径 overall ↓） | arXiv:2412.07626 表 4.1 | 0.206 |
| 官方 GitHub 榜单（MinerU-2.5，v1.5 复合分 ↑） | ((1−TextEdit)×100+TEDS+CDM)/3 | 93.04 |
| 官方 GitHub 榜单（MinerU2.5-Pro，v1.6 复合分 ↑） | 同上 | 95.75 |

本次 50 页子集（legacy TSV，quick_match）：overall_CH 0.798 / overall_EN 0.894（0-1 归一分），
text Edit 0.28/0.23，table TEDS 0.94/0.92——与"MinerU 属第一梯队"的官方结论量级一致，
管线与评分器判定为通畅。CDM 指标因本机无 CDM 环境为 NaN（已知缺项）。
