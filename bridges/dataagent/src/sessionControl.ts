/**
 * 会话级控制消息下发：`set_runtime_config`（换模型）与 `set_permission_mode`（审批档位）。
 *
 * 这两条是 DataAgent 唯一能**按会话**改配置的入口，而且是唯一真正生效的入口：
 * 已经在跑的 CLI 会话在启动那一刻就把模型定死了（`ensureCliSessionStarted` 见到
 * 会话还在就直接复用），改引擎全局的 active provider 对它没有任何影响。
 *
 * **为什么另开一条 WebSocket**：这两条消息只有 WS 通道有（`/api/sessions` 只在创建时
 * 收 `permissionMode`，providers API 是引擎全局的），而 bridge 复用的
 * `adapters/common/ws-bridge.ts` 把 `send()` 声明为私有，只公开了 user_message /
 * permission_response / stop_generation 三个出口。服务端本就按「一个会话多个客户端」
 * 设计（`activeSessions: Map<sessionId, Set<ws>>`，桌面端与 adapter 长期并存），
 * 所以再连一条短连接是它支持的用法，不是绕过。
 *
 * 上游若把这两条加进 `adapters/common/ws-bridge.ts` 的公开方法，本文件可以整个删掉。
 */

/** 等 WebSocket 连上的上限。 */
const OPEN_TIMEOUT_MS = 10_000

/**
 * 发出配置后等引擎收敛的上限。
 *
 * 只在**确实会有动静**时才等（见 `waitForSettle`）。引擎在「CLI 还没起来」与
 * 「配置与当前值相同」两种情况下什么都不回，那时等满超时是纯粹的延迟。
 */
const SETTLE_TIMEOUT_MS = 20_000

/** 建会话是一次普通的写请求，超时按 HTTP 客户端的量级给。 */
const CREATE_SESSION_TIMEOUT_MS = 30_000

export type ApplyControlResult = { ok: true } | { ok: false; reason: string }

export type ApplyControlOptions = {
  /**
   * 是否等引擎给出结论。
   *
   * 传 false 时发完即返回：用在「CLI 还没起来」这类引擎只会持久化、不会回任何帧的
   * 场景，等下去只是白等一个超时。传 true 用在配置真会引起重启 / 实时切换时——
   * 此时必须等，否则随后的 `user_message` 会与重启抢跑。
   */
  waitForSettle?: boolean
  openTimeoutMs?: number
  settleTimeoutMs?: number
}

export type SessionRuntimeConfig = {
  /** 已保存的 provider 记录 id，决定 baseUrl / 凭据 / apiFormat。 */
  providerId: string | null
  /** 覆盖该记录主模型的模型名。 */
  modelId: string
  /** 思考强度，引擎侧取值见 `VALID_EFFORT_LEVELS`；平台暂未下发。 */
  effortLevel?: string
}

/**
 * DataAgent 的会话权限模式，取值见引擎 `src/server/api/sessions.ts`
 * 的 `SESSION_PERMISSION_MODES`。
 *
 * 这五个是**已发布镜像里实际存在的全部取值**（在 `data-agent:1.4.9-amd64` 的
 * `/app/src` 里核对过）。上游工作树后来加了 `safeAuto`，但镜像里一次都搜不到，
 * 所以这里不收它——写进来只会诱使映射到一个引擎不认的模式。
 */
export type PermissionMode =
  | 'default'
  | 'acceptEdits'
  | 'plan'
  | 'bypassPermissions'
  | 'dontAsk'

/**
 * 平台审批档位 → DataAgent 权限模式。
 *
 * 平台侧取值对齐 qwenpaw 的 ToolExecutionLevel（后端 `ALLOWED_APPROVAL_LEVELS`），
 * 空串表示平台没指定、沿用引擎自身设置。
 *
 * | 平台 | 引擎 | 依据 |
 * |---|---|---|
 * | `strict` | `default` | 每个工具调用都要审批 |
 * | `smart` | `acceptEdits` | 低风险（文件编辑）自动放行，其余照旧询问 |
 * | `off` | `bypassPermissions` | 从不询问 |
 *
 * **`off` 不能映射成 `dontAsk`**：后者是「不询问，未预先授权就**拒绝**」
 * （引擎 `coreSchemas.ts` 的原话），会把 agent 卡死，而不是放行。
 *
 * **`smart` 曾经映射成 `safeAuto`，那是错的**：语义上确实更贴，但已发布的
 * 1.4.9 镜像里根本没有这个模式——`grep -r safeAuto /app/src` 零命中，
 * `POST /api/sessions` 带上它直接 400 `Invalid permissionMode`。只有上游工作树
 * 有。等引擎发版带上它之后再切回来，届时要连 `PermissionMode` 一起改。
 */
export function mapApprovalLevel(level: string): PermissionMode | null {
  switch (level.trim().toLowerCase()) {
    case 'strict':
      return 'default'
    case 'smart':
      return 'acceptEdits'
    case 'off':
      return 'bypassPermissions'
    default:
      // 空串与非法值都落这里。后端 `sanitize_approval_level` 已经把非法值收敛成
      // 空串了，这里再兜一次：不下发比猜一个档位安全。
      return null
  }
}

/**
 * 按会话下发模型配置。
 *
 * 引擎的回应：重启成功回 `status.state='idle'`，失败回 `error`，
 * 「CLI 还没起来」与「配置没变」什么都不回。
 */
export function applySessionRuntimeConfig(
  serverUrl: string,
  sessionId: string,
  config: SessionRuntimeConfig,
  options: ApplyControlOptions = {},
): Promise<ApplyControlResult> {
  return sendSessionControl(
    serverUrl,
    sessionId,
    {
      type: 'set_runtime_config',
      providerId: config.providerId,
      modelId: config.modelId,
      ...(config.effortLevel ? { effortLevel: config.effortLevel } : {}),
    },
    options,
    (msg) => {
      const fail = fatalError(msg, ['RUNTIME_CONFIG_INVALID', 'CLI_RESTART_FAILED'])
      if (fail) return { ok: false, reason: fail }
      if (msg.type === 'status' && msg.state === 'idle') return { ok: true }
      return null
    },
  )
}

/**
 * 按会话下发权限模式。
 *
 * 引擎的回应分两条路：进入 `bypassPermissions` 要重启 CLI（CLI 必须带
 * `--dangerously-skip-permissions` 启动），回 `status.state='idle'`；其余模式走实时
 * control_request，CLI 应用后广播 `permission_mode_changed`。同样地，CLI 没起来
 * 或模式没变时什么都不回。
 */
export function applySessionPermissionMode(
  serverUrl: string,
  sessionId: string,
  mode: PermissionMode,
  options: ApplyControlOptions = {},
): Promise<ApplyControlResult> {
  return sendSessionControl(
    serverUrl,
    sessionId,
    { type: 'set_permission_mode', mode },
    options,
    (msg) => {
      const fail = fatalError(msg, ['CLI_RESTART_FAILED'])
      if (fail) return { ok: false, reason: fail }
      if (msg.type === 'permission_mode_changed' && msg.mode === mode) return { ok: true }
      if (msg.type === 'status' && msg.state === 'idle') return { ok: true }
      return null
    },
  )
}

/** 命中致命错误码时给出可读原因，否则返回 null。 */
function fatalError(msg: Record<string, unknown>, codes: string[]): string | null {
  if (msg.type !== 'error') return null
  const code = typeof msg.code === 'string' ? msg.code : ''
  // 这条连接会收到该会话的广播帧，把无关错误也当失败会平白拦掉一轮对话。
  if (!codes.includes(code)) return null
  return typeof msg.message === 'string' && msg.message ? msg.message : code
}

type SettleFn = (msg: Record<string, unknown>) => ApplyControlResult | null

/** 连一条短连接、发一条控制消息、按 `settle` 判定结论、关连接。 */
function sendSessionControl(
  serverUrl: string,
  sessionId: string,
  message: Record<string, unknown>,
  options: ApplyControlOptions,
  settle: SettleFn,
): Promise<ApplyControlResult> {
  const waitForSettle = options.waitForSettle ?? true
  const openTimeoutMs = options.openTimeoutMs ?? OPEN_TIMEOUT_MS
  const settleTimeoutMs = options.settleTimeoutMs ?? SETTLE_TIMEOUT_MS

  return new Promise((resolve) => {
    let socket: WebSocket
    try {
      socket = new WebSocket(sessionControlWsUrl(serverUrl, sessionId))
    } catch (err) {
      resolve({ ok: false, reason: `无法连接引擎会话：${errText(err)}` })
      return
    }

    let settled = false
    let timer: ReturnType<typeof setTimeout> | undefined

    const finish = (result: ApplyControlResult) => {
      if (settled) return
      settled = true
      if (timer) clearTimeout(timer)
      try {
        socket.close(1000, 'session control applied')
      } catch {
        /* 关不掉就算了，进程退出时自然回收 */
      }
      resolve(result)
    }

    timer = setTimeout(() => finish({ ok: false, reason: '连接引擎会话超时' }), openTimeoutMs)

    socket.addEventListener('open', () => {
      if (settled) return
      if (timer) clearTimeout(timer)
      try {
        socket.send(JSON.stringify(message))
      } catch (err) {
        finish({ ok: false, reason: `下发会话配置失败：${errText(err)}` })
        return
      }
      if (!waitForSettle) {
        finish({ ok: true })
        return
      }
      // 引擎不回应 = 没有 CLI 需要重启，按成功收尾（见 SETTLE_TIMEOUT_MS 的说明）。
      timer = setTimeout(() => finish({ ok: true }), settleTimeoutMs)
    })

    socket.addEventListener('message', (event: MessageEvent) => {
      if (settled) return
      const msg = parseMessage(event.data)
      if (!msg) return
      const verdict = settle(msg)
      if (verdict) finish(verdict)
    })

    socket.addEventListener('error', () => {
      finish({ ok: false, reason: '引擎会话连接出错' })
    })

    socket.addEventListener('close', () => {
      // 结论没出来就断开：当作没生效，让调用方停下而不是带着旧配置往下跑。
      finish({ ok: false, reason: '引擎会话连接已关闭' })
    })
  })
}

/**
 * `http(s)://host/` → `ws(s)://host/ws/<sessionId>`，带上 adapter 免票令牌。
 *
 * 令牌与 `WsBridge` / `AdapterHttpClient` 同源（`DATA_AGENT_ADAPTER_AUTH_TOKEN`），
 * 开了产品鉴权时不带它连不上。
 */
export function sessionControlWsUrl(
  serverUrl: string,
  sessionId: string,
  env: NodeJS.ProcessEnv = process.env,
): string {
  const base = serverUrl.replace(/\/$/, '').replace(/^http/, 'ws')
  const token = env.DATA_AGENT_ADAPTER_AUTH_TOKEN?.trim()
  const suffix = token ? `?adapterToken=${encodeURIComponent(token)}` : ''
  return `${base}/ws/${encodeURIComponent(sessionId)}${suffix}`
}

/**
 * 建会话，并在建的时候就把审批档位定下来。
 *
 * 不复用 `AdapterHttpClient.createSession()`：它只发 `{workDir}`，而档位必须在
 * 这一步给。原因是引擎那边 `set_permission_mode` 落到
 * `appendSessionMetadata()`，后者开头一句 `findSessionFiles()` 为空就直接 return
 * ——**新建、还没发过消息的会话没有任何会话文件**，于是档位被静默丢弃，第一轮照
 * 引擎默认值跑。`PATCH /api/sessions/:id` 走的是同一个函数，一样丢。只有
 * `POST /api/sessions` 的 `permissionMode` 会进 `sessionService.createSession()`
 * 的落库路径。（实机在 1.4.9 镜像上核对过：建会话时带 `bypassPermissions`，读回
 * 来就是它；建完再下发则读回来仍是 `default`。）
 *
 * 引擎只认 `SESSION_PERMISSION_MODES` 里的值，非法值整个请求 400，所以宁可不带。
 */
export async function createEngineSession(
  serverUrl: string,
  workDir: string,
  permissionMode?: PermissionMode | null,
  env: NodeJS.ProcessEnv = process.env,
): Promise<string> {
  const body: Record<string, unknown> = { workDir }
  if (permissionMode) body.permissionMode = permissionMode

  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  const token = env.DATA_AGENT_ADAPTER_AUTH_TOKEN?.trim()
  if (token) headers['X-Data-Agent-Adapter-Token'] = token

  const res = await fetch(`${serverUrl.replace(/\/$/, '')}/api/sessions`, {
    method: 'POST',
    headers,
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(CREATE_SESSION_TIMEOUT_MS),
  })
  if (!res.ok) {
    const detail = await res.text().catch(() => '')
    throw new Error(`建会话失败 HTTP ${res.status} ${detail}`.trim())
  }
  const data = (await res.json()) as { sessionId?: unknown }
  if (typeof data.sessionId !== 'string' || !data.sessionId) {
    throw new Error('建会话响应里没有 sessionId')
  }
  return data.sessionId
}

function parseMessage(data: unknown): Record<string, unknown> | null {
  if (typeof data !== 'string') return null
  try {
    const parsed = JSON.parse(data)
    return parsed && typeof parsed === 'object' ? (parsed as Record<string, unknown>) : null
  } catch {
    return null
  }
}

function errText(err: unknown): string {
  return err instanceof Error ? err.message : String(err)
}
