# services/backend 规则

就近原则：修改本目录下的文件时，本文件与根目录 `AGENTS.md` 同时适用；两者冲突时以本文件为准。
每条规则后的括号注明由哪项检查兜底，「仅审查」表示没有自动检查，需在代码审查中把关（见 `.github/instructions/code-review.instructions.md`）。

## 分层

- 路由层（`app/api/`）只做参数解析、鉴权与响应组装，查询与写入放进 `app/services/`（`python_guard.py` 的 `no-new-api-sql`，存量不拦）
- 依赖方向：传输层 → services → models/schemas → 基础设施，`app.services` 不直接导入 `app.api` 与 `fastapi`（`lint-imports`，契约见 `pyproject.toml` 的 `[tool.importlinter]`）
- 服务层错误用 `app/core/exceptions.py` 的业务异常表达，不抛 `HTTPException`（`lint-imports` 拦直接导入；其余仅审查）
- 失败响应保持 `code + error_code + message_key + message + data` 契约。保留现有错误码与词条键，避免把 `detail` 用作前端展示的主路径（仅审查）
- `ignore_imports` 是存量基线：修好一条就删一条，不为新代码追加（`lint-imports` 对不再匹配的条目报错）

## 权限边界

- 平台管理员与资源成员是不同权限层级。平台管理入口使用 [鉴权依赖](app/core/deps.py) 的 `require_admin` 或 `require_super_admin_dep`，按接口所需权限选择。
- 项目、实例、工作区分别使用 `ProjectMember`、`InstanceMember`、`WorkspaceMember` 及已有访问策略。新增成员列表、计数和协作者选择时复用同一资源范围与可见性判断，过滤软删除记录。
- `X-Project-Id` 用于项目范围解析。项目范围可为空，接口仍需独立执行鉴权。默认项目、所有者和管理员的例外以现有访问策略为准。

## 数据

- 删除一律软删除（设置 `deleted_at`），唯一约束用 Partial Unique Index（`no-new-physical-delete` 拦新增物理删除；索引仅审查）
- 新增 / 修改 Model 必须生成迁移：`uv run alembic revision --autogenerate -m "<english_summary>"`，`-m` 用英文（`alembic/check_drift.py`；英文文件名由 `check_repo_rules.py` 兜底）
- autogenerate 输出里的历史漂移（EE 表、clusters 遗留列、技能相关遗留索引、trgm 索引）已登记在 `alembic/drift_baseline.txt`，生成迁移时照例剔除；修复某项漂移后删掉基线对应行
- 事务内不调用 K8s、Docker、LLM、外部 HTTP（仅审查）
- 删除时复用 `BaseModel.soft_delete()`，按业务关系同步标记子记录。读取活跃记录时使用 `not_deleted()` 或等价条件（仅审查）
- 审阅自动生成的迁移，尤其是列重命名和部分唯一索引。模型与迁移一起提交（仅审查）

## 类型与写法

- 不新增 `Any` 注解与 `getattr` 反射（`no-new-any`、`no-new-getattr`）
- 业务代码用 `logging`，不用 `print`；日志消息不用 f-string（Ruff `T201`、`G004`）
- 新增类型诊断会在 PR 上以评论形式提示，暂不阻塞（`type-check.yml`）
- 检查局部导入的符号在使用处可见，尤其是启动流程和按条件执行的分支（仅审查）

## 实例与技能

- 改实例部署、文件访问、日志或重启时，按[运行与部署规范](../../docs/engineering/operations.md)核对运行引擎和计算后端的各个实现。
- 工作区协作、Agent 行为、渠道插件或 Agent 可调用 API 变更时，检查[技能包模板](app/data/skill_templates/skill_pack_templates/)与[内置技能](app/data/builtin_skills/README.md)。核对技能正文、工具白名单、MCP 和引擎配置。技能包模板变更时同步其版本，内置技能目录由校验和识别变更。
- 检查已安装实例的补发需求。更新技能记录后，存量实例仍需按[内置技能升级指引](app/data/builtin_skills/README.md#升级策略)补发或重新安装。

## 测试

- 详见 `docs/engineering/testing.md`
- 新测试优先连真实测试库、用真实对象；Mock 只放在外部系统边界，并写明理由（`no-new-test-mock`，豁免写法 `# guard-ignore: no-new-test-mock -- boundary: <原因>`）
- 新测试文件按 `app/` 的目录结构放到 `tests/` 对应子目录（仅审查）

## 本地检查

```bash
uv run ruff check app tests
uv run lint-imports
uv run pytest                              # 需要 PostgreSQL，可用 TEST_DATABASE_URL 指定
uv run python alembic/check_drift.py       # DATABASE_URL 指向已 upgrade head 的库
python ../../scripts/guards/python_guard.py --staged
```
