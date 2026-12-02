---
name: e2e-playwright
description: 编写、修改或审查 `e2e/` 下的全栈 E2E 用例时使用：spec 文件、fixture、种子、mock 模型规则、标签与定位器。不用于工作台的 Vitest 单元测试、后端 pytest，也不用于临时用浏览器工具点页面验证改动。
---

# StaffOS 全栈 E2E

目录结构、生命周期、标签、命令和 fixture 契约全部由 [`e2e/AGENTS.md`](../../../e2e/AGENTS.md) 拥有；本技能只规定执行顺序，不另立规则。

## 流程

1. **先问值不值得**：只为跨越多个服务（页面、后端、llm-proxy、引擎）的关键用户旅程写 E2E。单个服务内能证明的行为，写在该服务的单元或接口测试里。
2. **从真实默认状态出发**：种子只建立前置条件（管理员、默认模型），不为了让用例有意义而制造与产品默认相反的状态。需要新的前置条件时，优先在用例里通过 `api` 准备并登记清理；所有用例都需要时才放进 `e2e/scripts/seed.mjs`。
3. **读相邻的代码**：目标 spec、`tests/support/` 和要用到的页面组件。定位器文案以工作台的中文词条为准（`services/workbench/src/i18n/`），先找已有的 `aria-label`、`placeholder` 或按钮文字。
4. **写用例**：被测动作走浏览器，断言用户可见结果；自建资源立刻登记 `cleanup`；不写固定等待。需要模型配合时用 mock 模型的约定（`E2E-REPLY`、`[e2e-tool:...]`），不要为某条用例改 mock 的通用规则，确需扩展时同步补 `mock-llm/server.test.mjs`。
5. **验证**：先跑 `npm run check`；能起 Docker 时跑最窄的范围（`npm run e2e -- tests/<file>.spec.ts`），改了 fixture、种子、配置或 mock 模型时再跑 `npm run e2e:smoke`。不能起 Docker 时说明哪些只做了静态校验。

## 审查要点

按严重度报告：可复现的错误断言（断言了不可见的内部状态、断言恒真）、不稳定来源（固定等待、依赖执行顺序、共享资源未隔离、清理遗漏）、违反 `e2e/AGENTS.md` 约定的写法。同时写明验证到了什么、哪些依赖（引擎、真实模型、K8s）没有覆盖。

## 引入新写法前

本地代码和 `e2e/AGENTS.md` 都没有先例的 Playwright 用法（新的 fixture 作用域、路由拦截、多上下文等），先查对应版本的 Playwright 官方文档，并在 PR 描述里说明为什么需要。
