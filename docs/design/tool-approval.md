# 工作台工具审批交互

状态：**平台侧已落地**。QwenPaw bridge 下发截断后的 `params_text`，工作台按参数渲染规则展示。交互提问需要 bridge 额外下发结构化 `params` 并把作答交回引擎，目前内置 bridge 都没有实现这一半。

工作台里智能体调用受管控的工具时，会停下来等用户拍板。这份文档讲这条链路的数据流、两类卡片各自的形态，以及 bridge 要接入时需要遵守的约定。

## 两类卡片

同一条 `approval.required` 事件，前端按工具名分成两种呈现：

| | 普通授权 | 交互提问 |
|---|---|---|
| 触发 | 除 `AskUserQuestion` 外的所有工具 | `tool_name === 'AskUserQuestion'` 且能解析出问题 |
| 表头 | 盾牌图标 +「需要你的授权」+ 风险等级 | 问号图标 +「需要你的输入」 |
| 主体 | 风险摘要 + 结构化入参 | 问答表单：选项卡片、自定义回复、多问题 tab |
| 动作 | 仅此一次 / 始终允许 / 拒绝 | 提交 / 拒绝 |
| 结论文案 | 已批准 / 已拒绝 | 已回答 / 已拒绝 |

`AskUserQuestion` 本质是「智能体在问用户」，走审批通道只因为它同样要阻塞等人回应。渲染成三个放行按钮会让用户没有回答的入口，「始终允许」对一个提问更无从谈起。

解析不出问题（结构化入参没下发）时**退回普通授权卡片**，而不是显示一张空表单。

## 数据流

```
bridge 上报 chat.response.approval
  │    params_text  ← 入参的 JSON 文本，截断到 2000 字符（展示用）
  │    params       ← 入参原文对象，仅交互提问需要（渲染表单用）
  │
  ├─ 后端 workbench.py 事件转发 → emitter.approval_required
  └─ 前端 approval.required 事件 → ApprovalCard

用户作答
  │
  ├─ POST /workbench/runs/{run}/approvals/{req}
  │    { decision: "approve", scope: "exact", answers: { 问题: 答案 } }
  │    校验：answers 只在 approve 时收，限 8 条、单条 2000 字符
  │
  ├─ tunnel APPROVAL_DECISION（payload.answers）
  └─ bridge 把决定与作答交回引擎

bridge 回报结论 → approval.resolved(status, scope, answers)
  → 落进事件表，刷新页面后卡片仍能回显作答
```

## bridge 接入约定

- **`params_text` 截断到 2000 字符。** 与 QwenPaw bridge 的 `_APPROVAL_PARAMS_MAX_CHARS` 一致。
- **交互提问额外发一份未截断的 `params`。** 一个带几个选项的提问很容易超过 2000 字符，截断后的 JSON 前端解析不出来，表单就渲染不了。只对提问工具这样做：`Write` 之类的大 `content` 没有交互价值，不必过隧道再在事件表里存一份。
- **入参原文留在 bridge 侧。** 前端只回 `answers`。bridge 用自己缓存的入参原文和 `answers` 组装交回引擎的内容，不接收前端改写过的入参。
- **结论要回帧。** 引擎处理完决定后，bridge 回一帧带 `status` 的审批事件，平台据此落 `approval.resolved`。

## 参数渲染规则

`chat.approvalParams.tsx`。优先用结构化 `params`，否则 `JSON.parse(params_text)`，**解析失败退回原来的 `<pre>`**，截断的参数不会因此变差。

| 字段 | 呈现 |
|---|---|
| `command` / `cmd` / `script` | 终端图标 + 浅底代码块，独占一行 |
| `file_path` / `path` / `notebook_path` / `filePath` / `dir` / `cwd` | 文件图标 + 完整路径 |
| 其余标量 | 字段名（88px 定宽）+ 等宽值 |
| 多行或超 200 字符 | 默认收起前 3 行，可展开 |
| 数组 / 对象 | 缩进 JSON，同样可折叠 |

`chat.askQuestion.tsx` 的 `parseQuestions` 认得同一工具入参的几种形状，解析不出问题时返回空，由卡片退回普通授权。

## 关键文件

| 层 | 文件 |
|---|---|
| 事件协议 | `services/backend/app/schemas/agent_event.py` |
| 审批端点 | `services/backend/app/api/portal/workbench.py`（`decide_approval`） |
| 隧道下发 | `services/backend/app/services/tunnel/adapter.py`（`send_approval_decision`） |
| QwenPaw bridge | `bridges/qwenpaw/channel.py`（`_APPROVAL_PARAMS_MAX_CHARS`、`approval_level`） |
| 卡片 | `services/workbench/src/agentos/chat.tsx`（`ApprovalCard`） |
| 参数渲染 | `services/workbench/src/agentos/chat.approvalParams.tsx` |
| 问答表单 | `services/workbench/src/agentos/chat.askQuestion.tsx` |

## 审批档位

工作台的审批档位（`approval_level`：`off` / `smart` / `strict`）决定**哪些工具调用会走到这条链路**。平台经 `sanitize_approval_level` 校验后随每轮请求下发，由 bridge 映射为引擎自己的审批配置。QwenPaw bridge 把它写进 AgentRequest 的 `request_context.approval_level`。

档位是否生效取决于部署镜像里的 bridge 版本。bridge 打在引擎镜像里，镜像标签跟随上游引擎版本，bridge 改了标签不变。排查「选了档位不生效」时，先进容器核对实际的 bridge 代码，见[引擎镜像构建](../../artifacts/README.md)的常见问题一节。
