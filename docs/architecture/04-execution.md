# 04 会话、隧道与插件：追踪用户的一句话

[系列首页](README.md) · 上篇：[实例与算力](03-provisioning.md) · 下篇：[协作与能力模块](05-domains.md)

用户说“请分析资料并生成报告”之后，后端要先保存这句话，再把它交给员工，接收执行过程，最后保存回复和交付物信息。中间可能持续几分钟，期间还可能出现工具调用或需要用户审批的动作。

这条路径有两端：浏览器连接后端看进度；员工主动连接后端等待工作。员工这条双向连接叫“隧道”，使用 WebSocket。后端知道是哪名员工上线了，就能把相应任务发过去。

## 先看完整过程，再区分编号

![浏览器、后端、数据库与员工引擎之间的一轮聊天时序](diagram/chat-sequence@2x.png)

从上往下读。第 0 步通常在用户发消息前已经完成；第 4—6 步会在执行过程中不断重复。模型调用和工具执行发生在员工侧的工作过程中，这张图只画平台能观察到的消息往返。[查看 SVG 原图](diagram/chat-sequence.svg)。

先记住三个编号就够了：`session_id` 找到整段对话，`run_id` 找到其中的一轮执行，`event_id` 找到该轮中的一条进展。例如同一会话里先生成报告、再修改报告，可以产生不同的 run；一次生成报告又可能产生很多条工具、文本和完成事件。以下示例只用于解释编号关系，具体轮数取决于执行路径。

| 你想查什么 | 用什么定位 |
|---|---|
| 和分析员围绕报告聊过哪些内容 | 会话 `session_id`，以及关联消息的 `conversation_id` |
| “生成报告”这轮为什么停住 | 单轮执行 `run_id` |
| 已经读到第 20 条进展，之后发生了什么 | 在同一个 run 中用 `event_id` 接着读 |
| 是哪个员工、哪次隧道请求发来的回包 | `instance_id` 和回包的 `replyTo` |

## 绑定实例的一轮单聊

| 阶段 | 代码动作 | 可以追踪的标识 |
|---|---|---|
| 建立会话 | [workbench_service](../../services/backend/app/services/workbench_service.py) 的 `create_workbench_session` 建立会话及关联，后续读取检查访问范围。调度会话不必先绑定员工 | `session_id` 标识连续对话，`conversation_id` 关联消息，`instance_id` 标识员工 |
| 收到输入 | [chat](../../services/backend/app/api/portal/workbench.py) 接收 `POST /api/v1/workbench/sessions/{session_id}/chat`，处理附件，记录用户消息、更新预览并提交，再检查隧道；对刚部署的实例会短暂等连接 | 历史里已有输入，只能证明平台收到了，不能证明引擎已执行 |
| 派发 | [TunnelAdapter](../../services/backend/app/services/tunnel/adapter.py) 在实例认证后维护在线连接；`send_chat_request` 发送 `chat.request`，本轮的后续回包用 `replyTo` 找到等待方 | 路由用请求 ID；`traceId` 用于串联观察，不能拿它代替会话权限检查 |
| 回传 | [隧道协议](../../services/backend/app/services/tunnel/protocol.py) 区分文本增量、工具调用与结果、审批、完成和错误；keepalive 只是“仍在工作”，不是用户可见文本 | `AgentRun` 标识一次执行；[AgentEventEmitter](../../services/backend/app/services/agent_event_emitter.py) 分配本轮 `event_id`，缓冲部分高频事件并 flush |
| 展示、收尾与续读 | [RunStreamHub](../../services/backend/app/services/run_stream_hub.py) 将后台生成器与 HTTP 订阅者分离。正常路径经 service 保存回复；事件列表接口 `GET /api/v1/workbench/runs/{run_id}/events?since=…` 用于补读已持久化事件 | `(run_id, event_id)` 是[事件表](../../services/backend/app/models/agent_run_event.py)内的唯一组合，不是跨 run 的全局播放顺序 |

## 为什么关闭页面后任务还能继续

`spawn_pump` 创建后台任务，持续从员工那里接收事件；`RunStreamHub` 把这些事件送给浏览器。代码把这个持续接收的任务叫“泵”。浏览器只是订阅者，关闭页面会结束这次订阅，但不自动停止后台泵。用户回来后，可以读取已经保存的运行事件。

这里也有两个限制。第一，浏览器接收太慢时，hub 的内存队列会丢掉最旧的展示帧，以免无限占用内存；补读应依赖数据库中已提交的事件。第二，高频文本增量允许批量提交，因此进程突然退出时，尚未提交的尾部增量可能没有保存。实时看到一小段文字，不等于它已经持久保存。

| 发生了什么 | 哪一部分受影响 | 代码怎样处理 |
|---|---|---|
| 浏览器刷新或关闭 | 用户不再接收这条 SSE 流 | 后台泵仍可继续；回来后补读记录 |
| 员工与平台的网络断开 | 平台暂时收不到员工进展 | `TunnelAdapter` 有重连宽限和失去对应请求的流处理，结果要看是否恢复及是否超时 |
| 后端进程重启 | 原进程中的泵、连接和等待队列消失 | [启动收敛](../../services/backend/app/startup/run_reconcile.py) 为遗留执行写失败结果，提示重新发送 |
| 用户点击停止 | 明确要求终止某次执行 | 通过停止接口发出取消指令，需要查看该轮最终状态 |

审批也走明确的控制消息。员工报告“这一步需要批准”，平台显示审批项，用户的决定再传回员工。审批期间没有文字输出，可能是等待决定；排查时要看审批事件。

## 桥接代码究竟负责什么

不同员工引擎暴露的接口和事件格式不同。桥接插件负责接上这些接口，把平台请求交给引擎，并将引擎进展转换为平台认识的消息。读 bridge 可以了解连接与转换过程；判断引擎内部怎样思考、怎样运行沙箱，仍需要对应上游源码。

| 运行时 | 本仓库拥有的接入代码 | 审查边界 |
|---|---|---|
| OpenClaw | [channel-staffos](../../plugins/channel-staffos/src/channel.ts) 和 [tunnel-client](../../plugins/channel-staffos/src/tunnel-client.ts) 连接平台；[入口](../../plugins/channel-staffos/index.ts) 注册插件能力 | 插件源码是平台侧证据，不是 OpenClaw 内核源码 |
| Hermes | [plugin](../../bridges/hermes/src/hermes_staffos_bridge/plugin.py)、[hermes_channel](../../bridges/hermes/src/hermes_staffos_bridge/hermes_channel.py)、[client](../../bridges/hermes/src/hermes_staffos_bridge/client.py) 分开处理接入与通信 | [镜像构建](../../artifacts/hermes-image/Dockerfile) 安装 bridge；不能由此推定上游推理行为 |
| QwenPaw | [main](../../bridges/qwenpaw/main.py) 提供插件入口，[channel](../../bridges/qwenpaw/channel.py) 对接 channel，[tunnel_client](../../bridges/qwenpaw/tunnel_client.py) 区分聊天、学习、审批等帧 | 同一宿主的 agent 仍有各自的连接身份；平台发出审批决定不等于已经验证引擎执行结果 |
| DataAgent | [tunnelClient](../../bridges/dataagent/src/tunnelClient.ts) 对接平台，[eventMapper](../../bridges/dataagent/src/eventMapper.ts) 翻译事件，[backgroundTasks](../../bridges/dataagent/src/backgroundTasks.ts) 接后台任务 | 协议还支持 `chat.push.begin` 这类不是浏览器触发的新一轮；对应平台侧 [pushed_run_service](../../services/backend/app/services/pushed_run_service.py) |

渠道插件解决的是“从哪里收消息、往哪里回消息”。[钉钉](../../plugins/channel-dingtalk/src/stream.ts) 使用 Stream 消息入口，发消息另有 [send](../../plugins/channel-dingtalk/src/send.ts)；[学习频道](../../plugins/channel-learning/src/channel.ts) 对接学习任务；[企业微信目录](../../plugins/channel-wecom-official/package.json) 在当前检出仅提供包描述。这些接入方式要与执行任务的引擎区分开。

[security-layer](../../plugins/security-layer/index.ts) 则接在工具执行过程旁边，平台侧由 [安全流水线](../../services/backend/app/services/security/pipeline.py) 按优先级运行执行前和执行后的检查。显式拒绝与插件自身报错是不同路径：源码存在记录插件异常后继续处理的逻辑。测试时需要验证具体策略下的拦截结果。

**如何验证改动：** 改帧字段，同时核对后端枚举、所有使用该帧的桥、事件转换和前端消费。优先阅读 [隧道重连](../../services/backend/tests/test_tunnel_reconnect_streams.py)、[主动上报](../../services/backend/tests/test_tunnel_pushed_run.py)、[流心跳](../../services/backend/tests/test_chat_stream_heartbeat.py) 的用例；真实引擎仍需单独验收。
