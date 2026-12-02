# e2e 规则

就近原则：修改本目录下的文件时，本文件与根目录 `AGENTS.md` 同时适用；两者冲突时以本文件为准。
写或审查用例时按 [E2E 技能](../.agents/skills/e2e-playwright/SKILL.md)的流程执行。设计背景见[代码质量保障方案](../docs/代码质量保障方案.md)第 5.5 节。

## 结构

| 路径 | 归属 |
|------|------|
| `e2e/scripts/run.mjs` | 唯一编排入口：起 compose、等就绪、种子、跑 Playwright、收日志、拆除。CI 只调用它 |
| `e2e/scripts/seed.mjs` | 种子：管理员改成 E2E 密码、系统初始化指向 mock 模型。只走后端接口，不直接写数据库 |
| `e2e/scripts/check-list.mjs` | 不起环境的用例清单检查 |
| `e2e/compose.e2e.yml`、`e2e/e2e.env` | 叠加在根目录 `docker-compose.yml` 上的 E2E 覆盖与测试用变量 |
| `e2e/mock-llm/` | OpenAI 兼容的确定性模型服务，规则见 `server.mjs` 顶部注释 |
| `e2e/tests/support/` | `e2eEnv` 配置、`api` / `cleanup` / `loggedInPage` fixture |
| `e2e/tests/*.spec.ts` | 用例，一个文件一段用户旅程 |

## 用例约定

- 被测动作在浏览器里完成；`api` fixture 只用于准备数据、轮询结果和清理（仅审查）
- 断言用户可见的结果：对话断言回复出现在页面上且刷新后仍在，删除断言列表消失后再用接口确认 `deleted_at` 有值（仅审查）
- 用例自建资源用 `resourceName()` 命名（`E2E-<运行编号>-<label>`），创建后立刻用 `cleanup` 登记删除；清理失败会让用例失败（fixture）
- 不写固定等待（`waitForTimeout`），用定位器断言或 `expect.poll`（仅审查）
- 定位器优先 `getByRole`、`getByLabel`、`getByPlaceholder`、`getByText`，不依赖 CSS 类名和 DOM 层级（仅审查）
- 账号、邮箱一律 `@example.com`，密钥只用 `e2e.env` 里的测试值（`check_repo_rules.py`、gitleaks）
- 模型回复是确定的：普通消息回 `E2E-REPLY: <原文>`，消息里写 `[e2e-tool:<工具名> {参数}]` 触发工具调用，工具结果之后回 `E2E-TOOL-RESULT: ...`（`mock-llm/server.test.mjs`）

## 标签

| 标签 | 含义 | 默认 |
|------|------|------|
| `@smoke` | PR 必跑的冒烟集 | 运行 |
| `@external-model` | 需要真实模型 | 排除 |
| `@k8s` | 需要 K8s 计算后端 | 排除 |
| `@sso` | 需要飞书 SSO | 排除 |
| `@quarantine` | 隔离中的不稳定用例 | 排除 |

被排除的标签用 `E2E_INCLUDE_TAGS=@k8s,@sso` 选入（`playwright.config.ts`）。
`@quarantine` 必须同时带注解 `{ type: 'quarantine', description: 'owner=<负责人> until=YYYY-MM-DD <原因>' }`，过期由 `check:list` 拦下。
暂时无法实现的旅程用 `test.fixme` 并在注解里写明阻塞原因，不要删掉或写成空的通过用例。

## 本地检查

不起环境（与 CI 的 `E2E 静态校验` 一致）：

```bash
cd e2e
npm ci
npm run check      # tsc、mock 模型自测、用例清单
```

完整运行需要 Docker Compose 2.24 以上，端口 4580-4584 空闲：

```bash
npx playwright install chromium
npm run e2e:smoke                       # 只跑 @smoke
npm run e2e -- tests/auth.spec.ts       # 指定文件
npm run e2e -- --keep                   # 保留环境排查，按提示的命令销毁
E2E_WITH_ENGINE=1 npm run e2e           # 同时启动共享宿主引擎
```

报告在 `playwright-report/`，trace、截图与全部服务日志（`compose.log`）在 `test-results/`。

## CI

`.github/workflows/e2e.yml`：PR 跑静态校验与 `@smoke`，每晚跑全部确定性用例，可手动触发并指定 `--grep`。
观察期内不挂进「质量门禁结果」，失败不阻断合并；失败时下载 `e2e-report-*` 产物看 trace 与日志。
