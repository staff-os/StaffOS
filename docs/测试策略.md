# 测试策略

本文说明 StaffOS 的测试分层、目录约定、测试替身的使用边界，以及 CI 中运行哪些测试。规则对应的自动检查见根目录 `AGENTS.md` 的「规则与检查对照」。

## 1. 原则

- 测试验证行为，不验证实现细节：断言接口返回、数据库状态、发出的事件，而不是"调用了哪个内部函数几次"
- 能用真实依赖就不用替身：测试库是真实 PostgreSQL，序列化、约束、事务问题只有连真库才能暴露
- 替身只放在外部系统边界，并写明理由
- 覆盖率只作诊断，不设门槛

## 2. 后端

### 2.1 测试分层

| 层级 | 测什么 | 依赖 |
|------|--------|------|
| 单元 | 纯函数、解析与转换逻辑、状态机 | 不连库、不起应用 |
| 服务集成 | `app/services/` 中的业务函数 | 真实测试库，通过 `AsyncSession` 调用 |
| 接口集成 | 路由、鉴权、请求校验与响应契约 | 真实测试库，通过 `httpx.AsyncClient` + `ASGITransport` 调用应用 |

新增功能至少要有服务集成或接口集成测试；修复缺陷先写能复现问题的用例。

### 2.2 测试数据库

- 默认连接 `postgresql+asyncpg://staffos:staffos@localhost:5432/staffos_test`，可用 `TEST_DATABASE_URL` 覆盖
- 镜像需带 pgvector（与 `docker-compose.yml` 一致，使用 `pgvector/pgvector:pg16`）
- `tests/conftest.py` 在每个用例前建表（先创建 `vector` 扩展），用例结束后重建 `public` schema，每个用例都从空库开始
- 没有可用数据库时，连库用例会报错而不是跳过；CI 的 backend job 会启动 PostgreSQL 服务

### 2.3 目录约定

- 新测试按 `app/` 的目录结构放置：`app/services/foo_service.py` 的测试放 `tests/services/test_foo_service.py`，`app/api/portal/bar.py` 放 `tests/api/portal/test_bar.py`
- 现有约 80 个测试平铺在 `tests/` 根目录，不要求一次性迁移；修改某个用例时可顺带移动到对应目录
- 文件名以 `test_` 开头，用例函数名描述行为（`test_agent_instance_skills_skips_member_check`）

### 2.4 测试替身

优先级：真实对象 > 测试库中的真实数据 > `monkeypatch` 替换外部调用 > `Mock` / `MagicMock` / `AsyncMock` / `SimpleNamespace`。

允许使用替身的外部系统边界：

- K8s API、Docker daemon、远端文件系统（`remote_fs`）
- 引擎隧道与 bridge、LLM 与模型网关、飞书 / 钉钉等第三方 HTTP 接口
- 时间、随机数、环境变量等不可控输入

新增 Mock 类替身会被增量守卫 `no-new-test-mock` 拦下，确属边界时在该行或上一行注明：

```python
# guard-ignore: no-new-test-mock -- boundary: K8s API
k8s_client = AsyncMock()
```

不要用替身代替数据库会话：用 `db.execute` 的调用顺序排列返回值的测试，在代码多一次查询时就会失效（`tests/test_tunnel_context_prompt.py` 曾因此整组失败）。

### 2.5 本地运行

```bash
cd services/backend
uv run pytest                                  # 全部
uv run pytest tests/services/test_foo.py -k bar   # 单个
```

## 3. 前端（工作台）

- 框架：Vitest + happy-dom（`vite.config.ts`）
- 测试文件与源码放在一起，命名 `*.test.ts` / `*.test.tsx`
- 优先测试 store、数据转换与 API 层（`src/store/`、`src/agentos/**/api.ts`）；组件测试关注用户可见行为
- `src/i18n/locales.test.ts` 保证中英文词条键集合一致，新增词条时两种语言必须同时添加

```bash
cd services/workbench
npm test
```

## 4. CI 中运行的测试

| Job | 内容 |
|-----|------|
| repo-rules | 守卫与类型对比脚本的自测（`scripts/guards/test_python_guard.py`、`scripts/test_type_diff.py`） |
| backend | Ruff、`lint-imports`、迁移升级与漂移检查、`pytest`（连 PostgreSQL 服务） |
| workbench | `npm run lint`、`npm run build`（含 `tsc -b`）、`npm test` |
| 类型检查报告 | mypy 新增诊断评论，不阻塞 |

## 5. 审查时的测试判定

对应审查规范 `.github/instructions/code-review.instructions.md` 的 D5：

- 变更路径是否有测试覆盖，修复缺陷是否有复现用例
- 新测试是否连真实数据库，替身是否只在外部系统边界并注明理由
- PR 描述中的"已验证"是否具体，没有验证的部分是否写明
