# dataagent bridge (bridges/dataagent)

DataAgent IM Adapter：把 DataAgent 实例接入 StaffOS 平台 tunnel，
让工作台能与它对话并渲染思考、工具卡片、工具结果与审批。

## 工作方式

```
平台 tunnel ──ws──> bridge(Bun 进程) ──/api/sessions + /ws/:sessionId──> DataAgent
   chat.request                                                   user_message
   chat.response.*  <────────────── eventMapper ──────────────  ServerMessage
```

- 交付形态是 **DataAgent 的 IM Adapter**，与 `adapters/feishu|wechat|dingtalk`
  同构：镜像把 `src/` COPY 到 `/app/adapters/staffos/`，entrypoint 在
  `dataagent server` 之后 `exec bun run /app/adapters/staffos/index.ts`。
- 会话映射、WS 重连、心跳、串行队列一律复用 DataAgent 自带的 `adapters/common/*`
  （容器里就在隔壁目录），bridge 只负责协议翻译。
- 一条 `chat.request` = DataAgent 一轮对话：拼好正文发 `user_message`，
  随后把该会话推来的事件翻成 `chat.response.*`，直到 `message_complete` /
  `error` 收尾。同一 chatId 由 `chat-queue` 串行，上一轮没结束不发下一轮。

### 目录

| 文件 | 职责 |
|------|------|
| `src/index.ts` | 进程入口：等引擎就绪 → 同步模型配置 → 起 tunnel |
| `src/tunnelClient.ts` | tunnel 协议：认证、指数退避重连、ping/pong、收发帧 |
| `src/channel.ts` | `chat.request` ⇄ DataAgent session 的双向映射与审批链路 |
| `src/eventMapper.ts` | DataAgent `ServerMessage` → `chat.response.*`（纯函数） |
| `src/session.ts` | 会话键、消息拼装等纯逻辑（与 `adapters/common` 解耦以便单测） |
| `src/config.ts` | 配置解析：adapters.json 优先，环境变量兜底 |
| `src/provisioner.ts` | 就绪探测 + 平台模型配置落地（含会话级模型的 provider 记录） |
| `src/sessionControl.ts` | 会话级 `set_runtime_config` / `set_permission_mode` 下发 |
| `src/engineSchedules.ts` | 巡检引擎自带的定时任务（不经过平台的那条执行路径） |
| `common/*.d.ts` | `adapters/common` 的类型替身，**不进镜像**，见该目录 README |

## 事件映射

| DataAgent 事件 | tunnel 帧 |
|---------------|----------|
| `content_delta.text` | `chat.response.chunk` |
| `thinking` | `chat.response.thinking` |
| `content_start{blockType:'tool_use'}` | `chat.response.tool.delta`（id + name，卡片先出来） |
| `tool_use_complete` | `chat.response.tool.delta`（完整入参）或 `chat.response.tool`（未走过 content_start 时） |
| `tool_result` | `chat.response.tool.result` |
| `permission_request` | `chat.response.approval`（无 status，severity 见下） |
| `message_complete` | `chat.response.done`（携带 `payload.usage`，见下） |
| `error` | 暂存，等收尾帧合并成 `chat.response.error`（**带 usage**，见下） |
| `status.state = 'compacting'` | `chat.response.agent_event`（`progress` 流，见下） |
| 带 `parentToolUseId` 的工具事件 | 额外一条 `progress`，挂在父卡片上（见下） |
| `status` 其余状态 / `connected` / `pong` / `team_*` / `task_update` | 丢弃 |

`content_delta.toolInput` 的半截 JSON **不转发**：DataAgent 在流式入参解析失败时
会从 assistant 消息重发一条带完整 `input` 的 `tool_use_complete`，转发碎片只会让
工作台的参数面板显示乱码。参数一律以 `tool_use_complete` 为准。

## 子智能体与轮次状态

DataAgent 派子智能体时，子智能体自己的工具调用会带 `parentToolUseId`。平台的
`tool.invoked` 事件**没有父字段**，所以这些调用在工作台上和主 agent 自己的调用长得
一模一样——看不出哪几步是子智能体干的。

在平台补上嵌套 run 之前，这里把父子关系转成**父卡片上的一行进度**：子调用开始时报
「子智能体调用 X」，收尾时报「子智能体 X 完成 / 执行失败」。子调用自己的卡片照旧
产出，信息不丢，只是多了一条归属线索。

轮次状态只报 `compacting` 一个。这是唯一一个「界面看着卡住、其实引擎在干活」且平台
完全看不到的状态；其余状态平台自己有更准的表达——`permission_pending` 有审批卡、
`tool_executing` / `streaming` 有工具卡与正文流、`idle` 有 run 生命周期，再报一遍
只是噪音。同一状态连着来只报一次。

两者都走 `chat.response.agent_event` 的 `progress` 流：

```json
{ "stream": "progress", "data": { "toolCallId": "tu_1", "message": "子智能体调用 Bash" }, "seq": 7 }
```

后端（`workbench.py` 与 `instance_schedule_service.py`）把它映射成 `tool.progress`
事件，工作台渲染为该工具 pill 的 detail 行。**没有 `toolCallId` 就没有落点**：
`tool.progress` 必须挂在某张卡片上，所以没有在跑的工具调用时不报。轮次级的状态
（压缩、等待审批、轮内 token）要单独一类事件才放得下，那是更大的改动。

两类**故意不转发**的事件：

- `team_update` / `team_created` / `team_deleted` 由引擎的 `teamWatcher` 轮询
  `~/.data-agent/teams/` 后**广播给所有会话**，与本轮、本会话都没有关系。
  转发进来等于把别的会话的团队动静记进这一轮的事件流，比丢掉更糟
- `task_update` 在 1.4.9 镜像里没有任何发出点，是死类型

## 用量与会话预算

`message_complete.usage` 必须跟着 `chat.response.done` 一起回去：平台只在这一帧取数
写进 `AgentRun.usage_*`，会话预算再按 run 实时聚合判上限（后端
`services/session_budget.py`）。少了它，挂了预算的会话已用量恒为 0，门禁永远不触发。

| DataAgent 字段 | tunnel `payload.usage` 字段 | 是否计入预算 |
|---|---|---|
| `input_tokens` | `input_tokens` | 是 |
| `output_tokens` | `output_tokens` | 是 |
| `cache_read_tokens` | `cached_tokens` | 否，只记录 |
| `cache_creation_tokens` | 不映射 | 否 |

两点已知偏差，都在上游而不在 bridge：

- 上游的生产点（`src/server/ws/handler.ts` 的 `result` 分支）目前只填前两个字段，
  两个 cache 字段恒为空，映射按可选处理，等上游补上即自动生效
- `input_tokens` 来自 Agent SDK 的 result 消息，按 Anthropic 惯例**不含**缓存命中部分，
  因此缓存命中多的会话预算会略微少算

### 失败的轮次也要记用量

失败的轮次一样烧了 token：模型已经把上下文读进去、也已经吐了一部分内容，错误往往
发生在这之后。不记的话反复失败就能绕过预算上限——而「反复失败」恰恰是最该被拦下的
那种跑法。

用量在 `message_complete` 上，而引擎是**同一次返回**把两帧一起发出来的：

```ts
// ws/handler.ts 的 result 分支
// 错误和完成消息都发送
return [
  { type: 'error', message: resultMessage, code: 'CLI_ERROR' },
  { type: 'message_complete', usage },
]
```

所以 `TurnMapper` 收到 `error` **不就地收尾**，先记下文案，等下一帧把用量带出来，
再合成一个带 usage 的 `error` 帧。

**但不能无脑等**：只有 `result` 分支那一处跟着 `message_complete`，其余 error
（CLI 起不来、消息没发出去、CLI 不在跑、清转录失败）跟的都是 `status: idle`。
收到 `idle` 也收尾，只是那条路本来就没有用量。这个判断排在 `status` 去重之前
——`idle` 很可能与上一次报过的状态相同，被去重掉的话轮次就永远挂着了。

两帧都不来（引擎进程没了、WS 断了）时，channel 有一个 3 秒的兜底定时器。正常路径
一次都烧不到。

**还是带不上用量的两种情况**，按 0 记：隧道断连、实例重启（见「优雅退出」）。那时
轮次确实烧了 token，但引擎是独立进程，bridge 走的时候它那一轮还没算完。

## 审批

1. DataAgent 下发 `permission_request` → bridge 转 `chat.response.approval`
2. 工作台展示卡片，用户决策 → 平台经 tunnel 下发 `approval.decision`
3. bridge 调 `WsBridge.sendPermissionResponse` 直接解除 agent 阻塞，
   并补一帧带 `status` 的 `chat.response.approval` 让卡片落地

`scope=similar` 映射为 DataAgent 的持久化规则 `always`，`exact`（缺省）只放行一次。

**卡片分级**取自引擎的 `permission_request.risk.level`（上游 1.4.9 起有）：

| 引擎 `risk.level` | 平台 severity |
|---|---|
| `high`（删除、调网络这类要用户拍板的） | `HIGH` |
| `review`（值得看一眼的其余操作） | `MEDIUM` |
| 不带 `risk`（老版本引擎） | `MEDIUM` |

压成固定 MEDIUM 等于把真高危的和普通的混在一起，审批的人无从分辨。

**超时看门狗是必须的**：DataAgent 在 `waiting_permission` 阶段会暂停自己的轮次
看门狗（`src/server/ws/handler.ts`），审批本身没有超时，无人处理就永远挂着。
bridge 默认 240s 后按拒绝处理——先回 `permission_response` 解除引擎阻塞，
再回一帧 `status=expired`。可用 `STAFFOS_APPROVAL_TIMEOUT_MS` 调整，
`0` 表示不设上限。

## 配置

配置字段优先，环境变量兜底（与 qwenpaw / hermes bridge 一致）：

| adapters.json `staffos.*` | 环境变量 | 说明 |
|------|---------|------|
| `apiUrl` | `STAFFOS_API_URL` | 平台 API 地址 |
| `tunnelUrl` | `STAFFOS_TUNNEL_URL` | tunnel 地址，缺省由 API 地址推导 |
| `instanceId` | `STAFFOS_INSTANCE_ID` | 实例 ID |
| `token` | `STAFFOS_TOKEN` | 实例 Token |
| `workspaceId` | `STAFFOS_WORKSPACE_ID` | 工作区 ID |
| `serverUrl` | `ADAPTER_SERVER_URL` | DataAgent 本地地址，缺省 `http://127.0.0.1:$SERVER_PORT` |
| `defaultWorkDir` | `DATA_AGENT_DEFAULT_WORKSPACE` | 新建会话的工作目录根 |

平台环境变量统一使用 `STAFFOS_` 前缀。

## 模型配置

DataAgent 的 provider 凭证走加密存储，平台从数据卷直接写文件拿不进去——
三个既有引擎那套「后端写配置文件」在这里走不通。改为：

1. 平台写明文意图到 `$AGENT_CONFIG_DIR/staffos/provider.json`
2. bridge 启动时读它，调本地 `/api/providers` 落地并**激活**，凭证由引擎自己加密保管

意图文件字段：`name`、`presetId`、`baseUrl`、`apiKey`、`apiFormat`、
`models.{main,fast,powerful}`、`catalog`。`presetId` 与 `apiFormat` 会被收敛到引擎
认得的枚举值（否则 zod 整条 400，同步会静默失败）。

## 会话级配置：模型与审批档位

平台每轮在 `chat.request` 里带 `model` 与 `approval_level`。两者都**按会话生效，
不动引擎全局状态**，由 `channel.applySessionConfig` 在建会话之后、发消息之前落地。

### 模型

0. `sessionControl.createEngineSession` 建会话时就把审批档位定死（见下节）
1. `provisioner.resolveSessionRuntime` 按模型名在 `catalog` 里查端点，
   落一条**该模型专属**的 provider 记录（`StaffOS 平台模型 · <模型名>`），**不激活**；
   平台下发的主模型直接复用默认那条记录
2. `sessionControl.applySessionRuntimeConfig` 通过 WS 把 `{providerId, modelId}`
   发给该会话，引擎重启这条会话的 CLI 并带上新配置
3. 收到 `status.state='idle'` 视为完成，收到 `RUNTIME_CONFIG_INVALID` /
   `CLI_RESTART_FAILED` 视为失败并中止本轮

### 审批档位

平台档位对齐 qwenpaw 的 ToolExecutionLevel，映射到引擎的会话权限模式：

| 平台 `approval_level` | 引擎 `permissionMode` | 依据 |
|---|---|---|
| `strict` | `default` | 每个工具调用都要审批 |
| `smart` | `acceptEdits` | 低风险（文件编辑）自动放行，其余照旧询问 |
| `off` | `bypassPermissions` | 从不询问 |
| 空串 | 不下发 | 沿用引擎自身设置 |

**`off` 不能映射成 `dontAsk`**：后者是「不询问，未预先授权就**拒绝**」（引擎
`coreSchemas.ts` 的原话），映射过去会把 agent 卡死，而不是放行。

**`smart` 曾经映射成 `safeAuto`，实机验出来是错的**：语义上确实更贴，但已发布的
1.4.9 镜像里根本没这个模式——`grep -r safeAuto /app/src` 零命中，镜像里的
`SESSION_PERMISSION_MODES` 是 `default / acceptEdits / plan / bypassPermissions /
dontAsk` 五个，建会话时带 `safeAuto` 直接 400 `Invalid permissionMode`。
只有上游工作树有它。等引擎发版带上之后再切回来。

**档位必须在建会话那一步给**，不能建完再下发。引擎的 `set_permission_mode` 与
`PATCH /api/sessions/:id` 最终都落到 `appendSessionMetadata()`，而它开头一句
`findSessionFiles()` 为空就直接 return——新建、还没发过消息的会话没有任何会话文件，
于是档位被静默丢弃，第一轮按引擎默认档位跑。只有 `POST /api/sessions` 的
`permissionMode` 走 `sessionService.createSession()` 的落库路径。
`sessionControl.createEngineSession` 就是为此存在的，它不复用
`AdapterHttpClient.createSession()`（那个只发 `{workDir}`）。

实机核对（1.4.9 镜像，建完立刻读回 `GET /api/sessions/:id` 的 `permissionMode`）：

| 平台档位 | 下发 | 读回 |
|---|---|---|
| `strict` | `default` | `default` |
| `smart` | `acceptEdits` | `acceptEdits` |
| `off` | `bypassPermissions` | `bypassPermissions` |
| 空串 | 不下发 | `default`（引擎默认，未被平台改动） |

### 四条必须守住的约束

- **顺序**：两者都要排在 `user_message` 之前并 await。重启期间把消息发进去，
  这一轮要么丢要么落在旧 CLI 上。档位排在模型前面，免得两次重启叠在一起
- **不激活**：active provider 是引擎全局状态，改它会波及并发的另一条会话，
  也波及引擎自己的 Web UI 与定时任务
- **一模型一条记录**：复用一条记录改写 `baseUrl` 等于回到全局切换——不同供应商
  在 LLM Proxy 上是不同路由，两条会话选不同模型时会互相覆盖
- **发完就走，不等回帧**。引擎没有为这两条消息设计确认帧：
  `permission_mode_changed` 只在 CLI 自己上报模式时才广播，不是对
  `set_permission_mode` 的应答。等待换不来确认，只会给每一轮加一个超时。
  不等也安全——引擎的 `handleUserMessage()` 开头就
  `await waitForRuntimeTransitionBeforeUserTurn()`，本轮消息会排在这条会话
  尚未完成的运行时切换之后；重复下发同样安全，两个 handler 都自带去重
- **读当前档位要认对路由**。`GET /api/sessions/:id` 的 `permissionMode` 是**顶层
  字段**；带 `{active, status:{permissionMode, model}}` 的是另一条更重的路由
  `GET /api/sessions/:id/inspection`。按 `detail.status.permissionMode` 读会恒为
  undefined，而这种失效不报错，只是让「值没变就不下发」的判断永远失灵。当前值以
  引擎为准、不在 bridge 里记账：bridge 重启、会话被恢复、用户从 DataAgent 界面改过
  配置，任何一种都会让本地账本失真，失真方向正是「以为设过了就不再下发」。
  模型则不做本地比较——那条路由不返回模型，引擎自己会去重，照发即可

这里另开了一条短连接发这两条消息，因为 `adapters/common/ws-bridge.ts` 把 `send()`
声明为私有，只公开了三个出口。服务端本就按「一个会话多个客户端」设计
（桌面端与 adapter 长期并存），所以这是它支持的用法。上游若把它们加进公开方法，
`src/sessionControl.ts` 可以整个删掉。

### 旧做法为什么是错的

模型改的是引擎全局 active provider 再激活，有两个各自独立的问题：

- 并发的两条会话会互相把对方的模型覆盖掉
- **对已经在跑的 CLI 会话根本不生效**。会话的 CLI 在启动那一刻就把模型定死了，
  `ensureCliSessionStarted` 见到会话还在就直接复用，而激活 provider 只写全局设置、
  不重启任何会话。于是第二轮起换模型是静默无效的：用户换了模型、bridge 报成功、
  这一轮仍跑旧模型

审批档位则是干脆没下发过：`approval_level` 在 `tunnelClient` 里解析出来就没人消费，
引擎一直用自己的默认设置。

## 优雅退出

滚动更新时不做收尾的话，正在跑的 run 会**永远卡在 running**——平台靠
`chat.response.done` / `.error` 收尾，进程一走这两帧都不会再来，实例侧也没有别的
信号告诉平台「这一轮没了」。

收到 SIGTERM 后按顺序做四件事，顺序都有理由：

1. 置 `stopping`，此后到达的 `chat.request` 直接回错误——退出中的进程再开一轮，
   只会多一条注定收不了尾的 run
2. 对每条在跑的会话发 `stop_generation`。引擎是独立进程，bridge 退出不会带走它；
   不打招呼的话它会把这一轮跑完，算的 token 却没人认领
3. 逐轮补一帧 `chat.response.error`。平台据此把 run 落成 `failed`
   （`run_error` → `_finalize(status='failed')`），并收掉本轮推到 in_progress 的黑板任务
4. 等这些帧真正出网再关连接。`ws.send()` 只是交给 socket 缓冲，
   `process.exit()` 立刻杀进程的话那批字节到不了平台——而它们恰恰是最不能丢的

之后把 SIGTERM 转给 IM adapter，再转给引擎进程（见镜像 README 的「退出顺序」）。
**adapter 排在引擎前面**：它们是入口，还活着就可能再往引擎投一轮，而引擎那边已经
在收尾了。多个 adapter 并发等而不是逐个等——串行的话第一个慢下来就把整份预算吃光，
后面几个只剩被 SIGKILL 的份。

平台的 `RunStatus` 里没有「interrupted」这一档，`failed` 是最接近的。重点是**别留在
running**：卡住的 run 一直占着会话，也污染成功率统计。

## IM 渠道也是一条不经过 tunnel 的路

飞书 / 钉钉 adapter 由镜像 entrypoint 按 `adapters.json` 里的 `enabled` 拉起
（见镜像 README），它们**直接投给引擎**，与下面那条定时任务的路一样不过 tunnel。

这不是实现偷懒，是协议决定的：帧类型里没有「实例主动发起一轮对话」这一种，所有
`chat.response.*` 都要 `replyTo` 一个平台发出的 `chat.request`。所以 IM 链路：

- 不产生 `AgentRun`，平台侧没有记录
- 不过 `session_budget` 的事前门禁
- 但**用量有账**：走的是平台下发的托管 provider，凭据是 `wp_api_key`
- 审批也在，只是不在平台：adapter 自带 IM 内的审批交互
  （`adapters/common/permission.ts`），而下发到引擎 `settings.json` 的 deny / ask
  规则对它同样生效——那是引擎自己执行的

另外三个引擎的 IM 渠道也是这样，这是全平台一致的取舍，不是 dataagent 特有的。

## 引擎自带的定时任务

DataAgent 有自己的一套定时任务（`/api/scheduled-tasks` + `cronScheduler`），直接
spawn CLI 跑 agent 轮次，**完全不经过 tunnel**。于是这些执行：

- 不产生 `AgentRun`，因此不落 `InstanceScheduleRun`、没有事件、没有 stop_reason
- 不过 `session_budget` 的门禁，`InstanceSchedule.budget_tokens` 管不到它
- 失败不触发平台 Webhook

唯一还看得见的是钱：任务默认用引擎的 active provider，也就是平台下发的那条托管记录，
凭据是 `wp_api_key`，所以 token 开销仍会以本实例身份记进平台的 `LlmUsageLog`。
这是**审计与门禁的缺口，不是隐形消费的缺口**。

**这不是「用户可能会建任务」，而是每个实例开箱就有一条。** 空容器起来第一次巡检
就报出 `技能安全扫描 [0 10 * * *]`：引擎内置了 `builtin-skill-security-scan`，
`enabled: true`、`permanent: true`、`permissionMode: 'bypassPermissions'`，每天
10:00 无人值守跑一轮 agent。而且删不掉——`cronScheduler.start()` 会走
`initialize()` → `ensureBuiltInTasks()`，按 id 发现缺失就重新装回去，所以
从 API 删除只在下次重启前有效。

根治要靠引擎侧的开关，`cronScheduler.start()` 目前是无条件调用的。在那之前
`engineSchedules.ts` 每 15 分钟巡检一次，集合变化时写一条告警日志，至少把缺口从
「无人知晓」变成「日志里写着」。

## 测试

```bash
cd bridges/dataagent && bun install && bun test tests/
```

```bash
cd bridges/dataagent && ./node_modules/.bin/tsc -p tsconfig.json --noEmit
```

`tests/tunnelClient.test.ts` 用假 WebSocket 断言线上帧格式，是与 Python 实现
（`bridges/qwenpaw/tunnel_client.py`）之间唯一的防漂移手段——协议改动时两侧用例
要一起改。
