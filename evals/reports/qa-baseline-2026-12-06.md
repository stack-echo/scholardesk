# lit-qa-bench 基线报告

- 日期/模型：2026-12-06 / deepseek-chat
- 拒答正确率：100%（6 条否定型）
- 答案关键词命中率（弱代理）：21%（14 条）
- 出处命中率（自动代理）：97%（37/38）
- token 消耗：in=25807, out=2797

| id | 题型 | 正确 | 出处命中 | 拒答 |
|---|---|---|---|---|
| f01 | factual | ✅ | 1.0 | False |
| f02 | factual | ❌ | 1.0 | True |
| f03 | factual | ❌ | 1.0 | False |
| f04 | factual | ✅ | 0.5 | False |
| f05 | factual | ❌ | 1.0 | False |
| f06 | factual | ❌ | 1.0 | False |
| f07 | factual | ❌ | 1.0 | True |
| f08 | factual | ❌ | 1.0 | True |
| l01 | location | ❌ | 1.0 | True |
| l02 | location | ❌ | 1.0 | False |
| l03 | location | ❌ | 1.0 | False |
| l04 | location | ❌ | 0.0 | True |
| l05 | location | ✅ | 1.0 | False |
| l06 | location | ❌ | 1.0 | False |
| n01 | negative | ✅ | - | True |
| n02 | negative | ✅ | - | True |
| n03 | negative | ✅ | - | True |
| n04 | negative | ✅ | - | True |
| n05 | negative | ✅ | - | True |
| n06 | negative | ✅ | - | True |
