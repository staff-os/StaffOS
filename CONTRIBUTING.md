# Contributing to StaffOS

感谢你对 StaffOS 的关注！以下是参与贡献的指南。

## 开发环境

### 前置条件

| 依赖 | 版本 |
|------|------|
| Python | >= 3.12 |
| [uv](https://docs.astral.sh/uv/) | 最新版 |
| Node.js | >= 22 |
| npm | 最新版 |
| PostgreSQL | 数据库 |

### 后端

```bash
cd services/backend
cp .env.example .env   # 填入实际配置
uv sync
uv run uvicorn app.main:app --reload --port 8000
```

### 前端（工作台）

```bash
cd services/workbench
npm install
npm run dev
```

### Git 钩子（建议，克隆后执行一次）

```bash
sh scripts/setup-dev-hooks.sh
```

安装后每次 `git commit` 会自动对暂存文件做秒级检查（仓库规则、增量守卫、Ruff、工作台 ESLint，以及装了 gitleaks、shellcheck 时的密钥与脚本检查），并检查提交信息格式。缺少的可选工具会提示后跳过。钩子只为更早发现问题，CI 才是最终权威；确需跳过可用 `git commit --no-verify`。

## 贡献流程

1. Fork 本仓库
2. 基于 `main` 创建功能分支：`git checkout -b feat/your-feature`
3. 编写代码并确保通过检查（见下方）
4. 提交 commit（格式见下方）
5. 推送分支并创建 Pull Request

## 代码检查

提交 PR 前请确保以下检查通过：

```bash
# 仓库规则（根目录执行）
python scripts/check_docs_consistency.py
python scripts/check_repo_rules.py
python scripts/guards/python_guard.py --staged   # 增量守卫：只拦新增的路由层 SQL、测试 Mock、物理删除、getattr、Any

# 后端（pytest 需要 PostgreSQL，可用 TEST_DATABASE_URL 指定测试库）
cd services/backend
uv run ruff check app tests
uv run lint-imports    # 分层与模块边界；违规修好后请同步删掉 pyproject.toml 里对应的 ignore_imports 行
uv run python alembic/check_drift.py   # 本地库已升级到 head 时，确认模型与迁移没有基线外的差异
uv run pytest

# 前端（Workbench）
cd services/workbench
npm run lint    # ESLint；修好存量违规后用 npm run lint:prune 收缩 eslint-suppressions.json
npm run build   # 含 tsc -b
npm test
```

CI 还会检查 PR 标题格式（`<type>(<scope>): <中文描述>`）、提交信息不含 `Co-authored-by`，并对新增提交做密钥扫描。

## Commit Message 格式

```
<type>(<scope>): <中文描述>
```

- **type**: feat / fix / docs / style / refactor / perf / test / chore
- **scope**: 可选，如 frontend、backend、deploy、instance 等
- **描述**: 使用中文，50 字符内

示例：

```
feat(instance): 实例列表新增搜索功能
fix(deploy): 修复部署超时未清理资源的问题
docs: 更新后端架构设计文档
```

## 代码规范

- 禁止在 UI 中使用 emoji，统一使用 `lucide-react` 图标组件
- Python 使用类型注解（Python 3.12+）
- 数据删除使用软删除（`deleted_at` 字段），禁止物理删除
- Docker 镜像构建必须指定 `--platform linux/amd64`

完整规范参见 [AGENTS.md](AGENTS.md)。

## Issue 规范

- Bug 报告请使用 [Bug Report 模板](.github/ISSUE_TEMPLATE/bug_report.md)
- 功能建议请使用 [Feature Request 模板](.github/ISSUE_TEMPLATE/feature_request.md)
- 描述尽量详细，附上复现步骤、截图、日志等

## License

贡献的代码将以 [Apache License 2.0](docs/upstream-notices.md) 发布。
