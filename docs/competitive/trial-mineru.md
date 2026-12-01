# 试用笔记 · MinerU（W1 #7）

> 2026-12-01｜协议：自定义许可（已阅，个人使用 OK）｜data_level_max: L1｜样本：main.pdf（CVPR 在审格式，带行号）

**版本冲击（最重要的发现）**：现行 PyPI `mineru` 已是 **4.2.3**，与我们调研时认知的 2.x（`magic-pdf -p ... -o ...`）完全不是一个东西——4.x 重构为"个人文档中心"：文档库 + `scan/watch/search/read` + 本地服务架构。老 CLI 已不存在（`mineru parse <path>` 取而代之）。

**§14 数据分级的直接碰撞**：4.x **默认把解析请求发往 mineru.net 云端**（`parse_server.local.mode` 默认 disabled，还有 `usage` 命令查云端配额）——对在审论文（L1）这是**默认配置即违规**。本地路径存在但要手动打通：`mineru server start` 起本地服务 → `mineru config set parse_server.local.mode managed` → 缺模型时按提示 `mineru-kit models download --tier standard` 下载本地引擎（含 MinerU2.5-Pro 1.2B GGUF + 表格 ONNX）。

**治理含义（集成治理的活教材）**：① 集成版本锁必须写死主版本（`version_locked` 字段在 §10.2 注册表示例里是对的）；② `mineru --remote` 之类的出口必须在接入层被 data_level_max 校验直接封死（invoke 前的强制校验防的就是这种"一行 flag 就把 L1 数据送出域"）；③ watch/search/read 能力与我们的 watchdog/检索功能重叠——它是"文档中心"形态，我们只需它的**解析能力**，接入时用 parse 子命令，不引入它的文档库体系（防范围蔓延）。

**解析实测**（main.pdf，7 页 CVPR 在审格式，M 系 Mac CPU，本地引擎 standard 档）：**29 秒**完成。与 Docling 同篇对照：

| 维度 | MinerU 4.2.3（本地引擎） | Docling |
|---|---|---|
| 摘要 | ✅ 完整干净 | ❌ 被误判成"行号\|文字"两列表格 |
| 章节结构/顺序 | ✅ 26 个标题、顺序正确（Abstract→Intro→…） | 30 个标题但局部乱序 |
| 公式 | ✅ LaTeX 保真（`$r_i(L)$`） | 未专项验证 |
| 表格 | ✅ 渲染为 markdown 表格，**关键数字全对**（67.876/63.114 等与正文一致）；列头有轻微错位 | 行号污染表格结构 |
| 行号 | ⚠️ 保留但**孤立成行**（546 行 `^\d{3}$`，一行正则即剥掉） | ❌ 混入正文句子内部 |
| 页码标记 | ✅ `<!-- page N of 7 -->`（F3 出处命中要用的 locator！） | 无 |

**结论**：**enabled，F2 主力**（与调研预期一致）。行号孤立成行 + 页码标记两个特性对我们极其友好——剥行号是一行正则的确定性后处理，页码标记直接可当 F3 的 locator。接入形态：只用 `mineru parse`（本地服务常驻由接入层管生命周期），不引入它的文档库体系。
