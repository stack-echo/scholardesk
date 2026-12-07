# PaperBanana 试用笔记（W5-#29，2026-12-07）

- 版本：llmsresearch/paperbanana 0.3.0（PyPI），**MIT 许可证**（integrations.yaml 原写 Apache-2.0，已修正——那是原论文官方仓库 dwzhu-pku 的预期，实际可用实现是这个社区版）
- 安装：`uv tool install --with openai paperbanana`（默认安装不含 openai provider 依赖，plot/generate 用 openai provider 必补）
- 论文：Zhu et al., arXiv:2601.23265（北大+Google 原版，核心代码未开源；本实现为社区复现+扩展）

## 供应商配置（本机实测）

本机无 OpenAI/Gemini key，经千问 MaaS（`https://maas.qianwenaiapi.com/compatible-mode/v1`，OpenAI 兼容）：

| 组件 | 配置 | 实测 |
|---|---|---|
| VLM（planner/critic） | `openai` provider + `qwen3-vl-plus` | ✅ 视觉问答可用（识别测试图正确）；critic 能正确识别空白画布 |
| 图像生成 | `openai_imagen` provider + `qwen-image-3.0-pro` | ✅ `/images/generations` 兼容接口实测通 |
| VLM 候选排除 | kimi-k3.1-pro（400）、glm-5.4（空响应） | ❌ MaaS 上无视觉能力 |

## plot 路线（matplotlib 代码生成）：❌ 三次运行全部失败

数据：KGC-CLIP 鲁棒性表（L0 已发表，4 方法 × 4 模糊核 R@1），三次独立运行（共 6 次代码生成）全部渲染崩溃：

1. `ax.legend(linewidth=...)` —— Legend 无此参数
2. `ax.scatter(**marker_props)` —— 线图参数误用于散点
3. `legend.legendHandles` —— matplotlib 3.10 改名 `legend_handles`

**根因**：qwen3-vl-plus 的 matplotlib 代码生成能力跟不上运行环境版本，每次重试引入新 bug。**PaperBanana 自身缺陷**：渲染崩溃静默吞掉、写入空白占位图继续跑（`Plot code execution failed, using placeholder`），critic 只能看到"空白画布"而非真实错误，修复方向被误导。

**结论**：plot 路线在 qwen3-vl-plus 下不可靠（0/3）。若要启用需：① 更强的代码模型做 planner（与 critic 分离配置，CLI 不支持）；② 或钉旧版 matplotlib。暂缓启用，记为失败案例。

## generate 路线（文生图）：✅ 可用，已启用

- **MaaS 返回格式坑**：`openai_imagen` provider 期望 OpenAI 原生 `b64_json` 返回，而 qwen-image-3.0-pro 经 MaaS 默认返回 OSS **URL**——provider 在 `b64decode(None)` 上崩溃，被 tenacity 静默重试成 13 分钟假死。已打本地补丁（site-packages/openai_imagen.py：b64 缺失时回退下载 URL）。**注意：补丁在 uv tool 环境内，升级/重装即失效，CI 无法复现——长期应提上游 PR 或 fork 锁定**
- MaaS 实测支持 `response_format: b64_json` 参数（curl 验证），但 provider 未传该参数
- **产出验证**：ScholarDesk 双平面架构图（2 轮迭代，planner 47s + stylist 51s + 2×(生图 ~70s + critic)），qwen-image-3.0-pro 出图；critic 闭环真实有效——第一轮指出 Lua 原子扣减缺少视觉标识，第二轮即补 λ badge。文字渲染基本准确（组件名、箭头标签可读），达到"可进论文/报告初稿"水准。产物：workspace/f5-trial/architecture.png
- **已知怪癖**：`--output` 参数不被尊重，产物落在 `<output 父目录>/run_*/final_output.png`（worker 场景已兼容）；retriever 无参考图集（未下载 PaperBananaBench ~254MB），0 examples 也能正常出图；定价表不认识 qwen 系模型，CLI 显示 $0 但实际有费用
- **验收结论**：generate 路线启用（integrations.yaml status: enabled）；plot 路线保持禁用，待解决代码模型可靠性
