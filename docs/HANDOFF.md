# HANDOFF —— 会话/账号交接单

> 新会话第一件事：**读这一个文件**，按"接续口令"执行即可接管。
> 本文件每次收工前更新"当前状态"一节（其余是稳定的）。最后更新：2026-12-11（W8 全清 + v1.1.0 + F6b 扩库 + F6 增量核验 + E2E 重录）

## 当前状态（2026-12-09）

- **进度**：W1 ✅ W2 ✅（v0.1.0）｜W3 ✅｜W4 ✅（v0.2.0）｜补债包全清（#43 #44 #45）｜W5 ✅｜W6 对账 ✅（四判据全过）｜W7 ✅ 全清（#37 #42 #38 #34 #36 #39 + #33 修复包达标）｜**W8 ✅ 全清：#40 v1.0.0｜#33/#35｜#32 F6（ADR-007）｜#46 护栏（ADR-008）｜#41 口径表｜v1.1.0 已发布｜F6b 扩库（cite/expand）✅｜压测 ✅（ADR-004 无条件保留项已履行，evals/reports/load-test-2026-12-11.md）**
- **下一个任务**：无阻塞项。停车场：F8 语料卫生闸（非论文类解析产物勿进 QA 语料，12-11 压测发现，处置记录见当日 devlog）
- **⚠️ QA 语料纪律**：workspace/papers/ 只放论文 md；图/表等非论文解析产物会被 F8 自动解析进来污染 BM25——发现 qa 全量拒答先查语料（12-11 实案：13 个图注 md 霸榜 top-24）
- **F6 增量核验 ✅（2026-12-11）**：watchdog 对 .tex/.bib 变更自动 cite/verify（_cite_verify_core 共用核；exts 已补 .tex/.bib）；冒烟 3/2/1 全中
- **重启注意**：机器重启后 redis 需重起、/tmp/deskcp 会被系统清理需 `cd control-plane && go build -o /tmp/deskcp ./cmd/control-plane` 重建，然后才是 worker
- **F6b 扩库战果**：64 条 bib → 39 篇入库（61%）；跳过 25 条全部"正确地抓不到"（19 闭源无 arXiv 源 / 5 相似度不达标与 F6a 判定咬合 / 1 OpenAlex 429）。复测 cite/match：未核验 48→24，在库覆盖 3→27/51；**抓出真实"相反"引用 1 条**（line 145 把 MolScribe 归入"自回归文本解码"，其摘要明写 image-to-graph——judge 判相反经人工核实正确）
- **cite/expand 场景**：`args.path`=.bib；幂等（md 在库即跳过）、批处理语义（单条失败记 skipped 不炸整批）、会被 timeout reaper 杀（30min）属预期——重投即断点续跑
- **⚠️ 口径已更新**：置信分层渲染后，demo 报告口径为"可溯源（高置信）12 ｜ 存疑 136（含警示件 112）｜ 无法溯源 52"——旧的 133/23/44 不可再引用；README 判据③仍只引用冻结 bench 成绩（core 7/7 + judge 3/3）+ 抽检 ≥95%（剔除噪声）
- **E2E 演示**：`scripts/e2e_demo.py`（`DESK_TOKEN=$(...) python3 scripts/e2e_demo.py`，`--no-watchdog` 跳过 live 解析）；**#47 已根修**（0005 迁移唯一索引 + INSERT OR IGNORE），重复跑演示不再需要手动清索引——同 run_id 重复扫描自动幂等跳过
- **trace query CLI**：`scripts/trace_query.py <value> [--tol 1e-3]`（DESK_TOKEN admin）；百分数直接输原值，多批次重复条目显示层已去重
- **面板**：`http://127.0.0.1:8080/panel/`（静态壳公开，数据 API admin token 走 localStorage 注入）；新发现三个 bug 已修（cost_ledger 缺迁移 0004 / 定价表 1000 倍单位错 / token_usage 用集成名非 model id）
- **判据③ 已达标**：trace-bench core 7/7 + judge 3/3（evals/criteria/trace_bench.py，10 题全来自 KGC-CLIP 真实事故；ADR-006 已修订：派生匹配只留乘积族，勿改回和/差）
- **F5 PaperBanana**：generate 路线 enabled（VLM=qwen3-vl-plus、图像=qwen-image-3.0-pro，经千问 MaaS）；plot 路线禁用（试用笔记有失败记录）；⚠️ provider 补丁在 uv tool 环境内，**`uv tool` 重装/升级 paperbanana 后必须重新打 URL 回退补丁**（site-packages/openai_imagen.py，补丁内容见试用笔记）
- **judge 状态**：✅ qwen-max 就位——端点是千问 MaaS（`https://maas.qianwenaiapi.com/compatible-mode/v1`，可用 QWEN_BASE_URL 覆盖），不是 dashscope 直连；LitQA2 重判 6/7 与顶班裁判逐题一致
- **判据脚本纪律**：evals/criteria/ 已冻结（2026-12-06），结果不好看也不许改脚本，要改开 ADR；W6 对账（#30）直接复用
- **evals 环境**：`evals/.venv`（evalscope + datasets），OmniDocBench 跑法见 evals/run_omnidoc_bench.py 头注释
- **worker 启动方式**（冒烟用）：`cd agent-plane && PYTHONPATH=gen:. uv run python worker.py`，且要先 `export PATH="$HOME/.local/bin:$PATH"`（mineru/docling 在那）；mineru 需 `mineru server start` 且引擎就绪（假死清 ~/.mineru/models/.locks/*.lock 重启）

## 接续口令（直接贴给新会话）

```
继续 ScholarDesk 项目。读 docs/HANDOFF.md 接管，然后按排期开 W4。
```

## 新会话必须知道的纪律（不可违反）

1. **数据分级（设计文档 §14）**：L0 公开可过 API；L1（在审论文）只走本地工具；L2 永不进任何工具。未定级默认 L1。
2. **conventional commits**，commit 后必 push；关 issue 用 commit message 里 `close #N`。
3. **改代码后本地预跑 CI 同款再 push**：Go = `gofmt -l . && go vet ./... && go test ./...`；Py = `uv run ruff check . && uv run pytest -q`（都在各自目录）。
4. **冒烟必清场**：`pkill -f worker.py`（kill pidfile 会留孤儿）、`pkill -f arxiv-mcp-server`、kill 控制面、`redis-cli shutdown nosave`、rm /tmp 临时文件。
5. **不动冻结层**（proto 字段/Stream 键名/端口分配，见技术设计 §6）；要动先开 ADR。
6. 冒烟脚本里**每次 Bash 调用都是新 shell**：`set -a && source .env && set +a` 必须在同一个命令里。

## 环境要点（本机实测踩过的坑）

- **mineru**：`~/.local/bin/mineru`（4.3.0，uv tool 装的，**~/.local/bin 不在默认 PATH**——起 worker 跑 parse 前必须 `export PATH="$HOME/.local/bin:$PATH"`）。先 `mineru server start`（自动 spawn 解析引擎 :16580，VLM 加载 1-2 分钟）。**引擎假死就删 `~/.mineru/models/.locks/*.lock` 再 restart**。2GB 模型已在 `~/.mineru/models`，别重下。
- **mineru 的 `-o` 是文件路径不是目录**；docling 的 `--output` 是目录——worker 已兼容两种。
- **Go OTel 全家桶钉 v1.34.0**（+ otel/log v0.10.0、auto/sdk v1.1.0、x/sys v0.29.0）；新版要 go≥1.25，本机 go1.24.5 + GOTOOLCHAIN=local。go.mod 的 `go 1.24.5` 行被 tidy 改掉要 sed 改回。
- **arXiv 出口 IP 偶尔被限流 403**：与 UA 无关，等几小时自愈，别当 bug 调。
- pre-commit 的 ruff-format 可能与 CI 的 ruff check 打架：提交失败若只是格式化改动，`git add -A` 后重提即可。
- gitleaks 拦高熵字符串：测试密钥用 `strings.Repeat("s",32)` 这类构造，别写真随机串。

## 事实层地图（单一事实源纪律）

| 问题 | 去哪看 |
|---|---|
| 项目为什么这样设计 | `docs/方案与策略`（方案 v1.8）+ `docs/design/科研工作台设计文档.md`（v1.3，§14 数据分级/§15 界面形态） |
| 已定案不许重开的决策 | `docs/adr/`（ADR-001~008） |
| 每天干了什么/坑 | `docs/devlog/YYYY-MM-DD.md` |
| 评测怎么算过 | `docs/evals/评测设计.md`（v1.4：判据拆实验层/观测层） |
| 接下来做什么 | `gh issue list`（W3 剩 #21；W4 起看排期表） |
| 集成清单与状态 | `integrations.yaml`（声明源，注册表纪律见文件头注释） |

## W3-21 开工提示（F3 文献 QA）

- 前置都就绪：统一接入层（LLM 调用也走 invoke，成本事件免费得）、F2 产物（`workspace/papers/*.md`，mineru 产物带 `<!-- page N -->` locator——出处命中就用它）
- 模型纪律：被测 deepseek-chat 级；judge 异家强模型（qwen-max 或 deepseek-reasoner），judge 只在 L2/L3 触发且结果缓存
- 评测设计 v1.4 §6：判据拆实验层（主，可重复自动化）+ 观测层（辅）
- 自建 bench 出题用**已发表**论文，别用在审稿件（否则测试管线自己被 §14 卡住）
- 红线：周投入 ≤16h；连续两周低于假设立即砍 scope（首选砍 F7）

## 交接方案本身的说明

- 本文件 + devlog + ADR + issues = 完整上下文，不依赖任何会话记录
- 每次收工：更新"当前状态"一节 → commit → push。这三步就是交接动作的全部

## 对外口径纪律（2026-12-07 起）

仓库所有提交文件**不得出现求职导向表述**（已由用户明确要求并全仓清洗过一次）。
统一口径：演示/展示/对外材料/外部反馈/对外定稿。新增文档、devlog、ADR、报告、
issue 标题与正文、commit message 全部遵守；"任务投递"等技术语义不受此限。
