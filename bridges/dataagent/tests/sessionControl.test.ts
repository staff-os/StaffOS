/**
 * 会话级控制消息的线上格式与收敛规则测试。
 *
 * 用假 WebSocket 顶掉全局实现，断言发出的帧字段与 DataAgent
 * `src/server/ws/events.ts` 的 ClientMessage 一致，以及各条收敛路径的结论。
 */

import { afterEach, beforeEach, describe, expect, test } from 'bun:test'
import {
  applySessionPermissionMode,
  applySessionRuntimeConfig,
  createEngineSession,
  mapApprovalLevel,
  sessionControlWsUrl,
} from '../src/sessionControl.js'

type Listener = (event: any) => void

/** 只实现被测代码用到的那部分 WebSocket 接口。 */
class FakeSocket {
  static instances: FakeSocket[] = []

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

  emit(type: string, event: unknown): void {
    for (const listener of this.listeners.get(type) ?? []) listener(event)
  }

  /** 触发一次服务端下发。 */
  receive(msg: Record<string, unknown>): void {
    this.emit('message', { data: JSON.stringify(msg) })
  }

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
  delete process.env.DATA_AGENT_ADAPTER_AUTH_TOKEN
})

const TIMEOUTS = { openTimeoutMs: 50, settleTimeoutMs: 80 }

/** 发起一次模型下发并让连接打开。 */
function startRuntime(overrides: Record<string, unknown> = {}) {
  const pending = applySessionRuntimeConfig(
    'http://engine:3456',
    'sess-1',
    { providerId: 'p-1', modelId: 'qwen3' },
    { ...TIMEOUTS, ...overrides },
  )
  const socket = FakeSocket.instances[0]!
  socket.emit('open', {})
  return { pending, socket }
}

/** 发起一次权限模式下发并让连接打开。 */
function startPermission(mode: 'default' | 'acceptEdits' | 'bypassPermissions' = 'acceptEdits') {
  const pending = applySessionPermissionMode('http://engine:3456', 'sess-1', mode, TIMEOUTS)
  const socket = FakeSocket.instances[0]!
  socket.emit('open', {})
  return { pending, socket }
}

describe('set_runtime_config 出站帧', () => {
  test('帧字段与引擎的 ClientMessage 一致', async () => {
    const { pending, socket } = startRuntime()
    expect(socket.frames()[0]).toEqual({
      type: 'set_runtime_config',
      providerId: 'p-1',
      modelId: 'qwen3',
    })
    socket.receive({ type: 'status', state: 'idle' })
    expect(await pending).toEqual({ ok: true })
  })

  test('没有 effortLevel 时不带该字段', async () => {
    const { pending, socket } = startRuntime()
    expect(socket.frames()[0]).not.toHaveProperty('effortLevel')
    socket.receive({ type: 'status', state: 'idle' })
    await pending
  })

  test('providerId 可以是 null（沿用 active provider 的凭据）', async () => {
    const pending = applySessionRuntimeConfig(
      'http://engine:3456',
      'sess-1',
      { providerId: null, modelId: 'qwen3' },
      TIMEOUTS,
    )
    const socket = FakeSocket.instances[0]!
    socket.emit('open', {})
    expect(socket.frames()[0]!.providerId).toBeNull()
    socket.receive({ type: 'status', state: 'idle' })
    await pending
  })

  test('RUNTIME_CONFIG_INVALID 按失败收尾，带出引擎原文', async () => {
    const { pending, socket } = startRuntime()
    socket.receive({
      type: 'error',
      message: 'Runtime model selection is invalid.',
      code: 'RUNTIME_CONFIG_INVALID',
    })
    expect(await pending).toEqual({
      ok: false,
      reason: 'Runtime model selection is invalid.',
    })
  })
})

describe('set_permission_mode 出站帧', () => {
  test('帧字段与引擎的 ClientMessage 一致', async () => {
    const { pending, socket } = startPermission('acceptEdits')
    expect(socket.frames()[0]).toEqual({ type: 'set_permission_mode', mode: 'acceptEdits' })
    socket.receive({ type: 'permission_mode_changed', mode: 'acceptEdits' })
    expect(await pending).toEqual({ ok: true })
  })

  // 实时切换（非 bypassPermissions）不重启 CLI，引擎的确认是这条广播。
  test('permission_mode_changed 是实时切换的确认', async () => {
    const { pending, socket } = startPermission('default')
    socket.receive({ type: 'permission_mode_changed', mode: 'default' })
    expect(await pending).toEqual({ ok: true })
  })

  test('模式对不上的 permission_mode_changed 不作数', async () => {
    // 用户从 DataAgent 自己的界面改成了别的档位，这条不是我们要等的确认。
    const { pending, socket } = startPermission('acceptEdits')
    socket.receive({ type: 'permission_mode_changed', mode: 'plan' })
    socket.receive({ type: 'permission_mode_changed', mode: 'acceptEdits' })
    expect(await pending).toEqual({ ok: true })
  })

  // 进入 bypassPermissions 要重启 CLI（必须带 --dangerously-skip-permissions 启动）。
  test('status idle 是重启路径的确认', async () => {
    const { pending, socket } = startPermission('bypassPermissions')
    socket.receive({ type: 'status', state: 'idle' })
    expect(await pending).toEqual({ ok: true })
  })

  test('CLI_RESTART_FAILED 按失败收尾', async () => {
    const { pending, socket } = startPermission('bypassPermissions')
    socket.receive({ type: 'error', message: '起不来', code: 'CLI_RESTART_FAILED' })
    expect(await pending).toEqual({ ok: false, reason: '起不来' })
  })
})

describe('收敛规则', () => {
  test('waitForSettle=false 时发完即返回，不等回帧', async () => {
    // CLI 还没起来时引擎只持久化、不回任何帧，等下去就是给每一轮白加一个超时。
    const { pending, socket } = startRuntime({ waitForSettle: false })
    expect(await pending).toEqual({ ok: true })
    expect(socket.frames().length).toBe(1)
    expect(socket.closes.length).toBe(1)
  })

  test('引擎不回应时按成功收尾', async () => {
    const { pending } = startRuntime()
    expect(await pending).toEqual({ ok: true })
  })

  // 这条连接会收到该会话的广播帧，把无关错误也当失败会平白拦掉一轮对话。
  test('无关的 error 帧不影响结论', async () => {
    const { pending, socket } = startRuntime()
    socket.receive({ type: 'error', message: '工具执行失败', code: 'TOOL_ERROR' })
    socket.receive({ type: 'status', state: 'idle' })
    expect(await pending).toEqual({ ok: true })
  })

  test('非 idle 的 status 不收尾', async () => {
    const { pending, socket } = startRuntime()
    socket.receive({ type: 'status', state: 'streaming' })
    expect(await pending).toEqual({ ok: true })
  })

  test('无法解析的帧不影响结论', async () => {
    const { pending, socket } = startRuntime()
    socket.emit('message', { data: 'not json' })
    socket.receive({ type: 'status', state: 'idle' })
    expect(await pending).toEqual({ ok: true })
  })

  test('连接出错按失败收尾', async () => {
    const { pending, socket } = startRuntime()
    socket.emit('error', {})
    expect(await pending).toEqual({ ok: false, reason: '引擎会话连接出错' })
  })

  // 结论没出来就断开，说明配置多半没落地；带着旧配置往下跑正是要修的问题。
  test('引擎提前断开按失败收尾', async () => {
    const { pending, socket } = startRuntime()
    socket.emit('close', {})
    expect(await pending).toEqual({ ok: false, reason: '引擎会话连接已关闭' })
  })

  test('收尾之后再来的帧不会翻案', async () => {
    const { pending, socket } = startRuntime()
    socket.receive({ type: 'status', state: 'idle' })
    socket.receive({ type: 'error', message: '迟到的错误', code: 'CLI_RESTART_FAILED' })
    expect(await pending).toEqual({ ok: true })
    expect(socket.closes.length).toBe(1)
  })

  test('连不上时按失败收尾', async () => {
    // 不触发 open，等 openTimeoutMs 到点。
    const pending = applySessionRuntimeConfig(
      'http://engine:3456',
      'sess-1',
      { providerId: 'p-1', modelId: 'qwen3' },
      { openTimeoutMs: 20, settleTimeoutMs: 500 },
    )
    expect(await pending).toEqual({ ok: false, reason: '连接引擎会话超时' })
  })
})

describe('mapApprovalLevel', () => {
  test('三个平台档位各自落到语义对应的引擎模式', () => {
    expect(mapApprovalLevel('strict')).toBe('default')
    expect(mapApprovalLevel('smart')).toBe('acceptEdits')
    expect(mapApprovalLevel('off')).toBe('bypassPermissions')
  })

  // 已发布的 1.4.9 镜像里没有 safeAuto：/app/src 零命中，建会话带上它直接 400。
  test('smart 不会落到镜像里不存在的 safeAuto', () => {
    expect(mapApprovalLevel('smart')).not.toBe('safeAuto')
  })

  // dontAsk 是「不询问，未预先授权就拒绝」，映射过去会把 agent 卡死而不是放行。
  test('off 不会落到 dontAsk', () => {
    expect(mapApprovalLevel('off')).not.toBe('dontAsk')
  })

  test('空串表示平台没指定，不下发', () => {
    expect(mapApprovalLevel('')).toBeNull()
    expect(mapApprovalLevel('   ')).toBeNull()
  })

  test('非法值不猜档位', () => {
    // 后端 sanitize_approval_level 已经收敛过一次，这里再兜一次。
    expect(mapApprovalLevel('yolo')).toBeNull()
    expect(mapApprovalLevel('bypassPermissions')).toBeNull()
  })

  test('大小写与空白不敏感', () => {
    expect(mapApprovalLevel('  STRICT ')).toBe('default')
  })
})

describe('sessionControlWsUrl', () => {
  test('http 换成 ws 并挂上会话路径', () => {
    expect(sessionControlWsUrl('http://engine:3456', 'sess-1', {})).toBe(
      'ws://engine:3456/ws/sess-1',
    )
  })

  test('https 换成 wss', () => {
    expect(sessionControlWsUrl('https://engine', 'sess-1', {})).toBe('wss://engine/ws/sess-1')
  })

  test('尾部斜杠不会拼出双斜杠', () => {
    expect(sessionControlWsUrl('http://engine:3456/', 'sess-1', {})).toBe(
      'ws://engine:3456/ws/sess-1',
    )
  })

  // 开了产品鉴权时不带这个令牌连不上，与 WsBridge / AdapterHttpClient 同源。
  test('带上 adapter 免票令牌', () => {
    expect(
      sessionControlWsUrl('http://engine:3456', 'sess-1', {
        DATA_AGENT_ADAPTER_AUTH_TOKEN: 'tok 1',
      }),
    ).toBe('ws://engine:3456/ws/sess-1?adapterToken=tok%201')
  })

  test('会话 id 被转义', () => {
    expect(sessionControlWsUrl('http://engine:3456', 'a/b', {})).toBe('ws://engine:3456/ws/a%2Fb')
  })
})

describe('createEngineSession', () => {
  const realFetch = globalThis.fetch

  /** 记录出站请求，并按需返回响应。 */
  function stubFetch(response: Response) {
    const calls: Array<{ url: string; init: RequestInit }> = []
    ;(globalThis as any).fetch = async (url: string, init: RequestInit) => {
      calls.push({ url, init })
      return response
    }
    return calls
  }

  afterEach(() => {
    ;(globalThis as any).fetch = realFetch
  })

  test('带上审批档位一起建会话', async () => {
    const calls = stubFetch(Response.json({ sessionId: 'sess-9' }))
    const sid = await createEngineSession('http://engine:3456', '/w/a', 'acceptEdits', {})
    expect(sid).toBe('sess-9')
    expect(calls[0]!.url).toBe('http://engine:3456/api/sessions')
    expect(calls[0]!.init.method).toBe('POST')
    expect(JSON.parse(String(calls[0]!.init.body))).toEqual({
      workDir: '/w/a',
      permissionMode: 'acceptEdits',
    })
  })

  // 平台没指定档位时不能瞎带一个：引擎会照着它建，等于替用户做了选择。
  test('没有档位时请求体里不出现该字段', async () => {
    const calls = stubFetch(Response.json({ sessionId: 'sess-9' }))
    await createEngineSession('http://engine:3456', '/w/a', null, {})
    expect(JSON.parse(String(calls[0]!.init.body))).toEqual({ workDir: '/w/a' })
  })

  test('带上 adapter 免票令牌', async () => {
    const calls = stubFetch(Response.json({ sessionId: 'sess-9' }))
    await createEngineSession('http://engine:3456', '/w/a', null, {
      DATA_AGENT_ADAPTER_AUTH_TOKEN: 'tok',
    })
    const headers = calls[0]!.init.headers as Record<string, string>
    expect(headers['X-Data-Agent-Adapter-Token']).toBe('tok')
  })

  test('尾部斜杠不会拼出双斜杠', async () => {
    const calls = stubFetch(Response.json({ sessionId: 'sess-9' }))
    await createEngineSession('http://engine:3456/', '/w/a', null, {})
    expect(calls[0]!.url).toBe('http://engine:3456/api/sessions')
  })

  // 非法档位会让整个建会话请求 400，错误里要带上引擎原文才查得动。
  test('HTTP 失败时抛出带状态码与原文的错误', async () => {
    stubFetch(
      new Response('{"error":"BAD_REQUEST","message":"Invalid permissionMode"}', { status: 400 }),
    )
    await expect(createEngineSession('http://engine:3456', '/w/a', 'plan', {})).rejects.toThrow(
      /400.*Invalid permissionMode/,
    )
  })

  test('响应里没有 sessionId 时按失败处理', async () => {
    stubFetch(Response.json({}))
    await expect(createEngineSession('http://engine:3456', '/w/a', null, {})).rejects.toThrow(
      /sessionId/,
    )
  })
})
