# 科研工作台 · 个人开发者流程规范（含新手详解）

> 目标读者：个人开发者（无团队评审，用自动化替代人肉自律）。
> 原则：**流程服务于产出证据**——本项目的一切流程产物（commit 历史、issue、ADR、dev log、CI 记录）同时就是 dogfooding 记录和面试素材。
> 读法：第一部分是概念扫盲（没接触过标准化流程从这里读起），第二部分是落地规范（建仓时照着做），第三部分是 W1 清单。

---

# 第一部分 · 概念扫盲

## 0. 全流程长什么样

```
规划(issue/milestone) → 分支开发 → 本地门禁(pre-commit) → 提交(规范commit)
→ 推送触发CI(lint+test) → 自评PR合并 → 打tag发版 → 写dev log → 回填规划
```

团队协作中被评审人卡住的环节（代码审查、测试、文档），个人开发用三个东西替代：
1. **pre-commit**：提交前机器检查
2. **CI**：推送后机器检查
3. **ADR + dev log**：决策留痕，未来的你审现在的你

## 1. Issue 和 Milestone —— 干活前先记账

**是什么**：GitHub 仓库自带的两个功能。Issue 是一张任务卡（"实现 JWT 权限门中间件"）；Milestone 是一组任务卡的集合，带截止日期（"W1：骨架跑通"）。

**为什么**：你可能经历过这种情况——写代码时突然想到"还可以加个 XX 功能"，顺手就写了，三天后项目乱成一团，原来的目标没完成。Issue 就是闸门：**想到什么都先记成 issue，手头这个做完再碰下一个**。它的另一个作用是留痕：三个月后面试，你打开 GitHub Projects 看板，"这个项目我拆了 60 个任务、按 8 个里程碑推进"——这比嘴上说"我很有条理"有说服力一百倍。

**怎么做**：仓库页面 → Issues → New issue，标题写动作，正文三行（做什么/怎么算做完/关联什么）。Milestones 在同一页面创建，把 issue 挂进去。

## 2. 分支（Branch）—— 给每次改动一个隔离的沙盒

**是什么**：Git 的分支可以理解为"代码的平行宇宙"。`main` 分支是正式宇宙，永远保持能跑的状态；你要加功能，就复制出一个平行宇宙（`feat/jwt-auth`），在里面随便折腾，搞砸了整个删掉也不影响 main。

**为什么**：不用分支的玩法是直接在 main 上改——改到一半发现方向错了，代码已经面目全非，回不去了。有分支就有后悔药。

**怎么做**：

```bash
git checkout -b feat/jwt-auth   # 从main切出功能分支
# ...写代码...
git checkout main
git merge feat/jwt-auth          # 完成后合回main
git branch -d feat/jwt-auth      # 删掉功能分支
```

**"trunk-based 简化版"是什么**：业界分支策略有很多种。团队大、发布慢的项目用 GitFlow（main/develop/各种支持分支，很重）；现代团队主流是 trunk-based——**只有一条 main，功能分支从它切出、尽快合回（1-2 天内）、合完即删**。分支活得越久，合并时冲突越痛苦。单人项目用简化版刚好。

## 3. Conventional Commits —— 提交信息的书写格式

**是什么**：`git commit` 时那句说明，按固定格式写：`类型(范围): 干了什么`。

**为什么**，对比两种提交历史：

```
# 乱写的                          # 规范的
update                            feat(control-plane): JWT权限门中间件
fix bug                           fix(agent-plane): MCP崩溃后自动重连
改了点东西                         docs(adr): 003-队列选型Redis Stream
```

三个月后前者就是天书，后者每一行都能看懂、能搜索、能让工具自动生成 CHANGELOG。类型就几个：feat（新功能）/fix（修bug）/docs（文档）/test（测试）/refactor（重构）/chore（杂务）/eval（评测）。

**怎么做**：commit 时按格式写消息，零成本，纯习惯。

## 4. PR（Pull Request）—— 合并前的检查点

**是什么**：你在功能分支上写完代码，不直接 merge，而是在 GitHub 上发起一个 Pull Request："我请求把 feat/jwt-auth 合并进 main"。这个页面会展示改了哪些文件、每一行改动，并自动触发 CI 检查。

**为什么**：团队里 PR 是给同事评审的；**单人项目里 PR 有另外两个作用**：① 触发自动化检查（见下）；② 强制你在合并前自己完整看一遍改动——你会发现"诶这段调试代码忘了删"。此外每个 PR 都留下"为什么改"的记录。

**怎么做**：推送分支后 GitHub 页面会跳出 "Compare & pull request" 按钮，点它，写三行描述，等 CI 绿了点 "Squash and merge"。

**Squash merge 是什么**：你在功能分支上可能提交了 8 次（"改了一点""再改一点""又改了一点"），squash 会把它们压成一条干净的 commit 进 main，历史美观。

## 5. pre-commit —— 提交前的自动门卫

**是什么**：一个叫 pre-commit 的工具，配置好之后，**每次你执行 `git commit`，它会先自动跑一批检查**（代码格式、lint、有没有把密钥写进代码），有问题的直接拦下，不让提交。

**为什么**：人靠意志力记得"提交前格式化代码"是靠不住的，机器拦截才可靠。一次配置，永久生效。

**怎么做**：`pip install pre-commit` → 仓库根目录写 `.pre-commit-config.yaml`（第二部分有配置要点）→ `pre-commit install`。搞定后每次 commit 自动执行。

**lint 是什么**：静态检查工具，不运行代码就能发现"这个变量没使用""这里可能空指针""格式不符合规范"。Go 用 golangci-lint，Python 用 ruff。

## 6. CI（持续集成）—— 推送后的云端检查

**是什么**：CI = Continuous Integration。你在仓库里放一个配置文件（`.github/workflows/ci.yml`），之后**每次推送代码，GitHub 的服务器会自动拉你的代码，执行你定义的命令**：编译、跑 lint、跑测试。全绿打勾，失败打叉。

**为什么**：pre-commit 在你本机跑，可以跳过；CI 在云端跑，跳不过。而且"在我电脑上能跑"不算数，CI 的干净环境能跑才算数。配合仓库设置（branch protection），可以做到"CI 不绿就不允许合并"——用规则管住自己。

**怎么做**：第二部分给了两条流水线的设计：PR 时跑快速检查（lint+测试+构建，几分钟），每周跑一次慢的（evals 基准）。GitHub Actions 的语法是 YAML，官方模板很多，照抄改改就能用。

## 7. 测试金字塔 —— 测试也分层次

**是什么**：一个经验模型：测试应该底部宽（大量便宜快速的单元测试）、顶部尖（少量昂贵的端到端测试）。

- **单元测试**：测一个函数。"输入预算100、已花80，请求要花50 → 应该被拒绝"。写一个函数、断言它的输出，毫秒级跑完。
- **契约测试**：proto 文件定义了接口，Go 和 Python 两侧各自生成代码——编译通过本身就证明两侧对得上。
- **端到端测试（E2E）**：模拟真实使用，把整个系统跑一遍。慢、脆，但最接近真实。一份 happy path（最顺利的主流程）就够。

**为什么分层**：全都写 E2E 的话，跑一次要半小时，出错了还定位不到是哪层的问题。单元测试多，出错精确定位到函数。

**怎么做**：Go 内置 `go test`，Python 用 pytest。从"治理逻辑"（权限判断、计费扣减）开始写——这些是确定性代码，必须可测、必须正确。

## 8. ADR —— 决策的日记本

**是什么**：Architecture Decision Record。每做一个重要技术决策，就在 `docs/adr/` 里写一小篇：背景是什么、决定了什么、为什么这么定、有什么后果。

**为什么**：两个月后你会忘记"当时为什么选 Redis Stream 而不是 Kafka"，然后怀疑自己、反复纠结。写下来，未来的你一翻就明白。面试场景更直接——"为什么不用 Kafka？"你可以答"我评估过，写了决策记录，核心判断是量级不匹配，Kafka 的运维成本对我这个规模是纯负担"。**这展示的是工程判断力，比背八股高一个档次**。

**怎么做**：照第二部分的五行模板写，10 分钟一篇。立项讨论里已经有三个现成决策（平台而非 skill、确定性下沉、选 Deep Agents），值得回填。

## 9. Devlog —— 开发日志

**是什么**：每天收工前写一个 md 文件，三句话：今天做了什么、顺不顺、明天干什么。

**为什么**：对本项目有特殊意义——W4 之后你自己就是工作台的用户，devlog 里"今天工作台帮到我/坑到我什么"就是 **dogfooding 的原始数据**，预注册判据的证据从这里来。对一般项目，它帮你每天早上快速进入状态（昨天的我想到哪了）。

## 10. 语义化版本（SemVer）—— 版本号的含义

**是什么**：版本号 `v1.2.3` = 主版本.次版本.补丁。修 bug 加第三位，加功能加第二位，破坏性改动加第一位。`v0.x.x` 表示"还在快速变化，不保证稳定"。

**怎么做**：到里程碑时 `git tag v0.1.0`，在 GitHub 上发 Release，配一段说明和截图。roadmap 里 W2/W4/W8 正好对应 v0.1.0/v0.2.0/v1.0.0，release note 攒起来就是简历素材。

## 串起来：你的一天长这样

1. 早上看 devlog 昨天写到哪，打开看板，把今天要做的 issue 拖到 doing
2. 切分支 `git checkout -b feat/xxx`
3. 写代码，中途提交几次（每次 commit 被 pre-commit 自动检查）
4. 写完推上去，开 PR，GitHub 自动跑 CI
5. CI 绿了，自己看一遍改动，squash 合并，删分支，issue 关掉
6. 遇到重要选择，花 10 分钟写一篇 ADR
7. 收工前写三句 devlog

第一周会觉得繁琐，第二周开始就是肌肉记忆。而且这些动作每一个都在为你的简历和面试生产证据——这是别人临时抱佛脚编不出来的。

---

# 第二部分 · 落地规范

## 1. 仓库初始化（W1 第一天，一次到位）

### 1.1 仓库结构

```
research-workbench/
├── README.md            # 电梯陈述 + 架构图 + 快速开始（最后写也没关系，但骨架先立）
├── LICENSE              # Apache-2.0 或 MIT（集成组件多为这两系，保持一致省事）
├── .gitignore           # Go + Python + IDE 模板合并
├── control-plane/       # Go 控制面（go.mod）
├── agent-plane/         # Python 智能体面（pyproject.toml）
├── proto/               # gRPC 契约（两面的唯一接口定义处）
├── scene-packs/         # 场景包
├── evals/               # 评测脚本与基准数据
├── docs/
│   ├── adr/             # 架构决策记录
│   ├── competitive/     # 竞品精读笔记
│   └── devlog/          # 开发日志
└── .github/workflows/   # CI
```

要点：
- **两个语言面在一个仓（monorepo）**：proto 契约改动必须和两侧实现同 commit，分仓只会制造版本漂移
- proto/ 独立目录：它就是"契约边界"的实体化，面试可以指着它讲

### 1.2 依赖管理

| 面 | 工具 | 纪律 |
|---|---|---|
| Go | go.mod | 标准做法；`go mod tidy` 进 pre-commit |
| Python | **uv**（pyproject.toml + uv.lock） | 锁文件必须提交；Deep Agents 是 0.x，**锁死在 uv.lock 里**，升级单独走一个 commit 并跑 evals 回归 |

### 1.3 环境

- `make dev`（或 taskfile）一条命令起本地环境：控制面 + 智能体面 + Redis
- 用 Docker Compose 编排 Redis 等基础设施；代码本体开发期直接本地跑，别过度容器化

## 2. 任务管理：GitHub Issues + Milestones

- **Milestone = W1~W8 的八周计划**，每周一个 milestone
- **Issue 粒度 = 半天到一天**：太大拆，太小合并
- Issue 模板只问三句：做什么 / 验收标准是什么 / 关联哪条预注册判据（可选）
- 看板用 GitHub Projects（todo / doing / done 三列足够）
- **纪律：写代码前先开 issue**。这是你"工程规范性"的面试证据，也是防止自己乱改范围的闸门

## 3. 分支与提交

### 3.1 分支策略：trunk-based 简化版

- `main` 永远可运行（CI 绿）
- 功能分支：`feat/xxx`、`fix/xxx`、`docs/xxx`，**寿命不超过 2 天**，合完即删
- 个人项目不用 develop 分支——那是给多人并行准备的，单人用纯属仪式负担

### 3.2 提交规范：Conventional Commits

```
feat(control-plane): 权限门 JWT 校验中间件
fix(agent-plane): stdio MCP server 崩溃后重连
docs(adr): 003-为什么用Redis Stream而非Kafka
test(evals): 溯源断言 metric 初版
```

- 格式：`类型(范围): 一句话`，类型 = feat/fix/docs/test/refactor/chore/eval
- 好处：CHANGELOG 可以机器生成；面试翻 commit 历史时每一行都言之有物

### 3.3 PR 自评

- 个人项目也走 PR（不直接推 main），原因是触发 CI + 留下"为什么这么改"的描述
- PR 描述三行：做了什么 / 怎么验证的 / 有什么已知妥协
- 合并方式：squash merge，保持 main 历史一条干净的线

## 4. 质量门禁（用工具替代评审）

### 4.1 pre-commit（提交前，秒级）

```yaml
# .pre-commit-config.yaml 要点
# Go: gofmt / goimports / go vet / golangci-lint
# Python: ruff (lint+format) / mypy 或基于 pyright 的类型检查
# proto: buf lint + buf format
# 通用: 行尾/空白、大文件检查、gitleaks(防密钥入库)
```

### 4.2 CI（推送后，GitHub Actions）

两条流水线：

1. **每次 PR**：lint + 单测 + 构建（Go build / Python import 冒烟）+ proto 编译
2. **每周/手动**：evals 回归——跑一次基准，结果作为 CI artifact 存档（这条是"evals 先行"的流程化体现，也是预注册判据的数据管道）

- CI 红了不允许合并（仓库设置 branch protection，个人项目也值得开）

### 4.3 测试金字塔（个人项目务实版）

| 层 | 写什么 | 投入 |
|---|---|---|
| 单测 | 控制面治理逻辑（权限/计费/审计）、溯源的确定性代码 | 认真写，这是"确定性下沉"的主体 |
| 契约测试 | proto 生成的接口两侧对得上 | CI 里编译即验证 |
| LLM 评测 | evalscope 基线 + DeepEval 断言 | 以周为单位跑，不追求每次绿（有噪声），追趋势 |
| E2E | 一个 happy path 脚本（提交论文包→溯源报告） | 一份就够，面试现场演示用 |

## 5. 决策留痕：ADR（架构决策记录）

每个重要决定一篇 `docs/adr/NNN-标题.md`，模板五行：

```
# ADR-003: 队列用 Redis Stream 而非 Kafka
状态: 已接受 | 日期: 2026-12-XX
背景: 需要任务队列……
决策: Redis Stream
理由: 量级不匹配 Kafka 的运维成本；已有 Redis 运维经验
后果: 消费者组语义够用；若日任务量超 X 再评估
```

何时写：换底座、选依赖、砍功能、改架构——**本项目此前的立项讨论（平台vs skill、确定性下沉、证伪判据）就值得回填成 ADR-001~003**。
价值：面试被问"为什么这么设计"时，你不是临场编，是翻出当时的记录。

## 6. 开发日志：dogfooding 的载体

`docs/devlog/YYYY-MM-DD.md`，每天收工前 5 分钟，三句话：

1. 今天做了什么（对应 issue 号）
2. 工作台帮到我 / 坑到我的地方（**这就是用户零号的使用记录**）
3. 明天第一件事

纪律：W4 dogfooding 启动后，devlog 里"工作台的表现"那栏就是预注册判据①②③的原始数据来源。

## 7. 版本与发布

- 语义化版本：v0.1.0（W2 骨架跑通）→ v0.2.0（W4 dogfooding）→ v1.0.0（W8 简历定稿时的形态）
- 打 tag 时用 `git cliff` 或手写从 Conventional Commits 生成 CHANGELOG
- 每个 minor 版本写一段 release note：截图 + 一句话价值——**简历素材就是这么攒出来的**

## 8. 安全与卫生（个人项目最容易漏）

- 密钥永不入库：`.env` 进 gitignore + gitleaks 进 pre-commit
- LICENSE 第一天就放；引用第三方代码注意协议（MinerU 自定义许可、LiteLLM/Langfuse 待核实的 NOASSERTION 要记一笔）
- README 里写清"如何本地跑起来"——这是给三个月后的你和面试官看的

---

# 第三部分 · W1 落地清单

- [ ] 建仓 + 目录骨架 + LICENSE + .gitignore
- [ ] uv 初始化 agent-plane，锁 Deep Agents 版本
- [ ] pre-commit + CI 第一条流水线（哪怕只有 lint 和 build）
- [ ] 回填 ADR-001（平台而非 skill）、ADR-002（确定性下沉）、ADR-003（底座选 Deep Agents）
- [ ] 开 W1 milestone，把 learn-claude-code 精读、Deep Agents 跑通、骨架、4 个集成试用拆成 issue
- [ ] 开始写 devlog
