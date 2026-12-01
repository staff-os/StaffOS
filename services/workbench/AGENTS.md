# services/workbench 规则

就近原则：修改本目录下的文件时，本文件与根目录 `AGENTS.md` 同时适用；两者冲突时以本文件为准。
每条规则后的括号注明兜底检查，「仅审查」表示没有自动检查。

## 界面

- 禁止 emoji 与符号图标，图标统一用 `lucide-react`（ESLint `staffos/no-emoji`、`check_repo_rules.py`）
- 用户可见文案走 i18n 词条，中英文词条键集合保持一致（`src/i18n/locales.test.ts`；"文案必须走词条"仅审查）
- 错误提示优先用后端返回的 `message_key` 翻译，缺词条时回退 `message`（仅审查）
- 错误及权限不足提示给出可执行的下一步。空状态说明当前原因和可以采取的操作，异步操作提供加载、进度或结果反馈（仅审查）
- 下拉选择复用工作台现有选择组件，保持键盘操作可用。滚动区域使用现有样式和 Tailwind 的 `overflow-y-auto` 或 `overflow-x-auto`，组件中避免另写滚动条样式。复用已有按钮与交互样式，可点击的自定义元素提供相应的指针和键盘行为（仅审查）
- 页面改动按[开发流程](../../docs/engineering/development-workflow.md#计划与自审)说明用户可见变化。页面自动化测试仅在用户明确要求或确认后运行，默认使用构建、类型检查和单元测试（仅审查）

## 数据访问

- 组件（`.tsx`）不直接调用 `fetch`，统一走 `src/lib/api.ts` 或各模块的 `api.ts` / `*Api.ts`（ESLint `no-restricted-globals`）
- 复用已有 API client 与类型，不手写与后端不一致的 DTO（仅审查）
- 请求由 API client 统一带上 `Accept-Language`。词条键使用小写点分层级，插值使用命名参数，计数参数统一为 `count`（仅审查）

## 写法

- 任何 `eslint-disable` 都要写理由：`// eslint-disable-next-line <rule> -- <理由>`（ESLint `require-description`）
- hooks 必须在组件顶层无条件调用（ESLint `react-hooks/rules-of-hooks`）
- 存量违规登记在 `eslint-suppressions.json`：修好后运行 `npm run lint:prune` 收缩，不为新代码追加（文件中留有已不存在的条目时 lint 失败）
- 扩展 `window` 属性时，在 `.d.ts` 文件中用 `declare global` 扩展 `Window`，并用 `export {}` 使该声明文件成为模块。运行时注入的属性应为可选并说明注入方（TypeScript）
- 图标字段使用 `lucide-react` 的 `LucideIcon` 类型，保留组件原有属性类型（TypeScript）

## 本地检查

前端代码提交前须实际运行构建或 `npx tsc -b --noEmit`，支持本机和 WSL。修改 `.d.ts` 后先清除相关 `tsbuildinfo` 缓存再检查。

```bash
npm run lint
npm run build   # 含 tsc -b
npm test
```
