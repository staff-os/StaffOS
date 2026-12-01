/**
 * tunnel 协议的线上格式测试。
 *
 * 用一个假 WebSocket 顶掉全局实现，断言 bridge 发出的帧与 Python 实现
 * （`bridges/qwenpaw/tunnel_client.py`）逐字段一致——这是跨语言实现之间唯一的
 * 防漂移手段，协议改动时两侧的用例要一起改。
 */

import { afterEach, beforeEach, describe, expect, test } from 'bun:test'
import { TunnelClient, type ChatRequest } from '../src/tunnelClient.js'

type Listener = (event: any) => void

/** 只实现 TunnelClient 用到的那部分 WebSocket 接口。 */
class FakeSocket {
  static readonly OPEN = 1
  static instances: FakeSocket[] = []

  readyState = FakeSocket.OPEN
  /** 模拟 socket 发送缓冲：drainAndClose 就是在等它归零。 */
  bufferedAmount = 0
  readonly sent: string[] = []
  readonly closes: Array<{ code?: number; reason?: string }> = []
  private readonly listeners = new Map<string, Listener[]>()

  constructor(readonly url: string) {
    FakeSocket.instances.push(this)
  }

  addEventListener(type: string, listener: Listener): void {
    const bucket = this.listeners.get(type) ?? []
    bucket.push(listener)
    this.listeners.set(type, bucket)
  }

  send(data: string): void {
    this.sent.push(data)
  }

  close(code?: number, reason?: string): void {
    this.closes.push({ code, reason })
  }

  /** 触发一次服务端下发。 */
  receive(msg: Record<string, unknown>): void {
    this.emit('message', { data: JSON.stringify(msg) })
  }

  emit(type: string, event: unknown): void {
    for (const listener of this.listeners.get(type) ?? []) listener(event)
  }

  /** 已发出的帧，按 JSON 解析。 */
  frames(): Array<Record<string, any>> {
    return this.sent.map((raw) => JSON.parse(raw))
  }
}

const realWebSocket = globalThis.WebSocket

beforeEach(() => {
  FakeSocket.instances = []
  ;(globalThis as any).WebSocket = FakeSocket
})

afterEach(() => {
  ;(globalThis as any).WebSocket = realWebSocket
})

function startClient(overrides: Record<string, unknown> = {}): {
  client: TunnelClient
  socket: FakeSocket
} {
  const client = new TunnelClient({
    url: 'ws://backend/api/v1/tunnel/connect',
    instanceId: 'inst-1',
    token: 'tok-1',
    ...overrides,
  } as any)
  client.start()
  const socket = FakeSocket.instances[0]!
  socket.emit('open', {})
  return { client, socket }
}

/** 走完认证握手，让后续帧直接发出而不是进缓冲。 */
function authenticate(socket: FakeSocket): void {
  socket.receive({ type: 'auth.ok', payload: {} })
}

describe('连接与认证', () => {
  test('配置不全时不建连接', () => {
    const client = new TunnelClient({ url: '', instanceId: '', token: '' })
    expect(client.start()).toBe(false)
    expect(FakeSocket.instances).toHaveLength(0)
  })

  test('open 后首帧是 auth，携带 instance_id 与 token', () => {
    const { socket } = startClient()
    const [first] = socket.frames()
    expect(first!.type).toBe('auth')
    expect(first!.payload).toEqual({ instance_id: 'inst-1', token: 'tok-1' })
  })

  test('auth.ok 触发回调', () => {
    let ok = false
    const { socket } = startClient({ callbacks: { onAuthOk: () => (ok = true) } })
    authenticate(socket)
    expect(ok).toBe(true)
  })

  test('auth.error 关闭连接且不再重连', () => {
    const reasons: string[] = []
    const { socket } = startClient({
      callbacks: { onAuthError: (reason: string) => reasons.push(reason) },
    })
    socket.receive({ type: 'auth.error', payload: { reason: 'bad token' } })
    expect(reasons).toEqual(['bad token'])
    expect(socket.closes.length).toBeGreaterThan(0)

    // 认证失败后 close 事件不应触发重连
    socket.emit('close', { code: 1006, reason: '' })
    expect(FakeSocket.instances).toHaveLength(1)
  })

  test('ping 立即回 pong', () => {
    const { socket } = startClient()
    authenticate(socket)
    socket.receive({ type: 'ping', payload: {} })
    expect(socket.frames().some((f) => f.type === 'pong')).toBe(true)
  })
})

describe('出站帧格式', () => {
  test('chunk / thinking 用 content 字段', () => {
    const { client, socket } = startClient()
    authenticate(socket)
    client.sendChunk('req-1', 'trace-1', '你好')
    client.sendThinking('req-1', 'trace-1', '思考中')

    const frames = socket.frames().filter((f) => f.type.startsWith('chat.response'))
    expect(frames[0]).toMatchObject({
      type: 'chat.response.chunk',
      replyTo: 'req-1',
      traceId: 'trace-1',
      payload: { content: '你好' },
    })
    expect(frames[1]).toMatchObject({
      type: 'chat.response.thinking',
      payload: { content: '思考中' },
    })
  })

  test('tool 帧用 snake_case 的 call_id / arguments', () => {
    const { client, socket } = startClient()
    authenticate(socket)
    client.sendTool('req-1', 'trace-1', {
      callId: 'tu_1',
      name: 'Bash',
      arguments: '{"command":"ls"}',
    })
    const frame = socket.frames().find((f) => f.type === 'chat.response.tool')
    expect(frame!.payload).toEqual({
      call_id: 'tu_1',
      name: 'Bash',
      arguments: '{"command":"ls"}',
    })
  })

  // 后端按 payload.stream 分发（workbench.py / instance_schedule_service.py），
  // 字段名对不上就是静默丢帧。
  test('agent_event 帧带 stream / data / 单调递增的 seq', () => {
    const { client, socket } = startClient()
    authenticate(socket)
    client.sendAgentEvent('req-1', 'trace-1', 'progress', {
      toolCallId: 'tu_1',
      message: '子智能体调用 Bash',
    })
    client.sendAgentEvent('req-1', 'trace-1', 'progress', {
      toolCallId: 'tu_1',
      message: '子智能体 Bash 完成',
    })
    const frames = socket.frames().filter((f) => f.type === 'chat.response.agent_event')
    expect(frames[0]!.payload).toEqual({
      stream: 'progress',
      data: { toolCallId: 'tu_1', message: '子智能体调用 Bash' },
      seq: 1,
    })
    expect(frames[1]!.payload.seq).toBe(2)
  })

  test('tool.delta 只带非空字段', () => {
    const { client, socket } = startClient()
    authenticate(socket)
    client.sendToolDelta('req-1', 'trace-1', { index: 0, callId: 'tu_1', name: 'Bash' })
    client.sendToolDelta('req-1', 'trace-1', { index: 0, argumentsDelta: '{"a":1}' })

    const frames = socket.frames().filter((f) => f.type === 'chat.response.tool.delta')
    expect(frames[0]!.payload).toEqual({ index: 0, id: 'tu_1', name: 'Bash' })
    expect(frames[1]!.payload).toEqual({ index: 0, arguments_delta: '{"a":1}' })
  })

  test('tool.result 的 ok 默认为 true 且带 latency_ms', () => {
    const { client, socket } = startClient()
    authenticate(socket)
    client.sendToolResult('req-1', 'trace-1', { callId: 'tu_1', result: 'done' })
    const frame = socket.frames().find((f) => f.type === 'chat.response.tool.result')
    expect(frame!.payload).toEqual({
      call_id: 'tu_1',
      ok: true,
      latency_ms: 0,
      result: 'done',
    })
  })

  test('error 帧用 error 字段', () => {
    const { client, socket } = startClient()
    authenticate(socket)
    client.sendError('req-1', 'trace-1', '炸了')
    const frame = socket.frames().find((f) => f.type === 'chat.response.error')
    expect(frame!.payload).toEqual({ error: '炸了' })
  })

  // 平台只在这一帧取用量记进 AgentRun，会话预算再按 run 聚合判上限
  // （app/api/portal/workbench.py 与 instance_schedule_service.py 都读 payload.usage）。
  test('done 帧原样带出 usage', () => {
    const { client, socket } = startClient()
    authenticate(socket)
    client.sendDone('req-1', 'trace-1', {
      usage: { input_tokens: 1200, output_tokens: 340, cached_tokens: 0 },
    })
    const frame = socket.frames().find((f) => f.type === 'chat.response.done')
    expect(frame!.payload).toEqual({
      usage: { input_tokens: 1200, output_tokens: 340, cached_tokens: 0 },
    })
  })

  test('没有用量的 done 帧 payload 为空对象', () => {
    const { client, socket } = startClient()
    authenticate(socket)
    client.sendDone('req-1', 'trace-1')
    const frame = socket.frames().find((f) => f.type === 'chat.response.done')
    expect(frame!.payload).toEqual({})
  })

  // 失败的轮次一样烧了 token。后端的 run_error 与 done 同一个取数口径，
  // 不带上的话反复失败就能绕过预算上限。
  test('error 帧也能带 usage', () => {
    const { client, socket } = startClient()
    authenticate(socket)
    client.sendError('req-1', 'trace-1', '模型调用失败', {
      usage: { input_tokens: 900, output_tokens: 12, cached_tokens: 0 },
    })
    const frame = socket.frames().find((f) => f.type === 'chat.response.error')
    expect(frame!.payload).toEqual({
      error: '模型调用失败',
      usage: { input_tokens: 900, output_tokens: 12, cached_tokens: 0 },
    })
  })

  test('error 字段不会被 payload 覆盖掉', () => {
    const { client, socket } = startClient()
    authenticate(socket)
    client.sendError('req-1', 'trace-1', '真正的错误', { error: '冒牌货' })
    const frame = socket.frames().find((f) => f.type === 'chat.response.error')
    expect(frame!.payload.error).toBe('真正的错误')
  })
})

describe('入站帧分发', () => {
  test('chat.request 解析出 payload 各字段', async () => {
    const seen: ChatRequest[] = []
    const { socket } = startClient({
      onChatRequest: (req: ChatRequest) => {
        seen.push(req)
      },
    })
    authenticate(socket)
    socket.receive({
      id: 'req-9',
      type: 'chat.request',
      traceId: 'trace-9',
      payload: {
        messages: [{ role: 'user', content: 'hi' }],
        workspace_id: 'ws-1',
        session_id: 'sess-1',
        approval_level: 'strict',
      },
    })
    await Promise.resolve()

    expect(seen).toHaveLength(1)
    expect(seen[0]).toMatchObject({
      requestId: 'req-9',
      traceId: 'trace-9',
      workspaceId: 'ws-1',
      sessionKey: 'sess-1',
      approvalLevel: 'strict',
      noReply: false,
    })
  })

  // model 与 effort 一起走同一条 set_runtime_config，对位官方的 model.effort。
  test('chat.request 解析出 model 与 effort', async () => {
    const seen: ChatRequest[] = []
    const { socket } = startClient({
      onChatRequest: (req: ChatRequest) => {
        seen.push(req)
      },
    })
    authenticate(socket)
    socket.receive({
      id: 'req-9',
      type: 'chat.request',
      payload: { messages: [], model: 'claude-opus-5', effort: 'high' },
    })
    await Promise.resolve()

    expect(seen[0]).toMatchObject({ model: 'claude-opus-5', effort: 'high' })
  })

  test('没给 effort 时是空串而不是 undefined', async () => {
    const seen: ChatRequest[] = []
    const { socket } = startClient({
      onChatRequest: (req: ChatRequest) => {
        seen.push(req)
      },
    })
    authenticate(socket)
    socket.receive({ id: 'req-1', type: 'chat.request', payload: { messages: [] } })
    await Promise.resolve()

    expect(seen[0]!.effort).toBe('')
  })

  test('no_reply 被识别为布尔', async () => {
    const seen: ChatRequest[] = []
    const { socket } = startClient({
      onChatRequest: (req: ChatRequest) => {
        seen.push(req)
      },
    })
    authenticate(socket)
    socket.receive({
      id: 'req-1',
      type: 'chat.request',
      payload: { messages: [], no_reply: true },
    })
    await Promise.resolve()
    expect(seen[0]!.noReply).toBe(true)
  })

  test('没有处理器时直接回 done，不让平台悬着', async () => {
    const { socket } = startClient()
    authenticate(socket)
    socket.receive({ id: 'req-1', type: 'chat.request', payload: { messages: [] } })
    await Promise.resolve()
    expect(socket.frames().some((f) => f.type === 'chat.response.done')).toBe(true)
  })

  test('处理器抛错时回 error 帧', async () => {
    const { socket } = startClient({
      onChatRequest: () => {
        throw new Error('引擎挂了')
      },
    })
    authenticate(socket)
    socket.receive({ id: 'req-1', type: 'chat.request', payload: { messages: [] } })
    await Promise.resolve()
    await Promise.resolve()

    const frame = socket.frames().find((f) => f.type === 'chat.response.error')
    expect(frame!.payload).toEqual({ error: '引擎挂了' })
  })

  test('approval.decision 透传 payload', async () => {
    const seen: Array<Record<string, unknown>> = []
    const { socket } = startClient({
      onApprovalDecision: (payload: Record<string, unknown>) => {
        seen.push(payload)
      },
    })
    authenticate(socket)
    socket.receive({
      type: 'approval.decision',
      payload: { request_id: 'ap-1', decision: 'approve', scope: 'similar' },
    })
    await Promise.resolve()
    expect(seen[0]).toEqual({ request_id: 'ap-1', decision: 'approve', scope: 'similar' })
  })

  test('chat.cancel 带出被取消的请求 id', async () => {
    const cancelled: string[] = []
    const { socket } = startClient({
      onChatCancel: (id: string) => {
        cancelled.push(id)
      },
    })
    authenticate(socket)
    socket.receive({ type: 'chat.cancel', payload: { id: 'req-7' } })
    await Promise.resolve()
    expect(cancelled).toEqual(['req-7'])
  })

  test('无法解析的帧不会让进程崩', () => {
    const { socket } = startClient()
    expect(() => socket.emit('message', { data: 'not json' })).not.toThrow()
  })
})

describe('断连缓冲', () => {
  test('未认证时的出站帧在 auth.ok 后补发', () => {
    const { client, socket } = startClient()
    socket.readyState = 0 // CONNECTING
    client.sendChunk('req-1', 'trace-1', '早到的内容')
    expect(socket.frames().some((f) => f.type === 'chat.response.chunk')).toBe(false)

    socket.readyState = FakeSocket.OPEN
    authenticate(socket)
    expect(socket.frames().some((f) => f.type === 'chat.response.chunk')).toBe(true)
  })

  // 线上事故：断连 90 秒里 thinking 灌满 64 格缓冲，把紧随其后的 approval 挤掉，
  // 审批卡永远没送到工作台，用户干等到 240s 超时按拒绝，会话卡死。
  test('缓冲满了也不丢 approval，挤掉的是最老的过程帧', () => {
    const { client, socket } = startClient()
    socket.readyState = 0
    for (let i = 0; i < 64; i++) client.sendThinking('req-1', 'trace-1', `t${i}`)
    client.sendApproval('req-1', 'trace-1', { request_id: 'ap-1' })

    socket.readyState = FakeSocket.OPEN
    authenticate(socket)
    const flushed = socket.frames().filter((f) => f.type !== 'auth')
    expect(flushed).toHaveLength(64)
    expect(flushed.some((f) => f.type === 'chat.response.approval')).toBe(true)
    expect(flushed.some((f) => f.payload.content === 't0')).toBe(false)
    expect(flushed.some((f) => f.payload.content === 't63')).toBe(true)
  })

  test('收尾的 error 帧不会被过程帧挤掉', () => {
    const { client, socket } = startClient()
    socket.readyState = 0
    for (let i = 0; i < 80; i++) client.sendChunk('req-1', 'trace-1', `c${i}`)
    client.sendError('req-1', 'trace-1', '实例正在重启')

    socket.readyState = FakeSocket.OPEN
    authenticate(socket)
    const flushed = socket.frames().filter((f) => f.type !== 'auth')
    expect(flushed).toHaveLength(64)
    expect(flushed.at(-1)!.type).toBe('chat.response.error')
  })

  // 控制帧塞满缓冲是个理论边界（引擎在 waiting_permission 期间是阻塞的）：
  // 真到了那一步也是牺牲过程帧，控制帧照样超额入队。
  test('缓冲全是控制帧时，普通帧才丢、控制帧超额入队', () => {
    const { client, socket } = startClient()
    socket.readyState = 0
    for (let i = 0; i < 64; i++) {
      client.sendApproval('req-1', 'trace-1', { request_id: `ap-${i}` })
    }
    client.sendThinking('req-1', 'trace-1', '被丢掉的过程')
    client.sendDone('req-1', 'trace-1')

    socket.readyState = FakeSocket.OPEN
    authenticate(socket)
    const flushed = socket.frames().filter((f) => f.type !== 'auth')
    expect(flushed).toHaveLength(65)
    expect(flushed.some((f) => f.type === 'chat.response.thinking')).toBe(false)
    expect(flushed.at(-1)!.type).toBe('chat.response.done')
  })
})

describe('优雅退出的排水', () => {
  test('缓冲清空后才关连接', async () => {
    // ws.send() 只是把数据交给 socket 缓冲，进程立刻退出的话那批字节到不了平台
    // ——退出时补发的 chat.response.error 恰恰是最不能丢的。
    const { client, socket } = startClient()
    authenticate(socket)
    client.sendError('req-1', 'trace-1', '实例正在重启')
    socket.bufferedAmount = 128

    let settled = false
    const pending = client.drainAndClose(2000).then(() => { settled = true })

    await new Promise((r) => setTimeout(r, 60))
    expect(settled).toBe(false)
    expect(socket.closes.length).toBe(0)

    socket.bufferedAmount = 0
    await new Promise((r) => setTimeout(r, 60))
    socket.emit('close', {})
    await pending
    expect(socket.closes[0]!.code).toBe(1000)
  })

  test('缓冲本来就是空的时候不空等', async () => {
    const { client, socket } = startClient()
    authenticate(socket)
    const started = Date.now()
    const pending = client.drainAndClose(2000)
    await new Promise((r) => setTimeout(r, 10))
    socket.emit('close', {})
    await pending
    expect(Date.now() - started).toBeLessThan(500)
  })

  // 排水等不来就得走人：编排层的宽限期一到就是 SIGKILL，卡在这里毫无意义。
  test('缓冲一直不清也会按超时收场', async () => {
    const { client, socket } = startClient()
    authenticate(socket)
    socket.bufferedAmount = 999
    await client.drainAndClose(150)
    expect(socket.closes.length).toBe(1)
  })

  test('连接没建立时直接返回', async () => {
    const client = new TunnelClient({ url: '', instanceId: '', token: '' } as any)
    client.start()
    await client.drainAndClose(1000)
    expect(FakeSocket.instances.length).toBe(0)
  })

  test('排水之后不再重连', async () => {
    const { client, socket } = startClient()
    authenticate(socket)
    await client.drainAndClose(100)
    socket.emit('close', {})
    await new Promise((r) => setTimeout(r, 60))
    expect(FakeSocket.instances.length).toBe(1)
  })
})

describe('保活帧', () => {
  test('sendKeepalive 发的是带 replyTo 的空 payload', () => {
    const { client, socket } = startClient()
    authenticate(socket)
    client.sendKeepalive('req-1', 'trace-1')

    const frame = socket.frames().at(-1)!
    expect(frame.type).toBe('chat.response.keepalive')
    expect(frame.replyTo).toBe('req-1')
    expect(frame.traceId).toBe('trace-1')
    expect(frame.payload).toEqual({})
  })

  // 保活帧只用来清零平台的静默计时，攒着补发毫无意义：真内容比它重要得多，
  // 缓冲紧张时该被挤掉的就是它。
  test('缓冲满了保活帧照常被挤掉，不占控制帧的超额名额', () => {
    const { client, socket } = startClient()
    socket.readyState = 0
    for (let i = 0; i < 64; i++) {
      client.sendApproval('req-1', 'trace-1', { request_id: `ap-${i}` })
    }
    client.sendKeepalive('req-1', 'trace-1')

    socket.readyState = FakeSocket.OPEN
    authenticate(socket)
    const flushed = socket.frames().filter((f) => f.type !== 'auth')
    expect(flushed).toHaveLength(64)
    expect(flushed.some((f) => f.type === 'chat.response.keepalive')).toBe(false)
  })
})
