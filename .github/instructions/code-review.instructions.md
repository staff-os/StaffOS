---
applyTo: "**"
---

# StaffOS 代码审查规范

适用于人工审查与 AI 审查（GitHub Copilot、Claude、Cursor 等读取本文件的工具）。目标是让不同审查者对同一个 diff 得出一致结论：先分流、再按五个维度逐条判定、最后用固定格式输出。

## 0. 先排除机器已经兜底的内容

下列问题由 CI 判定，审查时**不要重复提出**，除非检查本身被绕过（新增 `noqa` / `guard-ignore` / `eslint-disable` / `ignore_imports` 条目，或改动了检查配置）：

| 问题 | 兜底检查 |
|------|----------|
| Python 风格、未使用导入、危险调用 | `ruff check`（后端、llm-proxy、hermes 的 `pyproject.toml`，qwenpaw 的 `ruff.toml`） |
| 插件 `dist` 未随源码重新构建 | 质量门禁 `plugins` job |
| Shell、Dockerfile、workflow 新增 lint 问题；K8s 清单与 compose 无法解析 | `scripts/guards/lint_ratchet.py`、kubeconform、`docker compose config` |
| 分层与模块边界 | `lint-imports`（同上，`[tool.importlinter]`） |
| 路由层新增 SQL、测试新增 Mock、物理删除、`getattr`、`Any` | `scripts/guards/python_guard.py` |
| 模型改了没出迁移 | `alembic/check_drift.py` |
| 前端 emoji、组件直接 `fetch`、`eslint-disable` 无理由、i18n 键不一致 | `npm run lint`、`src/i18n/locales.test.ts` |
| 中文文件名、真人邮箱、密钥 | `check_repo_rules.py`、gitleaks |
| PR 标题、`Co-authored-by` | `check_pr_metadata.py` |
| 镜像构建失败、引擎镜像缺组件 | 质量门禁 `images` job |
| 基线（`noqa`、`eslint-disable`、`ignore_imports` 等）数量增加 | `scripts/report_baselines.py`；带 `baseline-increase` 标签的 PR 仍需逐条审查理由 |

**绕过检查本身就是审查重点**：每条新增的豁免都要问"理由是否成立、能否不豁免"。

## 1. 分流（Tier）

按改动触及的最高风险路径定级，决定审查深度：

| Tier | 触发条件 | 审查要求 |
|------|----------|----------|
| Tier 3 | 认证鉴权（`app/core/security.py`、`deps.py`、`api_key_auth.py`、`app/api/auth.py`）、密钥与加密（`encrypt_sensitive`、kubeconfig）、计费与用量（`llm_keys`、模型网关）、发版部署（`deploy/`） | 逐行审查；D1–D5 全部判定；必须有维护者批准 |
| Tier 2 | 数据模型与迁移（`app/models/`、`alembic/`）、对外 API（`app/api/external.py`，见 `docs/外部API设计.md`）、引擎 bridge 协议（`bridges/`、`plugins/`）、`docker-compose.yml`、`artifacts/` 镜像、K8s 资源定义 | D1–D5 全部判定 |
| Tier 1 | 一般业务逻辑（services、路由、前端页面） | 判定 D2、D3、D5；涉及权限的接口加判 D1 |
| Tier 0 | 纯文档、注释、测试数据、样式微调 | 只看正确性与 D5 |

一个 PR 跨多个 Tier 时按最高者处理。

## 2. 五个维度：逐条回答「是 / 否 / 不适用」

每个问题回答「否」即构成一条发现，按第 3 节定级。

### D1 身份与隔离

- D1.1 新增或修改的接口是否声明了鉴权依赖（`get_current_user` / `get_current_user_or_agent` / `get_api_key_context` / `require_admin` 等），而不是依赖前端隐藏入口？
- D1.2 按资源 ID 访问实例、项目、工作区时，是否校验了调用者对该资源的成员关系或角色（如 `_ensure_instance_role`、`get_project_scope`、`require_project_admin`），而不只是校验"已登录"？
- D1.3 列表与统计类查询是否按调用者可见范围过滤，不会把其他项目 / 工作区的数据带出来？
- D1.4 智能体令牌（agent actor）与 API Key 调用路径是否只能触达其所属实例与工作区？
- D1.5 平台超管（`is_super_admin`）与普通管理员（`role == "admin"`）的权限是否没有被混用？

### D2 数据与并发

- D2.1 模型变更是否有对应迁移，迁移在已有数据上能否安全执行（新增非空列有默认值或回填、改名不丢数据）？
- D2.2 删除是否为软删除（`deleted_at`），唯一约束是否用 Partial Unique Index 排除已删除行，查询是否带 `not_deleted(...)`？
- D2.3 事务内是否没有调用 K8s、Docker、LLM、外部 HTTP 等慢速或不可回滚的操作？
- D2.4 可能并发执行的写操作（调度、部署、回调）是否考虑了重复执行与竞态（幂等键、唯一约束、行锁）？
- D2.5 后台任务与 SSE 流是否使用独立会话，没有跨请求复用已关闭的 `AsyncSession`？

### D3 架构与类型

- D3.1 路由层是否只做参数解析、鉴权与响应组装，查询与写入放在 `app/services/`？
- D3.2 服务层是否没有抛 `HTTPException` 或依赖 `fastapi`，错误用 `app/core/exceptions.py` 中的业务异常表达？
- D3.3 失败响应是否保持 `code + error_code + message_key + message + data` 契约，前端能按 `message_key` 翻译？
- D3.4 新逻辑是否搜索并同步了同源逻辑副本（三条引擎链路、多个 provider 中的相同处理）？
- D3.5 前端是否复用已有 API client 与类型，没有手写一份与后端不一致的 DTO？

### D4 影响面

- D4.1 改动是否影响已部署环境的升级路径（`deploy/`、`docker-compose.yml`、环境变量、镜像标签），并在 PR 中说明了升级步骤？
- D4.2 对外 API 是否保持向后兼容；不兼容时是否更新了 `docs/外部API设计.md` 并说明迁移方式？
- D4.3 引擎 bridge / 插件协议的改动是否与对应引擎版本兼容（对照引擎升级 PR 中的集成面检查清单，或给出引擎源码依据）？
- D4.4 配置项新增或改名是否同步了 `.env.example`、`docker-compose.yml` 与文档？

### D5 验证

- D5.1 变更路径是否有测试覆盖（新增行为有新测试，修复 bug 有复现用例）？
- D5.2 新测试是否优先使用真实数据库与真实对象，Mock 只出现在外部系统边界且注明了理由？
- D5.3 关于引擎行为的判断是否有源码依据，而不是从 bridge 透传代码反推？
- D5.4 PR 描述中的"已验证"是否具体（跑了哪些测试、在哪个环境验证），没有验证的部分是否写明？

## 3. 严重度（P0–P3）

| 级别 | 含义 | 处理 |
|------|------|------|
| P0 | 越权访问、数据泄露或丢失、密钥暴露、生产不可用 | 必须修复后合并 |
| P1 | 功能错误、迁移不安全、并发缺陷、对外 API 破坏性变更 | 必须修复后合并 |
| P2 | 架构侵蚀（D3）、缺少测试、可维护性问题 | 原则上修复；推迟需在 PR 中记录原因与跟进项 |
| P3 | 命名、注释、可读性建议 | 作者自行决定 |

只报告有把握的问题。不确定时写成问题而不是结论，并标注 `[需确认]`。

## 4. 输出格式

```markdown
**Tier**：2（触及 app/models/ 与 alembic/）

**发现**
1. [P1][D2.1] `services/backend/alembic/versions/xxxx.py:20` — 新增非空列 `foo` 没有默认值，已有数据的库升级会失败。建议：先加可空列并回填，再改非空。
2. [P2][D3.1] `services/backend/app/api/items.py:45` — 路由内直接 `db.execute(select(...))`，且带了 guard-ignore，理由"临时"不成立。建议：移到 `item_service.list_items`。

**未发现问题的维度**：D1、D4、D5
**绕过检查**：新增 1 条 guard-ignore（见发现 2）
**结论**：需修改（存在 P1）
```

- 每条发现必须带：级别、维度编号、`文件:行号`、问题、建议
- 没有发现时明确写"未发现问题"，并列出已判定的维度
- 结论只取三种：可合并 / 需修改 / 需讨论
