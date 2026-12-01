# 01 接入与工作台：浏览器持有哪些状态

[系列首页](README.md) · 下篇：[API 与控制面](02-control-plane.md)

这一层负责用户看得见、点得到的部分：登录、选择员工、输入需求、查看回复和管理配置。工作台与管理界面都在同一个 React 应用里。React 负责把界面拆成可组合的组件，例如聊天区、输入框和侧栏。

以“分析资料并生成报告”为例：前端收集文字和附件，把请求交给后端；后端不断发来进度，前端再把进度更新到当前会话。要读懂这一层，先分清**页面入口、页面记住的状态、与后端通信**这三件事。

## 从第一次访问到可以发消息

![工作台进入过程中的初始化、身份和改密检查](diagram/workbench@2x.png)

图中向下是继续检查，向右是跳转到需要处理的页面。[查看 SVG 原图](diagram/workbench.svg)。例如，第一次部署还没完成系统设置，会先进入设置页；已有账号但登录失效，则进入登录页。两种情况需要处理的事情不同。

1. [main.tsx](../../services/workbench/src/main.tsx) 把应用放到网页里。[App.tsx](../../services/workbench/src/App.tsx) 根据访问地址选择页面，单独处理 `/setup`、`/login`、`/force-change-password`；老 `/agentos` 地址跳回根地址。其余内容经 `AuthGuard` 检查后才能进入。
2. `AuthGuard` 先查初始化状态，再查本地 token、加载用户、判断是否必须改密码。初始化状态查询异常与明确的“未初始化”走不同分支：前者继续检查身份，后者跳安装页。登录态不是初始化状态。
3. [AgentOSApp](../../services/workbench/src/agentos/AgentOSApp.tsx) 通过 `useAgentosBootstrap` 加载工作台，按当前上下文装配单聊、调度、群组和 [AdminApp](../../services/workbench/src/admin/AdminApp.tsx)。管理界面是同一应用内的视图；隐藏菜单不能代替后端鉴权。
4. 用户选择员工、输入并发送时，组件委托 [workbench store](../../services/workbench/src/store/workbench.ts) 处理会话、附件、请求和输出状态；[agentRun store](../../services/workbench/src/store/agentRun.ts) 根据运行事件更新展示内容。刷新页面后，前端需要重新向后端查询会话和运行记录。

## 状态要放对地方

这里的“状态”就是页面当前记住的信息，例如正在看哪段会话、有哪些文件待发送。`store` 是让多个组件共享这些信息的位置。输入框、侧栏和聊天区需要看到一致的状态，才不会出现侧栏选中了会话 B，文字却还写进会话 A 的情况。

| 状态 | 负责人 | 为什么区分 |
|---|---|---|
| 当前用户、初始化结果 | [auth store](../../services/workbench/src/stores/auth.ts)、[systemInit](../../services/workbench/src/stores/systemInit.ts) | 尚未创建首个账号和登录过期，需要不同界面 |
| 当前会话、正在输出的会话、待发附件、调度暂停点 | [workbench store](../../services/workbench/src/store/workbench.ts) | 从会话 A 切到 B 是切视图，不应把 A 的增量接到 B，也不应把切换当停止 |
| 当前工作区域和交互展示 | [AgentOSApp](../../services/workbench/src/agentos/AgentOSApp.tsx)、[聊天呈现](../../services/workbench/src/agentos/chat.tsx) | 输入框的“停止”调用 `abortCurrentRun`；它与卸载组件是两种意图 |
| 用户可见资源、持久的 run 与事件 | 后端资源 API | 前端缓存可重建，不作为权限或任务完成的证据 |

## 页面怎样和后端交谈

普通接口适合“一问一答”，例如拿到员工列表。SSE 适合“请求发出后，服务器持续送来进度”，例如回答逐段出现。WebSocket 允许连接两端持续互发消息，终端输入和员工隧道会用到它。名字不同，是因为交互方式不同。

- 普通 JSON 请求：[lib/api.ts](../../services/workbench/src/lib/api.ts) 以 `/api/v1` 为基址，带上身份、语言和当前项目；并发 401 共用刷新队列。项目不可访问与必须改密是不同的 403 分支。错误带 `message_key` 时由界面优先本地化，保留 `message` 作为回退；不要只匹配一段中文提示。
- 流式请求：[lib/sse.ts](../../services/workbench/src/lib/sse.ts) 和会话 store 处理增量数据；[nginx.conf](../../services/workbench/nginx.conf) 的普通 `/api/` 反代关闭缓冲。若整个回答最后一次才显示，应先区分上游没有发增量，还是中间代理缓冲了响应。
- 实例终端使用单独的 WebSocket 升级规则；员工回连隧道则是**实例到后端**，不是浏览器终端。终端能打开、静态页面可加载，都不是 Agent 能对话的证明。

**改动定位：** 切会话后串消息，先看 [切换用例](../../services/workbench/src/store/sessionSwitch.test.ts) 和 [流式用例](../../services/workbench/src/store/streaming.test.ts)；若后台同一 run 也缺事件，再沿 [执行层](04-execution.md) 追，而不是先改聊天气泡。

## 用一次切换会话理解实现

假设员工正在生成报告，你切到另一段聊天。此时变化的是“当前看哪段会话”；后台生成报告的那轮任务仍可能继续。稍后切回来，页面要用该会话和 run 的标识补齐进度。

如果你点击“停止”，前端会明确调用 `abortCurrentRun`，要求后端停止对应执行。开发时把这两个动作分开处理，就能避免用户只是切换页面，却意外终止工作。

阅读代码时，可以从 `App.tsx` 看进入条件，再到 `AgentOSApp.tsx` 找界面事件，最后跟到 store 中的请求。这样每一步都有一个具体问题，不必从整份大文件的第一行读到最后一行。
