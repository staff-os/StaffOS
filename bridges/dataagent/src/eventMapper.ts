/**
 * DataAgent WS `ServerMessage` → StaffOS tunnel `chat.response.*` 帧。
 *
 * 纯映射，无 I/O：产出一组 `OutboundFrame`，由 channel 交给 TunnelClient 发出。
 * 这样事件语义可以脱离 WebSocket 与引擎进程单测（见 tests/eventMapper.test.ts）。
 *
 * 事件来源：DataAgent `src/server/ws/events.ts` 的 ServerMessage 联合。
 * 消费端：平台 `app/api/portal/workbench.py` 的 tunnel 帧分支。
 */

import type { ServerMessage } from '../common/ws-bridge.js'

/** 工具结果正文上限，与 `bridges/qwenpaw/channel.py` 的 `_TOOL_RESULT_MAX_CHARS` 一致。 */
export const TOOL_RESULT_MAX_CHARS = 8000

/** 审批卡片里展示的工具入参上限，与 qwenpaw 的 `_APPROVAL_PARAMS_MAX_CHARS` 一致。 */
export const APPROVAL_PARAMS_MAX_CHARS = 2000

/**
 * 需要前端渲染成交互表单、因而要拿到未截断结构化入参的工具。
 *
 * `params_text` 到 2000 字符就截断，截断后的 JSON 前端 `parse` 不出来——一个带几个
 * 选项的提问很容易越线。所以这类工具额外发一份 `params` 原文对象。
 *
 * 只对提问工具开这个口子：`Write` 之类的大 `content` 没有交互价值，白白过一遍隧道
 * 又要在事件表里存一份。
 */
const STRUCTURED_PARAMS_TOOLS = new Set(['AskUserQuestion'])

/** 结构化入参的体积上限。越线就不发，前端自然退回 `params_text` 的只读渲染。 */
export const STRUCTURED_PARAMS_MAX_BYTES = 16 * 1024

/**
 * 一轮对话的 token 用量，字段名直接对齐平台 `chat.response.done` 的 `payload.usage`
 * （消费方：`app/api/portal/workbench.py` 与 `instance_schedule_service.py`，两处
 * 都只认 `input_tokens` / `output_tokens` / `cached_tokens`）。
 *
 * 这是会话预算的唯一数据来源：平台按 `AgentRun.usage_input_tokens +
 * usage_output_tokens` 实时聚合判定上限（见 `services/session_budget.py`），
 * `cached_tokens` 只记录不计入。不回传这条，挂了预算的 DataAgent 会话已用量恒为 0，
 * 门禁永远不会触发。
 */
export type TurnUsage = {
  input_tokens: number
  output_tokens: number
  cached_tokens: number
}

export type OutboundFrame =
  | { kind: 'chunk'; content: string }
  | { kind: 'thinking'; content: string }
  | { kind: 'tool'; callId: string; name: string; arguments: string }
  | {
      kind: 'toolDelta'
      index: number
      callId?: string
      name?: string
      argumentsDelta?: string
    }
  | {
      kind: 'toolResult'
      callId: string
      ok: boolean
      result?: string
      error?: string
      latencyMs: number
    }
  | { kind: 'approval'; payload: Record<string, unknown> }
  /**
   * 一行进度。走 `chat.response.agent_event` 的 `progress` 流。
   *
   * - `callId` 非空：挂在那张工具卡片上，后端映射成 `tool.progress`
   * - `callId` 为 `null`：**轮次级**，后端映射成 `run.progress`，工作台渲染在
   *   run 头部。没有工具在跑时的状态（典型是上下文压缩）只有这条路能报
   * - `message` 为空串：**清掉**当前那行。轮次级的进度行不挂在任何一张会自己
   *   结束的卡片上，没有别的收尾时机
   */
  | { kind: 'progress'; callId: string | null; message: string }
  | { kind: 'done'; usage?: TurnUsage }
  | { kind: 'error'; error: string; usage?: TurnUsage }

/** 一次 chat.request 内的映射状态：工具块序号、起始时刻、待审批集合。 */
export class TurnMapper {
  /** toolUseId → tool.delta 的 index，卡片靠它归并。 */
  private readonly toolIndexById = new Map<string, number>()
  /** toolUseId → 工具名，tool_result 只带 id，结果帧要靠它回填。 */
  private readonly toolNameById = new Map<string, string>()
  /** toolUseId → 开始时刻，用于算 latency_ms。 */
  private readonly toolStartedAt = new Map<string, number>()
  /**
   * toolUseId → 父工具的 toolUseId。
   *
   * DataAgent 派子智能体时，子智能体自己的工具调用会带上 `parentToolUseId`。
   * 平台的 `tool.invoked` 没有父字段，所以这些调用在工作台上和主 agent 自己的
   * 调用长得一模一样——看不出哪几步是子智能体干的。这里把父子关系转成父卡片上
   * 的一行进度，至少让「这个工具正在派子智能体做什么」可见。
   */
  private readonly parentById = new Map<string, string>()
  /** 已经在父卡片上报过「开始」的子调用，避免 content_start 与 tool_use_complete 报两次。 */
  private readonly announcedChildren = new Set<string>()
  /** 尚未收到 tool_result 的工具调用，按开始顺序。末尾即最内层。 */
  private readonly openCalls: string[] = []
  /** 上一次报过的 status.state，同一状态不重复刷进度行。 */
  private lastReportedState = ''
  /** 已报错但还没等到收尾帧的错误文案，见 onError。 */
  /** 当前那行压缩进度是不是轮次级的 —— 只有轮次级的要自己清。 */
  private compactingIsRunLevel = false
  private pendingError: string | null = null
  private nextToolIndex = 0
  /** 本轮是否产出过可见正文或工具活动，决定 done 之前要不要补错误。 */
  private sawActivity = false

  constructor(private readonly now: () => number = Date.now) {}

  get hadActivity(): boolean {
    return this.sawActivity
  }

  /**
   * 本轮还有没有发出去、没等到结果的工具调用。
   *
   * 用来判断「这一轮的静默是不是正常的」：工具执行期间引擎一帧都不发，一次评测、
   * 批量分析动辄几十分钟，平台那边的空闲计时会直接把这一轮判死。见 channel.ts 的
   * 保活帧。
   */
  get hasOpenCalls(): boolean {
    return this.openCalls.length > 0
  }

  /** 把一条 DataAgent 事件翻成零或多条出站帧。 */
  map(msg: ServerMessage): OutboundFrame[] {
    switch (msg.type) {
      case 'content_start':
        return this.onContentStart(msg)
      case 'content_delta':
        return this.onContentDelta(msg)
      case 'tool_use_complete':
        return this.onToolUseComplete(msg)
      case 'tool_result':
        return this.onToolResult(msg)
      case 'thinking':
        return this.onThinking(msg)
      case 'permission_request':
        return this.onPermissionRequest(msg)
      case 'message_complete':
        return this.onMessageComplete(msg)
      case 'error':
        return this.onError(msg)
      case 'status':
        return this.onStatus(msg)
      // 纯状态/无关帧：状态由平台自己的 run 生命周期表达，不需要占一帧。
      case 'connected':
      case 'pong':
      case 'external_user_message':
      case 'permission_mode_changed':
      case 'api_retry':
      case 'system_notification':
      // team_* 由 `teamWatcher` 轮询 `~/.data-agent/teams/` 后**广播给所有
      // 会话**，与本轮、本会话都没有关系。转发进来等于把别的会话的团队动静记到这一轮
      // 的事件流里，比丢掉更糟。task_update 在 1.4.9 镜像里没有任何发出点。
      case 'team_update':
      case 'team_created':
      case 'team_deleted':
      case 'task_update':
      case 'session_title_updated':
        return []
      default:
        return []
    }
  }

  private onContentStart(msg: ServerMessage): OutboundFrame[] {
    if (msg.blockType !== 'tool_use') return []
    const toolUseId = str(msg.toolUseId)
    const toolName = str(msg.toolName)
    if (!toolUseId) return []

    // 工具块一开始就占一个 index 并发出 id+name，让工作台立刻渲染出卡片；
    // 参数留到 tool_use_complete 一次性补齐（见 onToolUseComplete 的说明）。
    const index = this.allocIndex(toolUseId)
    if (toolName) this.toolNameById.set(toolUseId, toolName)
    this.toolStartedAt.set(toolUseId, this.now())
    this.openCalls.push(toolUseId)
    this.sawActivity = true
    return [
      { kind: 'toolDelta', index, callId: toolUseId, name: toolName || 'tool' },
      ...this.announceChild(toolUseId, str(msg.parentToolUseId), toolName),
    ]
  }

  /**
   * 子调用开始时，在父卡片上补一行进度。
   *
   * 只在父调用确实是本轮见过的调用时才报：`parentToolUseId` 指向上一轮或别处的
   * 调用时，报出去的进度会挂到一张不存在的卡片上，白白产生一条事件。
   */
  private announceChild(
    toolUseId: string,
    parentId: string,
    toolName: string,
  ): OutboundFrame[] {
    if (!parentId || parentId === toolUseId) return []
    this.parentById.set(toolUseId, parentId)
    if (!this.toolIndexById.has(parentId)) return []
    if (this.announcedChildren.has(toolUseId)) return []
    this.announcedChildren.add(toolUseId)
    return [
      { kind: 'progress', callId: parentId, message: `子智能体调用 ${toolName || 'tool'}` },
    ]
  }

  private onContentDelta(msg: ServerMessage): OutboundFrame[] {
    const text = str(msg.text)
    if (text) {
      this.sawActivity = true
      return [{ kind: 'chunk', content: text }]
    }
    // `toolInput` 是模型逐段吐出的 JSON 片段，可能在 content_block_stop 时整体
    // 解析失败（DataAgent 会退回 assistant 消息重发完整入参）。转发半截 JSON 只会
    // 让工作台的参数面板显示乱码，因此这里丢弃，参数以 tool_use_complete 为准。
    return []
  }

  private onToolUseComplete(msg: ServerMessage): OutboundFrame[] {
    const toolUseId = str(msg.toolUseId)
    const toolName = str(msg.toolName) || 'tool'
    if (!toolUseId) return []

    const argumentsText = jsonText(msg.input)
    this.toolNameById.set(toolUseId, toolName)
    this.sawActivity = true

    const known = this.toolIndexById.get(toolUseId)
    if (known === undefined) {
      // 没走过 content_start：DataAgent 在流式解析失败时会从 assistant 消息补发
      // 这条事件。此时卡片还不存在，用完整的 tool 帧一次建好。
      this.allocIndex(toolUseId)
      this.toolStartedAt.set(toolUseId, this.now())
      this.openCalls.push(toolUseId)
      return [
        { kind: 'tool', callId: toolUseId, name: toolName, arguments: argumentsText },
        ...this.announceChild(toolUseId, str(msg.parentToolUseId), toolName),
      ]
    }
    // 卡片已由 content_start 建好，只补参数；一次性发完整 JSON，不发流式碎片。
    return [
      { kind: 'toolDelta', index: known, argumentsDelta: argumentsText },
      ...this.announceChild(toolUseId, str(msg.parentToolUseId), toolName),
    ]
  }

  private onToolResult(msg: ServerMessage): OutboundFrame[] {
    const toolUseId = str(msg.toolUseId)
    if (!toolUseId) return []
    const isError = msg.isError === true
    const text = truncate(flattenToolOutput(msg.content), TOOL_RESULT_MAX_CHARS)
    const startedAt = this.toolStartedAt.get(toolUseId)
    this.toolStartedAt.delete(toolUseId)
    this.closeCall(toolUseId)
    this.sawActivity = true

    return [
      {
        kind: 'toolResult',
        callId: toolUseId,
        ok: !isError,
        ...(isError ? { error: text || '工具执行失败' } : { result: text }),
        latencyMs: startedAt === undefined ? 0 : Math.max(0, this.now() - startedAt),
      },
      ...this.announceChildDone(toolUseId, isError),
    ]
  }

  /** 子调用收尾时，在父卡片上补一行结论。 */
  private announceChildDone(toolUseId: string, isError: boolean): OutboundFrame[] {
    const parentId = this.parentById.get(toolUseId)
    this.parentById.delete(toolUseId)
    this.announcedChildren.delete(toolUseId)
    if (!parentId || !this.toolIndexById.has(parentId)) return []
    const name = this.toolNameById.get(toolUseId) || 'tool'
    return [
      {
        kind: 'progress',
        callId: parentId,
        message: isError ? `子智能体 ${name} 执行失败` : `子智能体 ${name} 完成`,
      },
    ]
  }

  private closeCall(toolUseId: string): void {
    const at = this.openCalls.lastIndexOf(toolUseId)
    if (at >= 0) this.openCalls.splice(at, 1)
  }

  /**
   * 轮次状态 → 一行进度。
   *
   * 只报 `compacting`：这是唯一一个「界面看着卡住、其实引擎在干活」的状态，
   * 也是平台侧完全看不到的一个。其余状态平台自己就有更准的表达——
   * `permission_pending` 有审批卡、`tool_executing` / `streaming` 有工具卡与正文流、
   * `idle` 有 run 生命周期，再报一遍只是噪音。
   *
   * 有工具在跑就挂到最内层那张卡片上（信息离现场更近），没有就报**轮次级**的
   * （P1-A-2）。此前没有工具在跑时直接丢掉——而压缩恰恰常发生在两次工具调用
   * 之间，正是最需要它的时候。
   *
   * 轮次级那行要自己清：它不挂在任何一张会结束的卡片上。所以离开 `compacting`
   * 时补一帧空消息。挂在卡片上的那行不用清，卡片自己会收尾。
   */
  /**
   * 引擎报错。**不就地收尾**——本轮的用量在紧随其后的那一帧上。
   *
   * 引擎的 `result` 分支是这么发的（1.4.9 镜像 `ws/handler.ts` 里核过，
   * 两帧在同一个数组里同一次返回）：
   *
   * ```ts
   * // 错误和完成消息都发送
   * return [
   *   { type: 'error', message: resultMessage, code: 'CLI_ERROR' },
   *   { type: 'message_complete', usage },
   * ]
   * ```
   *
   * 在 error 处就收尾的话，后面那帧没有在途轮次可归属，`usage` 直接丢掉——失败
   * 的轮次于是不计预算，反复失败就能绕过上限。
   *
   * 一轮里报两次错以第一条为准：后面的多半是同一个故障的回声，而平台只收得下
   * 一条错误文案。
   */
  private onError(msg: ServerMessage): OutboundFrame[] {
    if (this.pendingError === null) this.pendingError = errorText(msg)
    return []
  }

  private onMessageComplete(msg: ServerMessage): OutboundFrame[] {
    const usage = withUsage(msg.usage)
    const error = this.takePendingError()
    return [error === null ? { kind: 'done', ...usage } : { kind: 'error', error, ...usage }]
  }

  /** 取走待收尾的错误文案，没有则返回 null。 */
  takePendingError(): string | null {
    const error = this.pendingError
    this.pendingError = null
    return error
  }

  /** 报过错但还没等到收尾帧。调用方据此挂一个超时兜底。 */
  get awaitingCompletion(): boolean {
    return this.pendingError !== null
  }

  private onStatus(msg: ServerMessage): OutboundFrame[] {
    const state = str(msg.state)
    // 报错之后引擎回到 idle 却没补 message_complete —— CLI 起不来、消息没发出去
    // 这些路径都是这样（镜像里逐个看过：它们跟的是 `status: idle`，不是
    // `message_complete`）。那些路径本来就没有用量，就地收尾即可。
    //
    // 必须排在下面的去重之前：idle 很可能与上一次报过的状态相同，被去重掉的话
    // 这一轮就永远挂着了。
    if (state === 'idle') {
      const error = this.takePendingError()
      if (error !== null) return [{ kind: 'error', error }]
    }
    const previous = this.lastReportedState
    if (state === previous) return []
    this.lastReportedState = state

    if (state === 'compacting') {
      const callId = this.openCalls[this.openCalls.length - 1] ?? null
      this.compactingIsRunLevel = callId === null
      return [{ kind: 'progress', callId, message: '正在压缩上下文…' }]
    }
    if (previous === 'compacting' && this.compactingIsRunLevel) {
      this.compactingIsRunLevel = false
      return [{ kind: 'progress', callId: null, message: '' }]
    }
    return []
  }

  private onThinking(msg: ServerMessage): OutboundFrame[] {
    const text = str(msg.text)
    if (!text) return []
    this.sawActivity = true
    return [{ kind: 'thinking', content: text }]
  }

  private onPermissionRequest(msg: ServerMessage): OutboundFrame[] {
    const requestId = str(msg.requestId)
    if (!requestId) return []
    const toolName = str(msg.toolName) || 'tool'
    const description = str(msg.description)
    const paramsText = truncate(jsonText(msg.input, 2), APPROVAL_PARAMS_MAX_CHARS)

    const payload: Record<string, unknown> = {
      request_id: requestId,
      tool_name: toolName,
      severity: severityOf(msg.risk),
      summary: description || `${toolName} 需要授权后才能执行`,
      created_at_ms: this.now(),
    }
    if (paramsText && paramsText !== '{}') payload.params_text = paramsText
    const structured = structuredParams(toolName, msg.input)
    if (structured) payload.params = structured
    return [{ kind: 'approval', payload }]
  }

  private allocIndex(toolUseId: string): number {
    const existing = this.toolIndexById.get(toolUseId)
    if (existing !== undefined) return existing
    const index = this.nextToolIndex++
    this.toolIndexById.set(toolUseId, index)
    return index
  }
}

// ── 辅助函数 ────────────────────────────────────────────────

function str(value: unknown): string {
  return typeof value === 'string' ? value : ''
}

/** 有用量就给 `{ usage }`，没有就给空对象，便于用展开语法拼进 done 帧。 */
function withUsage(raw: unknown): { usage?: TurnUsage } {
  const usage = normalizeUsage(raw)
  return usage ? { usage } : {}
}

/**
 * 把 DataAgent 的 `message_complete.usage` 规范成平台口径。
 *
 * 上游 `TokenUsage` 声明了四个字段，但真正的生产点（`src/server/ws/handler.ts` 的
 * `result` 分支）只填 `input_tokens` / `output_tokens`，两个 cache 字段目前恒为空。
 * 这里仍按可选处理：`cache_read_tokens` 落到平台的 `cached_tokens`（只记录、不计入
 * 预算），`cache_creation_tokens` 不并入任何一项——它不是「被折价复用的 input」，
 * 并进去会把同一批 token 数两遍。
 *
 * 已知偏差：上游的 `input_tokens` 来自 Agent SDK 的 result 消息，按 Anthropic 惯例
 * **不含**缓存命中部分，因此缓存命中多的会话预算会略微少算。要修得等上游把 cache
 * 字段真正填上，bridge 侧无法凭空补出来。
 */
export function normalizeUsage(raw: unknown): TurnUsage | undefined {
  if (!raw || typeof raw !== 'object') return undefined
  const source = raw as Record<string, unknown>
  return {
    input_tokens: nonNegativeInt(source.input_tokens),
    output_tokens: nonNegativeInt(source.output_tokens),
    cached_tokens: nonNegativeInt(source.cache_read_tokens),
  }
}

/** 计费字段的防御性取值：非数、负数、小数一律收敛成非负整数。 */
function nonNegativeInt(value: unknown): number {
  const num = typeof value === 'number' ? value : Number(value)
  if (!Number.isFinite(num) || num <= 0) return 0
  return Math.floor(num)
}

/**
 * DataAgent 的风险分级 → 平台审批卡片的 severity。
 *
 * 引擎侧 `permission_request.risk.level` 只有两档（`src/server/ws/events.ts`）：
 * `high` 是删除、调网络这类需要用户拍板的操作，`review` 是值得看一眼的其余操作。
 * 平台的分级是 INFO / LOW / MEDIUM / HIGH / CRITICAL（`schemas/agent_event.py`）。
 *
 * 不带 `risk` 的请求报 MEDIUM：老版本引擎没有这个字段，凭空报 HIGH 会让所有卡片
 * 看起来都很吓人，报 LOW 又会把真高危的淹掉。MEDIUM 也是平台的缺省值。
 */
function severityOf(risk: unknown): string {
  if (!risk || typeof risk !== 'object') return 'MEDIUM'
  const level = (risk as Record<string, unknown>).level
  return level === 'high' ? 'HIGH' : 'MEDIUM'
}

function errorText(msg: ServerMessage): string {
  const message = str(msg.message)
  const code = str(msg.code)
  if (message && code) return `${message} (${code})`
  return message || code || '引擎返回未知错误'
}

/** `JSON.stringify` 的安全版：循环引用或不可序列化时退回字符串形式。 */
/**
 * 交互型工具的结构化入参，不适用或超限时返回 `null`。
 *
 * 返回的是引擎发来的原文对象——前端据此渲染表单，用户的答案回来后由 channel 侧用
 * 缓存的这份原文拼 `updatedInput`（见 `channel.ts` 的 `approvalInput`），
 * 所以这里不做任何字段裁剪。
 */
export function structuredParams(
  toolName: string,
  input: unknown,
): Record<string, unknown> | null {
  if (!STRUCTURED_PARAMS_TOOLS.has(toolName)) return null
  if (!input || typeof input !== 'object' || Array.isArray(input)) return null
  let serialized: string
  try {
    serialized = JSON.stringify(input) ?? ''
  } catch {
    return null
  }
  if (!serialized || serialized === '{}') return null
  if (Buffer.byteLength(serialized, 'utf8') > STRUCTURED_PARAMS_MAX_BYTES) return null
  return input as Record<string, unknown>
}

export function jsonText(value: unknown, indent = 0): string {
  if (value === undefined || value === null) return '{}'
  if (typeof value === 'string') return value
  try {
    return JSON.stringify(value, null, indent) ?? '{}'
  } catch {
    return String(value)
  }
}

/**
 * 把 `tool_result.content` 拍平成文本。
 *
 * DataAgent 把 CLI 的 tool_result 块原样透传，content 可能是字符串、
 * Anthropic 风格的 `[{type:'text',text}]` 数组，或任意对象。
 */
export function flattenToolOutput(content: unknown): string {
  if (content === undefined || content === null) return ''
  if (typeof content === 'string') return content
  if (Array.isArray(content)) {
    const parts: string[] = []
    for (const item of content) {
      if (typeof item === 'string') {
        parts.push(item)
        continue
      }
      if (item && typeof item === 'object') {
        const text = (item as Record<string, unknown>).text
        if (typeof text === 'string') {
          parts.push(text)
          continue
        }
      }
      parts.push(jsonText(item))
    }
    return parts.join('\n')
  }
  if (typeof content === 'object') {
    const text = (content as Record<string, unknown>).text
    if (typeof text === 'string') return text
  }
  return jsonText(content)
}

export function truncate(text: string, maxChars: number): string {
  if (text.length <= maxChars) return text
  return `${text.slice(0, maxChars)}\n…(truncated)`
}
