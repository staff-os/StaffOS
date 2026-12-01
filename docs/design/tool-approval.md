# 工作台工具审批交互

状态：**as-built**（DataAgent 引擎链路已落地；qwenpaw / hermes 只享受参数渲染部分）

工作台里智能体调用受管控的工具时，会停下来等用户拍板。这份文档讲这条链路的四层数据流、
两类卡片各自的形态，以及「答案怎么回到引擎」这条路为什么走成现在这样。

## 两类卡片

同一条 `approval.required` 事件，前端按工具名分成两种呈现：

| | 普通授权 | 交互提问 |
|---|---|---|
| 触发 | 除 `AskUserQuestion` 外的所有工具 | `tool_name === 'AskUserQuestion'` 且能解析出问题 |
| 表头 | 盾牌图标 +「需要你的授权」+ 风险等级 | 问号图标 +「需要你的输入」 |
| 主体 | 风险摘要 + 结构化入参 | 问答表单：选项卡片、自定义回复、多问题 tab |
| 动作 | 仅此一次 / 始终允许 / 拒绝 | 提交 / 拒绝 |
| 结论文案 | 已批准 / 已拒绝 | 已回答 / 已拒绝 |

`AskUserQuestion` 本质是「智能体在问用户」，走审批通道只因为它同样要阻塞等人回应。
渲染成三个放行按钮会让用户没有回答的入口，「始终允许」对一个提问更无从谈起。

解析不出问题（结构化入参没下发）时**退回普通授权卡片**，而不是显示一张空表单。

## 数据流

```
引擎 permission_request(requestId, toolName, input, risk)
  │
  ├─ bridge eventMapper.onPermissionRequest
  │    params_text  ← JSON.stringify(input, 2)，截断到 2000 字符（展示用）
  │    params       ← input 原文对象，仅 AskUserQuestion，16KB 上限（渲染表单用）
  │  channel.trackApproval 同时把 input 原文缓存在 approvalInput
  │
  ├─ 后端 workbench.py 事件转发 → emitter.approval_required
  └─ 前端 approval.required 事件 → ApprovalCard

用户提交作答
  │
  ├─ POST /workbench/runs/{run}/approvals/{req}
  │    { decision: "approve", scope: "exact", answers: { 问题: 答案 } }
  │    校验：只在 approve 时收，限 8 条、单条 2000 字符
  │
  ├─ tunnel APPROVAL_DECISION payload.answers
  │
  ├─ bridge handleApprovalDecision
  │    updatedInput = { ...approvalInput.get(id), answers }
  │    approvalResponse.sendPermissionResponse(...)
  │
  └─ 引擎 permission_response(requestId, allowed, rule?, updatedInput)
       → conversationService.respondToPermission → 工具结果里带上 answers

结论回帧 settleApproval → approval.resolved(status, scope, answers)
  → 落进事件表，刷新页面后卡片仍能回显作答
```

### 为什么额外发一份 `params`

`params_text` 在 bridge 侧截断到 2000 字符（`eventMapper.ts` 的
`APPROVAL_PARAMS_MAX_CHARS`，与 qwenpaw 的 `_APPROVAL_PARAMS_MAX_CHARS` 对齐）。
一个带几个选项的提问很容易越线，而**截断后的 JSON 前端 `parse` 不出来**，表单就渲染不了。

所以提问工具额外发一份未截断的原文对象。只对这一个工具开口子：`Write` 之类的大
`content` 没有交互价值，白白过一遍隧道又要在事件表里存一份。

### 为什么 `input` 原文缓存在 bridge 侧

`updatedInput` 要带完整入参，但前端只回 `answers`。入参原文是引擎发出的，答案才是用户填的；
两者混在一个请求体里回来，就等于允许前端改写引擎的入参。

### 为什么 bridge 自己组 `permission_response` 帧

引擎的 `permission_response` 协议**本来就有 `updatedInput` 字段**
（DataAgent `src/server/ws/events.ts` 的 `ClientMessage`，`ws/handler.ts` 透传给
`conversationService.respondToPermission`），桌面端 AskUserQuestion 的答案走的就是它。

缺口只在 `adapters/common/ws-bridge.ts` 的便捷方法 `sendPermissionResponse(chatId,
requestId, allowed, rule)` 没开放这个参数，而它内部的 `send` 声明为 `private` ——
那是 TS 的编译期约束（不是 `#private` 字段），运行时就是原型上的普通方法。

引擎仓库不归平台改，所以 `bridges/dataagent/src/approvalResponse.ts` 自己组同一条合法帧
发出去。**发的不是私货字段，只是绕过一个没开放参数的封装。**

前提与兜底：
- 依赖 `WsBridge.send` 这个方法名。被重构掉时，运行时探测到不是函数就 warn 并退回公开方法
  放行——这一轮的答案丢了（模型拿到一个没有 answers 的工具结果），但引擎不会一直阻塞在
  `waiting_permission`：它在等审批期间停掉了自己的轮次看门狗，没人回帧这一轮就永远挂着。
- `tests/approvalResponse.test.ts` 锁住两条路径各自的帧形状与兜底行为。
- 上游哪天把 `updatedInput` 加进便捷方法的签名，这个文件就可以整个删掉。

## 参数渲染规则

`chat.approvalParams.tsx`。优先用结构化 `params`，否则 `JSON.parse(params_text)`，
**解析失败退回原来的 `<pre>`**——qwenpaw / hermes 的截断参数不会因此变差。

| 字段 | 呈现 |
|---|---|
| `command` / `cmd` / `script` | 终端图标 + 浅底代码块，独占一行 |
| `file_path` / `path` / `notebook_path` / `filePath` / `dir` / `cwd` | 文件图标 + 完整路径 |
| 其余标量 | 字段名（88px 定宽）+ 等宽值 |
| 多行或超 200 字符 | 默认收起前 3 行，可展开 |
| 数组 / 对象 | 缩进 JSON，同样可折叠 |

## 关键文件

| 层 | 文件 |
|---|---|
| bridge 事件映射 | `bridges/dataagent/src/eventMapper.ts`（`structuredParams`） |
| bridge 审批状态 | `bridges/dataagent/src/channel.ts`（`approvalInput` / `trackApproval` / `settleApproval`） |
| bridge 回投 | `bridges/dataagent/src/approvalResponse.ts` |
| 事件协议 | `services/backend/app/schemas/agent_event.py` |
| 审批端点 | `services/backend/app/api/portal/workbench.py`（`decide_approval`） |
| 隧道下发 | `services/backend/app/services/tunnel/adapter.py`（`send_approval_decision`） |
| 卡片 | `services/workbench/src/agentos/chat.tsx`（`ApprovalCard`） |
| 参数渲染 | `services/workbench/src/agentos/chat.approvalParams.tsx` |
| 问答表单 | `services/workbench/src/agentos/chat.askQuestion.tsx` |

`parseQuestions` 的入参归一逻辑对齐 DataAgent 桌面端
`desktop/src/components/chat/AskUserQuestion.tsx` 的 `parseInput` / `normalizeQuestion`：
同一个工具的入参有几种形状，两端要认得一样多，否则平台这边会把桌面端能渲染的问题判成
「没有问题」。跨仓无法 import，照抄并在文件头注明来源。

## 审批档位与这条链路的关系

档位（`approval_level`）决定**哪些工具调用会走到这条链路**，`bridges/dataagent/src/sessionControl.ts`
的 `mapApprovalLevel` 做映射：

| 工作台选项 | `approval_level` | 引擎 permissionMode | 效果 |
|---|---|---|---|
| 默认权限 | `smart` | `acceptEdits` | 自动接受文件编辑，**Bash 等仍要确认** |
| 自动执行 | `off` | `bypassPermissions` | 全部放行 |
| 严格模式 | `strict` | `default` | 每个工具调用都确认 |

注意「默认权限」下 Bash 仍会弹确认框——`acceptEdits` 在上游的语义只覆盖文件编辑，
不是「高风险才问」。

### 2026-09-07 实机排查：三档全部不生效

现象是选了「自动执行」，Bash 仍逐次弹确认框。逐层核到最后：**部署镜像里的 bridge 是旧版**，
`channel.ts` 没有 `applySessionConfig` / `mapApprovalLevel`，`sessionControl.ts` 文件都不存在
——`approval_level` 在 `tunnelClient.ts` 解析出来了，但没人消费（修它的是 `5ba6701b`，
2026-09-04）。前端发的 `{"approval_level":"off"}`、后端 `sanitize_approval_level`、隧道
payload 全都对，丢在最后一跳。CLI 于是一直停在引擎默认的 `--permission-mode default`，
那正是「每个工具调用都问」，所以三档实际都没生效，不只是「自动执行」。

镜像 tag 跟的是上游 DataAgent 版本，bridge 改了 tag 不变 —— 排查这类问题先进容器核对
实际代码，别只看仓库。详见 `artifacts/dataagent-image/README.md` 的「bridge 改动必须重建镜像」。

同一次修复还要带上 `IS_SANDBOX=1`：档位一旦生效，`off → bypassPermissions` 会立刻撞上
引擎 `src/setup.ts` 那道门（`--dangerously-skip-permissions` + `getuid()===0` + 无
`IS_SANDBOX` / `DATA_AGENT_BUBBLEWRAP` → `process.exit(1)`），而本镜像必须 root 运行。
只重建不补变量，「自动执行」会从「不生效」变成「CLI 起不来」。
