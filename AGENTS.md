# AGENTS.md

## 项目概述

StaffOS — 实例可视化管理平台，通过 Web 界面管理 K8s 集群上的 StaffOS 实例，支持一键部署、实时日志、集群健康巡检、飞书 SSO 登录。

## 项目结构

```
StaffOS/
├── services/
│   ├── backend/                  # 后端 API 服务（Python 3.12 + FastAPI）
│   ├── workbench/                 # 工作台前端（React + Tailwind CSS）
│   └── llm-proxy/                # LLM Proxy 服务（Python + FastAPI）
├── plugins/
│   ├── channel-staffos/      # StaffOS channel plugin
│   ├── channel-dingtalk/        # DingTalk channel plugin (Stream protocol)
│   ├── channel-learning/        # Learning channel plugin
│   ├── channel-wecom-official/  # WeCom official plugin wrapper
│   └── security-layer/         # Security layer plugin
├── bridges/
│   ├── dataagent/                # DataAgent 桥接服务
│   ├── hermes/                   # Hermes 桥接服务
│   └── qwenpaw/                  # QwenPaw 桥接服务
├── artifacts/                    # 镜像构建 & 部署制品
├── deploy/                       # 部署脚本
├── docs/                         # 项目文档
└── scripts/                      # 工具脚本
```

## 规则文件的就近原则

本文件是所有代码代理的统一入口。工具未自动加载时，开始工作前主动打开本文件。修改某个目录下的文件时，离它最近的 `AGENTS.md` 同时适用，冲突时以更近的为准。

- 改后端前阅读[后端规则](services/backend/AGENTS.md)，改工作台前阅读[工作台规则](services/workbench/AGENTS.md)。改 LLM Proxy、bridge、插件前分别阅读 [llm-proxy 规则](services/llm-proxy/AGENTS.md)、[bridge 规则](bridges/AGENTS.md)、[插件规则](plugins/AGENTS.md)，其中写有与 CI 一致的本地检查命令。写或审查全栈 E2E 用例前阅读 [E2E 规则](e2e/AGENTS.md)，并按 [E2E 技能](.agents/skills/e2e-playwright/SKILL.md)的流程执行。
- 规划功能、写设计文档或排查问题时，阅读[开发流程](docs/engineering/development-workflow.md)。使用 Figma 时，按该文档的调用间隔执行。
- 创建分支、提交或处理社区 PR 前，阅读 [Git 与社区贡献规范](docs/engineering/git-conventions.md)。代码审查使用[审查标准](.github/instructions/code-review.instructions.md)，用户要求审查代码时按[代码审查技能](.agents/skills/code-review/SKILL.md)的流程执行，验证范围参照[测试策略](docs/测试策略.md)。
- 排查运行环境或改动实例基础设施前，阅读[运行与部署规范](docs/engineering/operations.md)。发版、部署、转生产或初始化时，阅读[发版与部署技能](.agents/skills/release-deploy/SKILL.md)。

## i18n 国际化

- 覆盖范围：`services/workbench`、`services/backend`
- 前端错误展示：优先使用后端 `message_key` 本地翻译，词条缺失时回退 `message`
- 后端失败响应：`code` + `error_code` + `message_key` + `message` + `data`

## 代码架构

- **前端**：`services/workbench`（工作台）为主要前端（React + Tailwind CSS），图标使用 `lucide-react`
- **后端**：FastAPI + SQLAlchemy + asyncpg，采用 Service Layer 模式
- **运行环境（默认）**：系统默认通过 **docker compose** 运行，排查运行时问题优先用 `docker compose ps` / `docker compose logs <service>` / `docker compose exec <service> ...`，而非 kubectl。仅当明确部署在 K8s 集群时才用 kubectl
- **K8s**：通过 kubectl 与 K8s 集群交互，目标节点架构 `linux/amd64`
- **引擎源码**：判断引擎行为时读源码，不要拿 bridge 侧的透传代码反推能力（三个 bridge 都不碰消息文本）
  - QwenPaw：使用自行取得的上游源码，不假定本机检出位置
  - DataAgent：使用自行取得的上游源码，不假定本机检出位置
  - openclaw / hermes：**暂无本地副本**（`openclaw/src/` 这个路径在仓库里并不存在）

## 关键规则

### 必须遵守

- **禁止使用 emoji**，图标统一使用 `lucide-react`
- **Docker 操作必须指定 `--platform linux/amd64`**（开发机 Apple Silicon arm64，目标集群 amd64）
- **排查运行时问题默认走 docker compose**（`docker compose logs/ps/exec`）；仅在确认目标是 K8s 部署时才用 kubectl 查看集群状态
- **所有数据删除必须软删除**（设置 `deleted_at`），唯一约束使用 Partial Unique Index
- **新增/修改 Model 必须同步生成 Alembic 迁移**（`uv run alembic revision --autogenerate -m "<english_summary>"`），禁止手写 revision ID；`-m` 用英文，否则会生成中文文件名
- **JSONC 配置文件解析前必须剥离行注释**
- **NFS 路径需正确转换**（容器路径 ↔ 本地挂载路径）
- **修改代码后必须搜索同源逻辑副本并同步修改**
- **镜像构建推送、发版与集群部署由用户手动执行**，包括 `deploy/cli.sh`、`deploy/release.sh`、`deploy/deploy.sh`、`deploy/init.sh`
- **变更涉及 ≥3 个独立功能点时必须提示用户先规划**，工具有 Plan 模式时提示使用该模式。用户选择继续时，仍需写出并自审可验证的计划
- **功能实现前先更新设计文档，经用户确认后再实现**，同一次改动同步受影响的文档
- **K8s 操作必须指定 `--context <name>`**，禁止依赖 current-context 默认值
- **破坏性操作（删除 namespace/资源、数据库 DELETE、git force push）必须逐项确认**
- **引擎行为判断必须有源码依据**，读上面「引擎源码」里的本地副本；没有副本的引擎（openclaw / hermes）
  不要凭猜测下结论，讲清楚是未知
- **自动提交**：每完成一个单元性改动后必须主动提交 commit，不等用户提醒，也不允许攒多个独立改动最后一次性提交
- **禁止在代码中出现真人个人信息**，邮箱等占位统一使用 `@example.com`
- **除了文档外，所有的代码相关文件禁止使用中文文件名**

### 问题排查原则

- **先查再答**：不确定的事情先查证，不凭记忆或猜测下结论
- **先读代码再写代码**：涉及第三方项目行为必须先读源码确认
- **端到端验证**：修完后必须验证问题是否真的消失
- **分层排查**：从最终现象反向逐层验证，每层都要有实际证据
- **搜索使用实际符号或词条**：无结果时扩大模式和范围，报告结论时附搜索依据

### 敏感信息隔离

- 公开仓库不得包含可识别内部组织或来源任务的信息。检查范围包括源码、注释、路径、文档、配置、图片和构建产物，以及所有拟发布分支和标签包含的 Git 历史。
- 发布前同时检查提交说明、作者（author）和提交者（committer）的姓名与邮箱。内部提交使用经批准的公开身份；社区贡献保留原作者归属，身份信息与发布要求冲突时先协调再发布。

- 规则文件、工具入口及技能说明只写通用约定。内部 IP、域名、集群与命名空间名称、连接串、Token、密钥和个人信息放在有访问控制的配置或资料中。公开示例使用占位符
- 代码中发现真人信息必须立即替换并提交

### Git 规范

- **分支命名**：`<type>/<kebab-case-description>`（如 `feat/operation-audit`、`fix/deploy-env-serialize`），禁止无意义名称和纯日期名称
- **PR 标题**：与 commit message 格式一致 `<type>(<scope>): <中文描述>`，概括整个 PR 的变更目标

```
<type>(<scope>): <subject>
```

- type: feat / fix / docs / style / refactor / perf / test / chore / revert / build
- subject 必须使用中文
- 禁止在 commit message 中出现 `Co-authored-by` 标签
- **社区 PR 必须保留原作者归属**：cherry-pick 保留 author，修复作为独立 commit 叠加，禁止 `--no-commit` 后重新提交

### 规则与检查对照

能由机器判定的规则都有 CI 兜底；「仅审查」的规则没有自动检查，由代码审查把关。增量检查只拦新增，存量见各自的基线文件。执行 `sh scripts/setup-dev-hooks.sh` 后，其中的秒级检查会在 `git commit` 时自动对暂存文件运行（`.githooks/`），CI 仍是最终权威。

| 规则 | 兜底检查 |
|------|----------|
| 禁止 emoji，图标用 `lucide-react` | 工作台：ESLint `staffos/no-emoji` + `scripts/check_repo_rules.py`；其他位置仅审查 |
| 所有数据删除必须软删除 | `scripts/guards/python_guard.py`（`no-new-physical-delete`，增量） |
| Model 变更必须同步生成迁移 | `services/backend/alembic/check_drift.py`（基线 `drift_baseline.txt`） |
| Service Layer：路由层不写 SQL | `python_guard.py`（`no-new-api-sql`，增量）+ `lint-imports` 分层契约 |
| 禁止真人个人信息，占位用 `@example.com` | `check_repo_rules.py`（邮箱）；姓名、手机号仅审查 |
| 除文档外禁止中文文件名 | `check_repo_rules.py` |
| 公开仓库不得包含密钥与内部信息 | gitleaks（新增提交）；内部组织信息仅审查 |
| 提交信息与 PR 标题格式、禁止 `Co-authored-by` | `scripts/check_pr_metadata.py`：PR 检查标题和全部提交，push `main` 检查推送区间；本地 `commit-msg` 钩子复用同一规则 |
| 规则文档引用的路径必须存在 | `scripts/check_docs_consistency.py` |
| llm-proxy、hermes、qwenpaw 的 Python 风格 | 各自目录的 Ruff 配置（规则与后端一致） |
| 插件改源码必须重新构建 `dist` | 质量门禁 `plugins` job 重新构建后比对 |
| Shell 脚本、Dockerfile、workflow 不新增 lint 问题 | `scripts/guards/lint_ratchet.py`（shellcheck、hadolint、actionlint，增量） |
| K8s 清单、`docker-compose.yml` 可解析 | kubeconform、`docker compose config` |
| 镜像能构建，引擎镜像组件齐全 | 质量门禁 `images` job（`scripts/ci_image_check.sh`，PR 只构建改到的镜像） |
| 豁免与基线只减不增 | `scripts/report_baselines.py`：PR 上任一基线增加即失败，确需增加时加 `baseline-increase` 标签并在 PR 中说明 |
| E2E 用例清单非空、`@quarantine` 有负责人和到期日 | `e2e/scripts/check-list.mjs`（E2E workflow 静态校验）；其余 E2E 约定仅审查，见 `e2e/AGENTS.md` |
| Docker `--platform`、K8s `--context`、发版脚本手动执行、破坏性操作确认 | 仅审查（操作规范，不在代码中体现） |
| 修改代码后同步同源逻辑副本、引擎行为需源码依据 | 仅审查（审查规范 D3.4、D5.3） |
| JSONC 剥离注释、NFS 路径转换 | 仅审查 |
| 分支命名、自动提交、涉及 ≥3 个功能点时先规划 | 仅审查 |

## 通用编码准则

降低常见 LLM 编码错误的行为准则。这些准则偏向谨慎而非速度，琐碎任务可自行斟酌。

### 1. 先思考再编码

不要假设，不要隐藏困惑，主动暴露权衡。实现前：

- 明确陈述假设，不确定就提问
- 存在多种理解时全部列出，不要默默选一种
- 有更简单方案就说出来，必要时反驳
- 有不清楚的地方就停下，指出困惑点并提问

### 2. 简单优先

用解决问题的最少代码，不写任何投机性内容。

- 不实现超出需求的功能
- 不为一次性代码做抽象
- 不加未被要求的"灵活性""可配置性"
- 不为不可能发生的场景写错误处理
- 写了 200 行但能压到 50 行，就重写

自问："资深工程师会觉得这过度复杂吗？"是则简化。

### 3. 外科手术式修改

只动必须动的地方，只清理自己制造的混乱。修改既有代码时：

- 不"顺手改进"相邻代码、注释或格式
- 不重构没坏的东西
- 沿用既有风格，即使自己会用别的写法
- 发现无关死代码只提及，不删除

修改产生孤儿代码时：移除因本次修改而失效的 import/变量/函数；未经要求不删除既有死代码。检验标准：每一行改动都能直接追溯到用户的需求。

### 4. 目标驱动执行

定义成功标准，循环直到验证通过。把任务转化为可验证目标：

- "加校验" → "为非法输入写测试，再让它们通过"
- "修 bug" → "写一个复现该 bug 的测试，再让它通过"
- "重构 X" → "确保重构前后测试都通过"

多步任务先给出简要计划（每步附验证方式）。强成功标准让你能独立循环，弱标准（"让它能跑"）会导致反复澄清。
