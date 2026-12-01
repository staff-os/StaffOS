/**
 * StaffOS tunnel WebSocket 客户端（DataAgent bridge）。
 *
 * 与 `bridges/qwenpaw/tunnel_client.py`、`bridges/hermes/.../client.py`、
 * `plugins/channel-staffos/src/tunnel-client.ts` 同协议：认证握手、指数退避
 * 重连、ping/pong 保活，接 `chat.request` / `learning.task` /
 * `approval.decision`，回 `chat.response.*` 帧。
 *
 * 常量与 Python 实现逐条对齐（RECONNECT_BASE 1s / MAX 30s、PONG_TIMEOUT 45s、
 * PING_CHECK 15s），改动时两侧一起改。
 */

export const RECONNECT_BASE_MS = 1_000
export const RECONNECT_MAX_MS = 30_000
export const PONG_TIMEOUT_MS = 45_000
export const PING_CHECK_INTERVAL_MS = 15_000

/** 未连接时缓冲的出站帧上限，防止长时间断连把内存吃光。 */
const SEND_BUFFER_MAX = 64

/**
 * 断连期间宁可撑破 `SEND_BUFFER_MAX` 也不能丢的控制帧。
 *
 * thinking / chunk 这类帧丢了只是过程少几行，这三类丢了整轮就没法收场：
 * approval 丢了审批卡永远不出现在工作台，用户无从决策，只能干等 channel 的
 * `APPROVAL_TIMEOUT_MS` 到点按拒绝；done / error 丢了平台侧的 run 停在
 * running 再也不结束。2026-09-09 线上就是断连的 90 秒里 thinking 灌满 64 格，
 * 把紧随其后的 approval 挤掉，会话直接卡死。
 *
 * 不设上限是安全的：引擎在 waiting_permission 期间是阻塞的，不会继续产新的
 * 工具调用，控制帧的数量天然被"活跃轮次数 x 少量"框住。
 */
const CONTROL_FRAME_TYPES = new Set([
  'chat.response.approval',
  'chat.response.done',
  'chat.response.error',
  // 自发轮次的报备帧。丢了它平台就不会为这个 pushId 建路由，整轮的帧全成孤儿。
  'chat.push.begin',
])

export type TunnelMessage = {
  id: string
  type: string
  replyTo?: string
  traceId?: string
  payload: Record<string, unknown>
  ts: number
}

/** tunnel 下发的一次对话请求，字段名沿用 payload 里的 snake_case。 */
export type ChatRequest = {
  requestId: string
  traceId: string
  messages: Array<Record<string, unknown>>
  workspaceId: string
  noReply: boolean
  /** 平台侧会话 id：让同一 workspace 的不同对话落到各自的 DataAgent session。 */
  sessionKey: string
  /**
   * 本轮的工具审批档位（strict / smart / off），空串表示沿用引擎自身默认。
   *
   * 映射为 DataAgent 的会话权限模式后按会话下发，见 `sessionControl.mapApprovalLevel`。
   */
  approvalLevel: string
  /**
   * 本轮要用的模型，空串表示沿用引擎当前 active provider 的主模型。
   *
   * DataAgent 的 session API 不收模型参数，换模型走 WS 的 `set_runtime_config`
   * （见 sessionControl.ts），承载它的 provider 记录由 provisioner.ts 按模型各建一条。
   * 配置变化会重启该会话的 CLI，所以这个值必须在**发消息之前**落地。
   */
  model: string
  /**
   * 本轮的思考强度（low / medium / high / max），空串表示沿用引擎自身默认。
   *
   * 与 `model` 一起走同一条 `set_runtime_config`。引擎那边把
   * providerId / modelId / effort 三者一起比对去重（`handleSetRuntimeConfig`），
   * 同值不会白白重启一次 CLI，所以每轮都带上是安全的。
   */
  effort: string
}

export type ApprovalDecisionPayload = {
  request_id?: string
  decision?: string
  scope?: string
  [key: string]: unknown
}

export type TunnelCallbacks = {
  onAuthOk?: () => void
  onAuthError?: (reason: string) => void
  onClose?: (code: number, reason: string) => void
  onReconnecting?: (attempt: number) => void
}

export type TunnelHandlers = {
  onChatRequest?: (req: ChatRequest) => void | Promise<void>
  onChatCancel?: (requestId: string) => void | Promise<void>
  onLearningTask?: (payload: Record<string, unknown>) => void | Promise<void>
  onApprovalDecision?: (payload: ApprovalDecisionPayload) => void | Promise<void>
}

export type TunnelClientOptions = TunnelHandlers & {
  url: string
  instanceId: string
  token: string
  callbacks?: TunnelCallbacks
}

/** `http(s)://host/api/v1` → `ws(s)://host/api/v1/tunnel/connect`。 */
export function deriveTunnelUrl(apiUrl: string): string {
  const base = apiUrl
    .replace(/^https:\/\//, 'wss://')
    .replace(/^http:\/\//, 'ws://')
    .replace(/\/+$/, '')
  return `${base}/tunnel/connect`
}

/** 等发送缓冲清空时的轮询间隔。 */
const DRAIN_POLL_MS = 20

export class TunnelClient {
  private ws: WebSocket | null = null
  private reconnectAttempt = 0
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null
  private pingCheckTimer: ReturnType<typeof setInterval> | null = null
  private lastPong = Date.now()
  private closed = false
  private sendBuffer: TunnelMessage[] = []
  /** `chat.response.agent_event` 的序号，见 sendAgentEvent。 */
  private agentEventSeq = 0
  private handlers: TunnelHandlers

  constructor(private readonly options: TunnelClientOptions) {
    this.handlers = {
      onChatRequest: options.onChatRequest,
      onChatCancel: options.onChatCancel,
      onLearningTask: options.onLearningTask,
      onApprovalDecision: options.onApprovalDecision,
    }
  }

  /**
   * 装配回调。channel 需要在构造时拿到 client（发帧），client 又要在收帧时回调
   * channel，两者互相依赖——先建 client、再建 channel、最后回填回调，避免
   * 构造顺序打结。必须在 start() 之前调完。
   */
  setHandlers(handlers: TunnelHandlers): void {
    this.handlers = { ...this.handlers, ...handlers }
  }

  get instanceId(): string {
    return this.options.instanceId
  }

  get connected(): boolean {
    return this.ws?.readyState === WebSocket.OPEN
  }

  /** 配置齐全才连；缺项只告警不抛，让宿主进程继续跑（对齐 Python 实现）。 */
  start(): boolean {
    const { url, instanceId, token } = this.options
    if (!url || !instanceId || !token) {
      console.warn(
        '[tunnel] 配置不全，不建立连接 — url=%s instanceId=%s token=%s',
        url ? 'set' : 'MISSING',
        instanceId ? 'set' : 'MISSING',
        token ? 'set' : 'MISSING',
      )
      return false
    }
    console.log('[tunnel] 连接 %s (instance=%s)', url, instanceId)
    this.connect()
    return true
  }

  close(): void {
    this.closed = true
    this.clearTimers()
    if (this.ws) {
      try {
        this.ws.close(1000, 'client_shutdown')
      } catch {
        /* 关闭失败无所谓，进程即将退出 */
      }
      this.ws = null
    }
  }

  /**
   * 等在途帧真正出网，再关连接。给优雅退出用。
   *
   * `ws.send()` 只是把数据交给 socket 的发送缓冲，`process.exit()` 立刻杀进程的话
   * 那批字节永远到不了平台——退出时补发的那几条 `chat.response.error` 恰恰是最不能
   * 丢的（丢了 run 就卡在 running）。所以先等 `bufferedAmount` 归零。
   *
   * 连接已经不在（重连中、从未连上）时直接返回：这时候帧都在 `sendBuffer` 里，
   * 等下去也没有出口。
   */
  async drainAndClose(timeoutMs: number): Promise<void> {
    this.closed = true
    this.clearTimers()
    const ws = this.ws
    if (!ws || ws.readyState !== WebSocket.OPEN) {
      this.close()
      return
    }

    const deadline = Date.now() + timeoutMs
    while (Date.now() < deadline) {
      // bufferedAmount 是 WebSocket 标准属性；实现里没有就没法判断，直接走人。
      const buffered = (ws as { bufferedAmount?: number }).bufferedAmount
      if (typeof buffered !== 'number' || buffered === 0) break
      await new Promise((r) => setTimeout(r, DRAIN_POLL_MS))
    }

    await new Promise<void>((resolve) => {
      const done = () => resolve()
      const timer = setTimeout(done, Math.max(0, deadline - Date.now()))
      ws.addEventListener('close', () => {
        clearTimeout(timer)
        done()
      })
      try {
        ws.close(1000, 'client_shutdown')
      } catch {
        clearTimeout(timer)
        done()
      }
    })
    this.ws = null
  }

  // ── 出站帧 ────────────────────────────────────────────────

  sendChunk(replyTo: string, traceId: string, content: string): void {
    this.send('chat.response.chunk', replyTo, traceId, { content })
  }

  sendThinking(replyTo: string, traceId: string, content: string): void {
    this.send('chat.response.thinking', replyTo, traceId, { content })
  }

  sendTool(
    replyTo: string,
    traceId: string,
    args: { callId: string; name: string; arguments: string },
  ): void {
    this.send('chat.response.tool', replyTo, traceId, {
      call_id: args.callId,
      name: args.name,
      arguments: args.arguments,
    })
  }

  sendToolDelta(
    replyTo: string,
    traceId: string,
    args: { index: number; callId?: string; name?: string; argumentsDelta?: string },
  ): void {
    const payload: Record<string, unknown> = { index: args.index }
    if (args.callId) payload.id = args.callId
    if (args.name) payload.name = args.name
    if (args.argumentsDelta) payload.arguments_delta = args.argumentsDelta
    this.send('chat.response.tool.delta', replyTo, traceId, payload)
  }

  sendToolResult(
    replyTo: string,
    traceId: string,
    args: {
      callId: string
      ok?: boolean
      result?: string
      error?: string
      latencyMs?: number
    },
  ): void {
    const payload: Record<string, unknown> = {
      call_id: args.callId,
      ok: args.ok ?? true,
      latency_ms: args.latencyMs ?? 0,
    }
    if (args.result) payload.result = args.result
    if (args.error) payload.error = args.error
    this.send('chat.response.tool.result', replyTo, traceId, payload)
  }

  /** 无 status 表示新的待审批请求，有 status 表示审批已有结论。 */
  sendApproval(replyTo: string, traceId: string, payload: Record<string, unknown>): void {
    this.send('chat.response.approval', replyTo, traceId, payload)
  }

  /**
   * 直通帧：`payload = {stream, data, seq}`，后端按 `stream` 分发
   * （见 `app/api/portal/workbench.py` 与 `instance_schedule_service.py`）。
   *
   * `seq` 全进程单调递增，只用来给同一轮内的事件排序，后端不做连续性校验。
   */
  sendAgentEvent(
    replyTo: string,
    traceId: string,
    stream: string,
    data: Record<string, unknown>,
  ): void {
    this.send('chat.response.agent_event', replyTo, traceId, {
      stream,
      data,
      seq: ++this.agentEventSeq,
    })
  }

  sendDone(replyTo: string, traceId: string, payload: Record<string, unknown> = {}): void {
    this.send('chat.response.done', replyTo, traceId, payload)
  }

  /**
   * 「这一轮还活着，只是当前这步很久不出声」。
   *
   * 平台对一条 chat 流有静默上限（`CHAT_STREAM_IDLE_TIMEOUT_S`，600s），撞上就放弃
   * 这一轮。而工具执行期间引擎一帧都不发——一次评测跑四十分钟，中间是纯静默，于是
   * 干得好好的轮次被判死。平台侧收到这一帧只做一件事：把静默计时清零，不产出任何
   * 事件（见 `AsyncChatStream.__anext__` 就地吞掉）。
   *
   * 不进 CONTROL_FRAME_TYPES：缓冲满了它就该被丢，下一个周期再发一帧即可，为它挤掉
   * 一帧真内容是本末倒置。
   */
  sendKeepalive(replyTo: string, traceId: string): void {
    this.send('chat.response.keepalive', replyTo, traceId, {})
  }

  /**
   * 报备一轮引擎自发的对话（后台任务跑完后的自动汇报）。
   *
   * 这是唯一一条**由实例发起**的 chat 帧，所以它没有 `replyTo`：这一轮压根不是在回
   * 平台的哪个请求。`push_id` 由 bridge 现造，平台据此建 run 并把它注册进路由表，
   * 之后本轮的每一帧都照常带 `replyTo = push_id` 回来——除了这一帧，两侧的收发路径
   * 与普通轮次完全一致。
   *
   * 必须在本轮任何内容帧之前发出（同一条 WebSocket 保序，发出即先到）。
   */
  sendPushBegin(pushId: string, traceId: string, payload: Record<string, unknown>): void {
    this.sendRaw({
      id: crypto.randomUUID(),
      type: 'chat.push.begin',
      traceId,
      payload: { ...payload, push_id: pushId },
      ts: Date.now(),
    })
  }

  /**
   * 失败收尾。*payload* 用来带本轮已知的用量。
   *
   * 后端的 `run_error` 与 `done` 同一个取数口径：失败的轮次一样烧了 token，
   * 不带上的话反复失败就能绕过预算上限。拿不到用量时不传即可（隧道断连、
   * 实例重启这类收尾本来就没有用量可带）。
   */
  sendError(
    replyTo: string, traceId: string, error: string,
    payload: Record<string, unknown> = {},
  ): void {
    this.send('chat.response.error', replyTo, traceId, { ...payload, error })
  }

  // ── 内部实现 ──────────────────────────────────────────────

  private send(
    type: string,
    replyTo: string,
    traceId: string,
    payload: Record<string, unknown>,
  ): void {
    this.sendRaw({
      id: crypto.randomUUID(),
      type,
      replyTo,
      traceId,
      payload,
      ts: Date.now(),
    })
  }

  private sendRaw(msg: TunnelMessage): void {
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) {
      // auth 帧不缓冲：重连后会重新发一条新的，缓冲旧的只会造成重复认证。
      if (msg.type === 'auth') return
      if (this.sendBuffer.length >= SEND_BUFFER_MAX && !this.makeRoomFor(msg)) return
      this.sendBuffer.push(msg)
      return
    }
    const data: Record<string, unknown> = {
      id: msg.id,
      type: msg.type,
      payload: msg.payload,
      ts: msg.ts,
    }
    if (msg.replyTo) data.replyTo = msg.replyTo
    if (msg.traceId) data.traceId = msg.traceId
    try {
      this.ws.send(JSON.stringify(data))
    } catch (err) {
      console.warn('[tunnel] 发送失败 type=%s: %s', msg.type, err)
    }
  }

  /**
   * 缓冲满了给新帧腾位置，返回是否腾出来了（`false` 表示新帧只能丢）。
   *
   * 先淘汰最老的普通帧：断连恢复后要看的是最近的过程，最早那几条 thinking
   * 本来也没人在意。缓冲里全是控制帧时，控制帧照样放进去（见
   * CONTROL_FRAME_TYPES），普通帧才丢。
   */
  private makeRoomFor(msg: TunnelMessage): boolean {
    const victim = this.sendBuffer.findIndex((m) => !CONTROL_FRAME_TYPES.has(m.type))
    if (victim >= 0) {
      const [dropped] = this.sendBuffer.splice(victim, 1)
      console.warn('[tunnel] 发送缓冲已满，丢弃 type=%s', dropped!.type)
      return true
    }
    if (CONTROL_FRAME_TYPES.has(msg.type)) {
      console.warn(
        '[tunnel] 发送缓冲已满且全是控制帧（%d 条），超额缓冲 type=%s',
        this.sendBuffer.length, msg.type,
      )
      return true
    }
    console.warn('[tunnel] 发送缓冲已满，丢弃 type=%s', msg.type)
    return false
  }

  private flushSendBuffer(): void {
    if (this.sendBuffer.length === 0) return
    console.log('[tunnel] 冲刷 %d 条缓冲帧', this.sendBuffer.length)
    for (const msg of this.sendBuffer.splice(0)) {
      this.sendRaw(msg)
    }
  }

  private connect(): void {
    if (this.closed) return

    let ws: WebSocket
    try {
      ws = new WebSocket(this.options.url)
    } catch (err) {
      console.error('[tunnel] WebSocket 创建失败:', err)
      this.scheduleReconnect()
      return
    }
    this.ws = ws

    ws.addEventListener('open', () => {
      if (this.ws !== ws) return
      console.log('[tunnel] 已连接，发送 auth…')
      // 绕过 sendRaw 的缓冲分支：此刻 socket 已 OPEN，认证必须第一帧发出。
      ws.send(
        JSON.stringify({
          id: crypto.randomUUID(),
          type: 'auth',
          payload: {
            instance_id: this.options.instanceId,
            token: this.options.token,
          },
          ts: Date.now(),
        }),
      )
    })

    ws.addEventListener('message', (event: MessageEvent) => {
      if (this.ws !== ws) return
      let msg: TunnelMessage
      try {
        msg = typeof event.data === 'string' ? JSON.parse(event.data) : event.data
      } catch (err) {
        console.warn('[tunnel] 收到无法解析的帧:', err)
        return
      }
      void this.handleMessage(msg)
    })

    ws.addEventListener('close', (event: CloseEvent) => {
      if (this.ws !== ws) return
      console.warn('[tunnel] 连接关闭: code=%d reason=%s', event.code, event.reason)
      this.options.callbacks?.onClose?.(event.code, event.reason)
      this.clearTimers()
      this.ws = null
      if (!this.closed) this.scheduleReconnect()
    })

    ws.addEventListener('error', () => {
      if (this.ws !== ws) return
      // 多数实现 error 之后必有 close，重连交给 close 分支，这里只记录。
      console.error('[tunnel] WebSocket 错误')
    })
  }

  private async handleMessage(msg: TunnelMessage): Promise<void> {
    switch (msg.type) {
      case 'auth.ok':
        console.log('[tunnel] 认证通过')
        this.reconnectAttempt = 0
        this.lastPong = Date.now()
        this.startPingCheck()
        this.flushSendBuffer()
        this.options.callbacks?.onAuthOk?.()
        return

      case 'auth.error': {
        const reason = String(msg.payload?.reason ?? 'unknown')
        console.error('[tunnel] 认证失败: %s', reason)
        // 认证失败重连也没用（凭证不对），停止重试等待外部重启。
        this.closed = true
        this.options.callbacks?.onAuthError?.(reason)
        this.ws?.close()
        return
      }

      case 'ping':
        this.sendRaw({
          id: crypto.randomUUID(),
          type: 'pong',
          payload: {},
          ts: Date.now(),
        })
        this.lastPong = Date.now()
        return

      case 'chat.request':
        await this.dispatchChatRequest(msg)
        return

      case 'chat.cancel': {
        const cancelId = String(msg.payload?.id ?? '')
        if (cancelId) await this.safeInvoke('chat.cancel', () => this.handlers.onChatCancel?.(cancelId))
        return
      }

      case 'learning.task':
        await this.safeInvoke('learning.task', () =>
          this.handlers.onLearningTask?.(msg.payload ?? {}),
        )
        return

      case 'approval.decision':
        await this.safeInvoke('approval.decision', () =>
          this.handlers.onApprovalDecision?.(msg.payload ?? {}),
        )
        return

      case 'config.push':
        console.log('[tunnel] 收到 config.push:', msg.payload)
        return

      default:
        console.warn('[tunnel] 未处理的帧类型: %s', msg.type)
    }
  }

  private async dispatchChatRequest(msg: TunnelMessage): Promise<void> {
    const requestId = msg.id ?? ''
    const traceId = msg.traceId ?? ''
    const handler = this.handlers.onChatRequest
    if (!handler) {
      console.warn('[tunnel] 无 chat.request 处理器，直接回 done')
      this.sendDone(requestId, traceId)
      return
    }

    const payload = msg.payload ?? {}
    const rawMessages = payload.messages
    const req: ChatRequest = {
      requestId,
      traceId,
      messages: Array.isArray(rawMessages) ? (rawMessages as Array<Record<string, unknown>>) : [],
      workspaceId: String(payload.workspace_id ?? ''),
      noReply: payload.no_reply === true,
      sessionKey: String(payload.session_id ?? ''),
      approvalLevel: String(payload.approval_level ?? ''),
      model: String(payload.model ?? ''),
      effort: String(payload.effort ?? ''),
    }

    try {
      await handler(req)
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err)
      console.error('[tunnel] chat.request 处理失败: %s', message)
      this.sendError(requestId, traceId, message)
    }
  }

  private async safeInvoke(label: string, fn: () => void | Promise<void>): Promise<void> {
    try {
      await fn()
    } catch (err) {
      console.error('[tunnel] %s 处理失败: %s', label, err)
    }
  }

  private startPingCheck(): void {
    if (this.pingCheckTimer) clearInterval(this.pingCheckTimer)
    this.pingCheckTimer = setInterval(() => {
      if (Date.now() - this.lastPong > PONG_TIMEOUT_MS) {
        console.warn('[tunnel] pong 超时，主动断开重连')
        this.ws?.close(4020, 'pong_timeout')
      }
    }, PING_CHECK_INTERVAL_MS)
  }

  private scheduleReconnect(): void {
    if (this.closed) return
    const delay = Math.min(RECONNECT_BASE_MS * 2 ** this.reconnectAttempt, RECONNECT_MAX_MS)
    this.reconnectAttempt++
    console.log('[tunnel] %dms 后重连（第 %d 次）', delay, this.reconnectAttempt)
    this.options.callbacks?.onReconnecting?.(this.reconnectAttempt)
    this.reconnectTimer = setTimeout(() => this.connect(), delay)
  }

  private clearTimers(): void {
    if (this.pingCheckTimer) {
      clearInterval(this.pingCheckTimer)
      this.pingCheckTimer = null
    }
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer)
      this.reconnectTimer = null
    }
  }
}
