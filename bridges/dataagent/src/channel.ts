/**
 * tunnel `chat.request` ⇄ DataAgent session 的双向映射。
 *
 * 一条 tunnel 请求 = DataAgent 一轮对话：把消息拼成 `user_message` 发进
 * session，随后把该 session 推来的 `ServerMessage` 经 TurnMapper 翻成
 * `chat.response.*` 帧回传，直到 `message_complete` / `error` 收尾。
 *
 * 会话映射、断线重连、心跳、串行队列一律复用 DataAgent 自带的
 * `adapters/common/*`（镜像里就在隔壁目录），与飞书 / 微信 / 钉钉三个 adapter
 * 同构；bridge 只负责协议翻译。
 */

import * as fs from 'node:fs'
import * as path from 'node:path'
import { enqueue } from '../common/chat-queue.js'
import { AdapterHttpClient } from '../common/http-client.js'
import { restoreStoredSessionBinding } from '../common/session-recovery.js'
import { SessionStore } from '../common/session-store.js'
import { WsBridge, type ServerMessage } from '../common/ws-bridge.js'
import { normalizeAnswers, sendPermissionResponse } from './approvalResponse.js'
import { BackgroundTaskTracker } from './backgroundTasks.js'
import type { BridgeConfig } from './config.js'
import { TurnMapper, type OutboundFrame, type TurnUsage } from './eventMapper.js'
import { resolveSessionRuntime } from './provisioner.js'
import {
  applySessionPermissionMode,
  applySessionRuntimeConfig,
  createEngineSession,
  mapApprovalLevel,
  type ApplyControlResult,
} from './sessionControl.js'
import {
  chatIdFor,
  extractContent,
  resolveApprovalTimeoutMs,
  sanitizeSegment,
  toWsUrl,
} from './session.js'
import type { ApprovalDecisionPayload, ChatRequest, TunnelClient } from './tunnelClient.js'

const LOG_PREFIX = '[staffos]'

/**
 * 退出时给平台的收尾原因。
 *
 * 平台把 `chat.response.error` 落成 run 的 `failed`（`agent_event_emitter.run_error`
 * → `_finalize(status='failed')`），并顺带把本轮推到 in_progress 的黑板任务收掉。
 * 平台的 RunStatus 里没有「interrupted」这一档，`failed` 是最接近的——重点是**别留在
 * running**：卡住的 run 会一直占着会话，也会污染成功率统计。
 */
export const SHUTDOWN_REASON = '实例正在重启，本轮已中断'
const PLATFORM = 'staffos'

const APPROVAL_TIMEOUT_MS = resolveApprovalTimeoutMs()

/**
 * 引擎报错后等收尾帧的上限。
 *
 * 引擎正常会在同一次返回里把 `error` 与 `message_complete` 一起发出来，间隔是
 * 毫秒级；3 秒是给「进程正在死」这类情况留的余量，不是给正常路径用的。
 */
const ERROR_SETTLE_TIMEOUT_MS = 3_000

/**
 * 工具执行期间的保活周期。
 *
 * 平台放弃一条流的静默上限是 600s（`CHAT_STREAM_IDLE_TIMEOUT_S`），取 60s 是留足
 * 余量：断连重连、缓冲丢帧都不至于攒够那 600s。
 */
const KEEPALIVE_INTERVAL_MS = 60_000

/**
 * 单轮保活的时长上限。
 *
 * 真正的兜底是引擎自己的 `ActiveTurnWatchdog`（平台把它放宽到了 3600s，见
 * `runtime_registry` 的 `DATA_AGENT_TURN_STALL_TIMEOUT_MS`）。这里再压一道，是为了
 * 万一引擎那侧的看门狗也没生效时，bridge 不至于用保活帧把一条早就废掉的轮次
 * 永远吊在平台上。
 */
const KEEPALIVE_MAX_MS = 4 * 60 * 60_000

/** 一轮对话的在途状态。 */
type ActiveTurn = {
  requestId: string
  traceId: string
  chatId: string
  mapper: TurnMapper
  /** 轮次结束时 resolve，让串行队列放行下一条请求。 */
  finish: () => void
  finished: boolean
  /** 本轮尚未有结论的审批 requestId。 */
  pendingApprovals: Set<string>
  /** 引擎报错后等收尾帧的兜底定时器，见 syncErrorTimeout。 */
  errorTimer?: ReturnType<typeof setTimeout>
  /** 引擎自发开的一轮（后台任务完成后的汇报），没有对应的平台 chat.request。 */
  pushed?: boolean
  /** 轮次收尾时 resolve。pushed turn 不进串行队列，靠它让下一条平台请求等到位。 */
  done?: Promise<void>
  /** 轮次开始时刻，用于给保活帧封顶（见 KEEPALIVE_MAX_MS）。 */
  startedAt: number
}

/**
 * 开 pushed turn 要用的会话坐标。
 *
 * 自发轮次没有 `chat.request` 可以照抄，平台那边要靠这两个 id 才能找到是哪条会话、
 * 该记在谁头上，所以每轮把它们留一份。
 */
type PushContext = {
  workspaceId: string
  sessionKey: string
  traceId: string
  model: string
}

export class StaffOSChannel {
  private readonly httpClient: AdapterHttpClient
  private readonly bridge: WsBridge
  private readonly sessionStore: SessionStore
  /** chatId → 当前在途轮次。DataAgent 一个 session 同时只跑一轮。 */
  private readonly activeTurns = new Map<string, ActiveTurn>()
  /** 审批 requestId → 所属 chatId，供 approval.decision 回投。 */
  private readonly approvalChat = new Map<string, string>()
  /**
   * 审批 requestId → 引擎发来的工具入参原文，供交互型工具回传答案时拼 `updatedInput`。
   *
   * 存在这一侧而不是让前端把整个 input 传回来：入参原文是引擎发出的，答案才是用户填
   * 的，两者混在一个请求体里回来就等于允许前端改写引擎的入参。
   */
  private readonly approvalInput = new Map<string, Record<string, unknown>>()
  private readonly approvalTimers = new Map<string, ReturnType<typeof setTimeout>>()
  /** 收到退出信号后置位：不再接新单，见 shutdown()。 */
  private stopping = false
  /** 平台 requestId → chatId，chat.cancel 据此找到要停的 session。 */
  private readonly chatIdByRequest = new Map<string, string>()
  /** 后台任务集合与自发轮次上膛状态，见 backgroundTasks.ts。 */
  private readonly tracker = new BackgroundTaskTracker()
  /** chatId → 最近一次 chat.request 的会话坐标，供 pushed turn 复用。 */
  private readonly pushContext = new Map<string, PushContext>()
  /** 工具执行期间的保活定时器，见 sendKeepalives。 */
  private readonly keepaliveTimer: ReturnType<typeof setInterval>

  constructor(
    private readonly config: BridgeConfig,
    private readonly tunnel: TunnelClient,
  ) {
    this.httpClient = new AdapterHttpClient(config.serverUrl, { platform: PLATFORM })
    this.bridge = new WsBridge(toWsUrl(config.serverUrl), PLATFORM)
    this.sessionStore = new SessionStore()
    this.keepaliveTimer = setInterval(() => this.sendKeepalives(), KEEPALIVE_INTERVAL_MS)
    this.keepaliveTimer.unref?.()
  }

  stop(): void {
    clearInterval(this.keepaliveTimer)
    for (const timer of this.approvalTimers.values()) clearTimeout(timer)
    this.approvalTimers.clear()
    this.approvalInput.clear()
    this.bridge.destroy()
  }

  /**
   * 给正在执行工具的轮次各发一帧保活。
   *
   * 工具执行期间引擎一帧都不发：`Bash` 跑一小时、`TaskOutput` 阻塞等后台任务，隧道上
   * 都是纯静默。平台那边 600s 没帧就放弃这一轮，孤儿处置再补一刀 `chat.cancel`，
   * 引擎收到就 force-kill CLI——2026-09-10 线上实测，一次跑了十分钟的评测就是这么
   * 没的（详见 docs/后台任务运行可见与自动汇报.md）。
   *
   * **只在有未完成的工具调用时发**：模型自己流式输出时本来就有帧，那时候的长时间
   * 静默是真出问题了，不该由 bridge 替它撒谎。
   */
  private sendKeepalives(): void {
    const now = Date.now()
    for (const turn of this.activeTurns.values()) {
      if (turn.finished || !turn.mapper.hasOpenCalls) continue
      if (now - turn.startedAt > KEEPALIVE_MAX_MS) continue
      this.tunnel.sendKeepalive(turn.requestId, turn.traceId)
    }
  }

  /**
   * 优雅退出：不再接新单，把在跑的轮次交代清楚，再让调用方关隧道。
   *
   * 不这么做的话，滚动更新期间正在跑的 run 会**永远卡在 running**——平台是靠
   * `chat.response.done` / `.error` 收尾的，进程一走这两帧都不会再来，而实例侧也
   * 没有别的信号告诉平台「这一轮没了」。
   *
   * 顺序是有讲究的：
   *
   * 1. 先置 `stopping`，此后到达的 `chat.request` 直接回错误而不是开新轮——
   *    退出中的进程再开一轮，只会多一条注定收不了尾的 run
   * 2. 对每条在跑的会话发 `stop_generation`，让引擎那边别再算下去（引擎是独立进程，
   *    bridge 退出不会带走它；不打招呼的话它会把这一轮跑完，算的 token 却没人认领）
   * 3. 逐轮补一帧 `chat.response.error`，平台据此把 run 落成 failed 而不是留在 running
   *
   * 返回收尾了多少轮，调用方用它决定要不要等排水。
   */
  shutdown(reason: string): number {
    this.stopping = true
    const chatIds = [...this.activeTurns.keys()]
    for (const chatId of chatIds) {
      // 引擎侧先刹车，再回帧。反过来的话平台已经把 run 判死，引擎还在烧 token。
      try {
        this.bridge.sendStopGeneration(chatId)
      } catch (err) {
        console.warn('%s 退出时通知引擎停止失败 chat=%s: %s', LOG_PREFIX, chatId, err)
      }
      this.completeTurn(chatId, { kind: 'error', error: reason })
    }
    this.stop()
    return chatIds.length
  }

  // ── tunnel → DataAgent ────────────────────────────────────

  async handleChatRequest(req: ChatRequest): Promise<void> {
    if (this.stopping) {
      // 退出中再开一轮，只会多一条注定收不了尾的 run。让平台立刻看到失败并重投。
      this.tunnel.sendError(req.requestId, req.traceId, SHUTDOWN_REASON)
      return
    }
    const chatId = chatIdFor(req)
    // 同一 chatId 串行：DataAgent session 一次只跑一轮，队列保证第 N 轮的
    // message_complete 到齐后才发第 N+1 轮的 user_message。
    await enqueue(chatId, () => this.runTurn(chatId, req))
  }

  async handleChatCancel(requestId: string): Promise<void> {
    const chatId = this.chatIdByRequest.get(requestId)
    if (!chatId) return
    console.log('%s 取消请求 %s', LOG_PREFIX, requestId)
    // 先解开在等的审批再叫停：引擎停在 waiting_permission 时是阻塞在
    // permission_response 上的，stop_generation 到不了那个等待点。不先回
    // 一个结论的话，取消过的轮次依旧会挂到 APPROVAL_TIMEOUT_MS 才收场。
    for (const approvalId of [...(this.activeTurns.get(chatId)?.pendingApprovals ?? [])]) {
      this.bridge.sendPermissionResponse(chatId, approvalId, false)
      this.settleApproval(approvalId, 'expired')
    }
    this.bridge.sendStopGeneration(chatId)
  }

  /** 平台下发的审批结论：回投给 DataAgent 解除 agent 阻塞，并回一帧结论。 */
  async handleApprovalDecision(payload: ApprovalDecisionPayload): Promise<void> {
    const approvalId = String(payload.request_id ?? '')
    if (!approvalId) {
      console.warn('%s 审批结论缺少 request_id', LOG_PREFIX)
      return
    }
    const chatId = this.approvalChat.get(approvalId)
    if (!chatId) {
      console.warn('%s 审批 %s 已无对应会话，忽略', LOG_PREFIX, approvalId.slice(0, 8))
      return
    }

    const approved = String(payload.decision ?? '').toLowerCase() === 'approve'
    // 平台的 scope=similar 表示"同类放行"，对应 DataAgent 的持久化规则 'always'；
    // exact（缺省）只放行这一次，不传 rule。
    const scope = String(payload.scope ?? '').toLowerCase()
    const rule = approved && scope === 'similar' ? 'always' : undefined

    // 交互型工具（AskUserQuestion）的答案：拼回引擎自己发来的入参原文，作为
    // `updatedInput` 随放行一起回去，工具结果里才有用户的选择。
    const answers = approved ? normalizeAnswers(payload.answers) : null
    const updatedInput = answers
      ? { ...(this.approvalInput.get(approvalId) ?? {}), answers }
      : undefined

    const sent = sendPermissionResponse(
      this.bridge, chatId, approvalId, approved, rule, updatedInput,
    )
    this.settleApproval(
      approvalId,
      sent ? (approved ? 'approved' : 'denied') : 'expired',
      scope,
      answers ?? undefined,
    )
  }

  // ── 轮次执行 ──────────────────────────────────────────────

  private async runTurn(chatId: string, req: ChatRequest): Promise<void> {
    // 会话坐标每轮刷新：pushed turn 没有自己的 chat.request，只能沿用最近一次的。
    this.pushContext.set(chatId, {
      workspaceId: req.workspaceId,
      sessionKey: req.sessionKey,
      traceId: req.traceId,
      model: req.model,
    })
    const content = extractContent(req.messages)
    if (!content) {
      this.tunnel.sendDone(req.requestId, req.traceId)
      return
    }

    const ready = await this.ensureSession(chatId, req)
    if (!ready) {
      this.tunnel.sendError(req.requestId, req.traceId, 'DataAgent 会话建立失败')
      return
    }

    // 模型与审批档位都要在发消息之前就位，且顺序不能反：配置变化可能重启这条会话的
    // CLI，抢在重启完成前把消息发进去，这一轮要么丢要么落在旧 CLI 上。
    // 就位失败就中止本轮 —— 用户明确选了模型/档位，拿旧配置静默作答正是要修的问题。
    const configured = await this.applySessionConfig(chatId, req)
    if (!configured.ok) {
      this.tunnel.sendError(req.requestId, req.traceId, configured.reason)
      return
    }

    if (req.noReply) {
      // 上下文注入：消息照常进会话，但平台立刻放行，不等也不转发回复。
      this.bridge.sendUserMessage(chatId, content)
      this.tunnel.sendDone(req.requestId, req.traceId)
      return
    }

    // pushed turn 不进 enqueue 的串行队列（它由引擎发起，不经过 handleChatRequest），
    // 所以这里要自己让路：直接建 turn 会把它从 activeTurns 里挤掉，那一轮的收尾帧
    // 再也无人认领，平台侧只能挂到 90s 孤儿宽限。
    await this.awaitPushedTurn(chatId)

    const done = new Promise<void>((resolve) => {
      const turn: ActiveTurn = {
        requestId: req.requestId,
        traceId: req.traceId,
        chatId,
        mapper: new TurnMapper(),
        finish: resolve,
        finished: false,
        pendingApprovals: new Set(),
        startedAt: Date.now(),
      }
      this.activeTurns.set(chatId, turn)
      this.chatIdByRequest.set(req.requestId, chatId)
    })

    if (!this.bridge.sendUserMessage(chatId, content)) {
      this.completeTurn(chatId, { kind: 'error', error: 'DataAgent 会话未就绪，消息未送达' })
      return
    }
    await done
  }

  /**
   * 把本轮的模型与审批档位按**会话**下发给引擎。
   *
   * 旧做法两者都没做对：模型改的是引擎全局的 active provider（并发会话互相覆盖，
   * 而且对已在跑的 CLI 根本不生效）；审批档位干脆没下发过，`approval_level` 解析
   * 出来就没人消费。现在两者都走会话级控制消息。
   *
   * **下发即返回，不等回帧**。引擎没有为这两条消息设计确认帧：
   * `permission_mode_changed` 只在 CLI 自己上报模式时才广播（引擎
   * `ws/handler.ts` 里唯一的发出点），不是对 `set_permission_mode` 的应答。
   * 等待换不来确认，只会给每一轮加一个超时。
   *
   * 不等也是安全的：引擎的 `handleUserMessage()` 开头就
   * `await waitForRuntimeTransitionBeforeUserTurn()`，本轮消息会排在这条会话
   * 尚未完成的运行时切换之后。重复下发同样安全，两个 handler 都自带去重
   * （`prevOverride` 全等则直接 return；`currentMode === mode` 则直接 return），
   * 不会白白重启一次 CLI。
   */
  private async applySessionConfig(
    chatId: string,
    req: ChatRequest,
  ): Promise<ApplyControlResult> {
    const mode = mapApprovalLevel(req.approvalLevel)
    const resolved = await resolveSessionRuntime(this.config, req.model)
    if (!resolved.ok) return { ok: false, reason: resolved.reason }
    // 两者都没指定：平台把选择权留给引擎自身设置，一个请求都不必发。
    if (!mode && !resolved.runtime) return { ok: true }

    const sessionId = this.bridge.getSessionId(chatId)
    if (!sessionId) return { ok: false, reason: 'DataAgent 会话未绑定，配置无法下发' }

    const current = await this.readSessionPermissionMode(sessionId)

    // 审批档位排在模型前面：进入 bypassPermissions 会重启 CLI，先做完再改模型，
    // 免得两次重启叠在一起。
    if (mode && mode !== current) {
      const applied = await applySessionPermissionMode(this.config.serverUrl, sessionId, mode, {
        waitForSettle: false,
      })
      if (!applied.ok) {
        return { ok: false, reason: `切换审批档位到 ${mode} 失败：${applied.reason}` }
      }
    }

    // 模型不做本地比较：`/api/sessions/:id` 不返回当前模型（唯一带 `status.model`
    // 的是 `/:id/inspection`，那条要读 transcript、技能和斜杠命令，为一次比较去调
    // 它不划算）。引擎自己会去重，照发即可。
    if (resolved.runtime) {
      const applied = await applySessionRuntimeConfig(
        this.config.serverUrl,
        sessionId,
        {
          providerId: resolved.runtime.providerId,
          modelId: resolved.runtime.modelId,
          ...(req.effort ? { effortLevel: req.effort } : {}),
        },
        { waitForSettle: false },
      )
      if (!applied.ok) {
        return { ok: false, reason: `切换到模型 ${resolved.runtime.modelId} 失败：${applied.reason}` }
      }
    }
    return { ok: true }
  }

  /**
   * 读引擎侧这条会话当前的审批档位。
   *
   * 以引擎为准而不是在 bridge 里记账：bridge 重启、会话被恢复、用户从 DataAgent
   * 自己的界面改过档位，任何一种都会让本地账本失真，而失真的方向是「以为已经设过了
   * 就不再下发」——正好是最难查的那种静默失效。读不到就返回 undefined：该发的照发。
   *
   * `permissionMode` 是 `GET /api/sessions/:id` 的**顶层**字段。这里曾经按
   * `detail.status.permissionMode` 读，那是另一条路由（`/:id/inspection`）的形状，
   * 结果恒为 undefined——判断永远走「变了」分支。实机核对过响应字段：
   * `id / title / createdAt / modifiedAt / messageCount / turnCount / projectPath /
   * projectRoot / workDir / workDirExists / permissionMode / messages`。
   */
  private async readSessionPermissionMode(sessionId: string): Promise<string | undefined> {
    try {
      const detail = (await this.httpClient.getSession(sessionId)) as
        | { permissionMode?: unknown }
        | null
      return typeof detail?.permissionMode === 'string' ? detail.permissionMode : undefined
    } catch (err) {
      console.warn('%s 读会话 %s 审批档位失败，按未知处理: %s', LOG_PREFIX, sessionId, err)
      return undefined
    }
  }

  /** 绑定 chatId ↔ DataAgent sessionId：先试恢复既有会话，失败再建新的。 */
  private async ensureSession(chatId: string, req: ChatRequest): Promise<boolean> {
    const onServerMessage = (msg: ServerMessage) => this.onServerMessage(chatId, msg)

    const restored = await restoreStoredSessionBinding({
      chatId,
      bridge: this.bridge,
      sessionStore: this.sessionStore,
      httpClient: this.httpClient,
      onServerMessage,
      logPrefix: LOG_PREFIX,
    })
    if (restored) return true

    const workDir = this.resolveWorkDir(req)
    try {
      ensureDir(workDir)
      // 档位必须在建会话这一步给：新会话还没有会话文件，建完再下发会被引擎的
      // `appendSessionMetadata()` 静默丢掉，第一轮就按引擎默认档位跑
      // （详见 `createEngineSession` 的说明）。
      const sessionId = await createEngineSession(
        this.config.serverUrl,
        workDir,
        mapApprovalLevel(req.approvalLevel),
      )
      // 换了 session 就等于换了引擎进程上下文：旧 session 里的后台任务已经随它走了，
      // 集合留着只会让平台一直显示「运行中」，过期的膛还可能开出一轮空的自发汇报。
      this.tracker.forget(chatId)
      this.sessionStore.set(chatId, sessionId, workDir)
      this.bridge.connectSession(chatId, sessionId)
      this.bridge.onServerMessage(chatId, onServerMessage)
      const opened = await this.bridge.waitForOpen(chatId)
      if (!opened) {
        console.error('%s 会话 %s 连接超时', LOG_PREFIX, sessionId)
        return false
      }
      console.log('%s chat=%s 绑定新会话 %s (workDir=%s)', LOG_PREFIX, chatId, sessionId, workDir)
      return true
    } catch (err) {
      console.error('%s 创建会话失败: %s', LOG_PREFIX, err)
      return false
    }
  }

  /**
   * 会话工作目录：`<workspace>/<session_key>`。
   *
   * 平台在 system prompt 里告诉 agent 本次会话的专属目录（见后端
   * `session_artifacts.session_dir_prompt`），那是一条**绝对路径**，agent 照着写
   * 就落在平台要找的地方。cwd 只管相对路径写入，把它设成一条会话一个目录是为了
   * 两件事：本轮相对路径写的东西不与别的会话混在一起，以及清会话时整个目录可以
   * 直接删掉（见后端 `dataagent_session._remove_work_dirs`）。
   *
   * **cwd 与平台的产物目录并不总是同一个**：工作台链路两边都是 `session_id`，
   * 对得上；调度链路 `session_key` 是 `dispatch-<session_id>`，有群时提示语更是
   * 指向 `group/<workspace_id>/`。那两种情况下相对路径写出来的文件靠平台的
   * workspace 根兜底浅扫捞回（`dispatch/orchestrator._skip_root_sweep_dir` 不会
   * 跳过 `dispatch-*`），不是靠 cwd 对齐。
   */
  private resolveWorkDir(req: ChatRequest): string {
    const root = this.config.defaultWorkDir
    const key = sanitizeSegment(req.sessionKey)
    return key ? path.join(root, key) : root
  }

  // ── DataAgent → tunnel ────────────────────────────────────

  /**
   * 能开出一轮 pushed turn 的首帧。
   *
   * 只认真正带内容的帧：`message_complete` / `error` 打头说明这是上一轮的尾巴，
   * 拿它开一轮只会产出一条空 run；`status` 这类纯状态帧同理。
   */
  private static readonly PUSH_OPENING_TYPES = new Set([
    'content_start',
    'content_delta',
    'thinking',
    'tool_use_complete',
    'tool_result',
    'permission_request',
  ])

  /**
   * 尝试为引擎自发的一轮开一个 turn。
   *
   * 三个条件缺一不可（见 `backgroundTasks.ts` 的说明）：本会话跟踪的后台任务刚报过
   * 终态、上一轮是引擎自己正常收尾的、当前这帧确实带内容。
   */
  private tryOpenPushedTurn(chatId: string, msg: ServerMessage): ActiveTurn | undefined {
    if (this.stopping) return undefined
    if (!StaffOSChannel.PUSH_OPENING_TYPES.has(msg.type)) return undefined
    if (!this.tracker.canOpenPushedTurn(chatId)) return undefined

    const ctx = this.pushContext.get(chatId)
    if (!ctx) {
      // 没有会话坐标就无从告诉平台这一轮属于谁。bridge 重启后第一轮之前会走到这里。
      console.warn('%s chat=%s 有自发轮次但缺少会话坐标，丢弃', LOG_PREFIX, chatId)
      return undefined
    }

    this.tracker.disarm(chatId)
    const pushId = crypto.randomUUID()
    const remaining = this.tracker.snapshot(chatId)
    console.log(
      '%s chat=%s 引擎自发一轮，push=%s（仍在跑的后台任务 %d 个）',
      LOG_PREFIX, chatId, pushId, remaining.length,
    )

    // 报备必须在任何一帧内容之前发出：平台要先把 pushId 注册进路由表，晚一步
    // 后面的帧就都成孤儿了。同一条 WebSocket 保序，这里发出即先到。
    this.tunnel.sendPushBegin(pushId, ctx.traceId, {
      workspace_id: ctx.workspaceId,
      session_key: ctx.sessionKey,
      model: ctx.model,
      reason: 'background_task',
    })

    let finish: () => void = () => {}
    const done = new Promise<void>((resolve) => {
      finish = resolve
    })
    const turn: ActiveTurn = {
      requestId: pushId,
      traceId: ctx.traceId,
      chatId,
      mapper: new TurnMapper(),
      finish,
      finished: false,
      pendingApprovals: new Set(),
      pushed: true,
      done,
      startedAt: Date.now(),
    }
    this.activeTurns.set(chatId, turn)
    this.chatIdByRequest.set(pushId, chatId)
    return turn
  }

  /**
   * 等这条会话上在跑的 pushed turn 收尾。
   *
   * 上限取得比审批超时（{@link APPROVAL_TIMEOUT_MS}，默认 240s）大一档：自发轮次
   * 里照样可能弹审批卡，让它把该等的等完，而不是等到一半把用户消息插进去。真的超时
   * 就把那一轮就地判失败——平台那边留一条 failed 的 run，总好过让用户这条消息一直
   * 发不出去。
   */
  private async awaitPushedTurn(chatId: string): Promise<void> {
    const turn = this.activeTurns.get(chatId)
    if (!turn?.pushed || !turn.done) return
    const limit = APPROVAL_TIMEOUT_MS > 0 ? APPROVAL_TIMEOUT_MS + 60_000 : 300_000
    let timer: ReturnType<typeof setTimeout> | undefined
    const expired = new Promise<'expired'>((resolve) => {
      timer = setTimeout(() => resolve('expired'), limit)
    })
    console.log('%s chat=%s 平台请求等待在跑的自发轮次收尾', LOG_PREFIX, chatId)
    const outcome = await Promise.race([turn.done.then(() => 'done' as const), expired])
    if (timer) clearTimeout(timer)
    if (outcome === 'expired') {
      console.warn('%s chat=%s 自发轮次 %s 超时未收尾，就地判失败', LOG_PREFIX, chatId, turn.requestId)
      this.completeTurn(chatId, { kind: 'error', error: '后台汇报轮次超时未收尾' })
    }
  }

  private onServerMessage(chatId: string, msg: ServerMessage): void {
    // 任务生命周期与轮次无关：后台任务多半是在**没有在途轮次**的那几十分钟里结束的，
    // 放在 activeTurns 判断之后就永远收不到终态，集合会一直挂着一条跑完的任务。
    this.tracker.ingest(chatId, msg)

    let turn = this.activeTurns.get(chatId)
    if (!turn) {
      // 引擎自发开的一轮（后台任务跑完后的汇报）就落在这里：它没有平台 requestId，
      // 由 bridge 现造一个并向平台报备，之后与普通轮次走同一条路。
      turn = this.tryOpenPushedTurn(chatId, msg)
      if (!turn) {
        // 其余情况是上一轮收尾后的迟到帧：没有 replyTo 可用，平台侧也会当孤儿丢弃
        // （并回一帧 chat.cancel 让引擎收手），这里直接忽略。
        return
      }
    }

    if (msg.type === 'permission_request') {
      const approvalId = typeof msg.requestId === 'string' ? msg.requestId : ''
      if (approvalId) this.trackApproval(turn, approvalId, msg.input)
    }

    for (const frame of turn.mapper.map(msg)) {
      if (frame.kind === 'done' || frame.kind === 'error') {
        this.completeTurn(chatId, frame, true)
        return
      }
      this.emit(turn, frame)
    }
    this.syncErrorTimeout(turn)
  }

  /**
   * 引擎报了错但还没补收尾帧时，挂一个兜底定时器。
   *
   * `TurnMapper` 收到 `error` 不再就地收尾——用量在紧随其后的 `message_complete`
   * 上（见 `onError`）。代价是多了一个窗口：那一帧要是永远不来（引擎进程没了、
   * WS 断了），这一轮就挂在这儿，平台那边 run 卡在 running。
   *
   * 正常情况下这个定时器一次都不会烧到：两帧是引擎同一次返回的，间隔是毫秒级。
   */
  private syncErrorTimeout(turn: ActiveTurn): void {
    const awaiting = turn.mapper.awaitingCompletion
    if (awaiting && !turn.errorTimer) {
      turn.errorTimer = setTimeout(() => {
        const error = turn.mapper.takePendingError() ?? '引擎报错后未收尾'
        console.warn('%s chat=%s 报错后 %dms 未收尾，就地结束本轮', LOG_PREFIX, turn.chatId, ERROR_SETTLE_TIMEOUT_MS)
        this.completeTurn(turn.chatId, { kind: 'error', error })
      }, ERROR_SETTLE_TIMEOUT_MS)
    } else if (!awaiting && turn.errorTimer) {
      clearTimeout(turn.errorTimer)
      turn.errorTimer = undefined
    }
  }

  private emit(turn: ActiveTurn, frame: OutboundFrame): void {
    const { requestId, traceId } = turn
    switch (frame.kind) {
      case 'chunk':
        this.tunnel.sendChunk(requestId, traceId, frame.content)
        return
      case 'thinking':
        this.tunnel.sendThinking(requestId, traceId, frame.content)
        return
      case 'tool':
        this.tunnel.sendTool(requestId, traceId, {
          callId: frame.callId,
          name: frame.name,
          arguments: frame.arguments,
        })
        return
      case 'toolDelta':
        this.tunnel.sendToolDelta(requestId, traceId, {
          index: frame.index,
          ...(frame.callId ? { callId: frame.callId } : {}),
          ...(frame.name ? { name: frame.name } : {}),
          ...(frame.argumentsDelta ? { argumentsDelta: frame.argumentsDelta } : {}),
        })
        return
      case 'toolResult':
        this.tunnel.sendToolResult(requestId, traceId, {
          callId: frame.callId,
          ok: frame.ok,
          ...(frame.result ? { result: frame.result } : {}),
          ...(frame.error ? { error: frame.error } : {}),
          latencyMs: frame.latencyMs,
        })
        return
      case 'approval':
        this.tunnel.sendApproval(requestId, traceId, frame.payload)
        return
      case 'progress':
        // 走直通帧而不是专用帧：平台的 tunnel 协议没有进度帧，
        // agent_event 的 `progress` 流是后端认的落点（→ tool.progress 事件）。
        this.tunnel.sendAgentEvent(requestId, traceId, 'progress', {
          toolCallId: frame.callId,
          message: frame.message,
        })
        return
      case 'done':
      case 'error':
        // 收尾帧由 completeTurn 统一处理，不走这里。
        return
    }
  }

  /**
   * @param engineEnded 这一轮是不是引擎自己结束的（`message_complete` 到了）。
   *   `false` 表示平台侧强行收的场（退出、超时、会话未就绪）——那种情况下引擎往往
   *   还在跑，后面还会陆续吐帧，不能拿它们开一轮自发汇报，见 backgroundTasks.ts。
   */
  private completeTurn(
    chatId: string,
    frame:
      | { kind: 'done'; usage?: TurnUsage }
      | { kind: 'error'; error: string; usage?: TurnUsage },
    engineEnded = false,
  ): void {
    const turn = this.activeTurns.get(chatId)
    if (!turn || turn.finished) return
    turn.finished = true
    if (turn.errorTimer) clearTimeout(turn.errorTimer)
    this.activeTurns.delete(chatId)
    this.chatIdByRequest.delete(turn.requestId)

    // 轮次结束但还挂着审批：卡片再等下去也等不到结论了，标为失效。
    for (const approvalId of [...turn.pendingApprovals]) {
      this.settleApproval(approvalId, 'expired')
    }

    this.tracker.noteTurnEnd(chatId, engineEnded)

    // 后台任务快照跟着收尾帧走：轮次边界是这个集合唯一会变的时刻（任务启动在轮内、
    // 任务结束触发下一轮），所以每轮各带一份，平台不必再开一条推送通道就能一直知道
    // 「还有几个任务在后台跑」。空数组也要带——那正是「都跑完了，撤掉横幅」的信号。
    const extra = {
      background_tasks: this.tracker.snapshot(chatId),
      ...(frame.usage ? { usage: frame.usage } : {}),
    }

    if (frame.kind === 'error') {
      // 用量跟着 error 帧一起走：失败的轮次一样烧了 token，不带上的话反复失败
      // 就能绕过预算上限。后端的 run_error 同样按 done 的口径取数。
      this.tunnel.sendError(turn.requestId, turn.traceId, frame.error, extra)
    } else {
      // 用量必须跟着收尾帧走：平台只在 chat.response.done 这一帧取数记进 AgentRun，
      // 会话预算再按 run 聚合。缺了它，挂预算的会话已用量恒为 0，门禁形同虚设。
      this.tunnel.sendDone(turn.requestId, turn.traceId, extra)
    }
    turn.finish()
  }

  // ── 审批 ──────────────────────────────────────────────────

  private trackApproval(turn: ActiveTurn, approvalId: string, input: unknown): void {
    turn.pendingApprovals.add(approvalId)
    this.approvalChat.set(approvalId, turn.chatId)
    if (input && typeof input === 'object' && !Array.isArray(input)) {
      this.approvalInput.set(approvalId, input as Record<string, unknown>)
    }

    if (APPROVAL_TIMEOUT_MS <= 0) return
    this.approvalTimers.set(
      approvalId,
      setTimeout(() => {
        console.warn('%s 审批 %s 超时未决，按拒绝处理', LOG_PREFIX, approvalId.slice(0, 8))
        // 先解除引擎阻塞再通知平台：DataAgent 在 waiting_permission 期间暂停了
        // 自己的轮次看门狗，没人回 permission_response 这一轮会一直挂着。
        this.bridge.sendPermissionResponse(turn.chatId, approvalId, false)
        this.settleApproval(approvalId, 'expired')
      }, APPROVAL_TIMEOUT_MS),
    )
  }

  /** 回一帧审批结论并清掉跟踪状态；重复调用是幂等的。 */
  private settleApproval(
    approvalId: string,
    status: string,
    scope?: string,
    answers?: Record<string, string>,
  ): void {
    const timer = this.approvalTimers.get(approvalId)
    if (timer) {
      clearTimeout(timer)
      this.approvalTimers.delete(approvalId)
    }
    this.approvalInput.delete(approvalId)
    const chatId = this.approvalChat.get(approvalId)
    if (!chatId) return
    this.approvalChat.delete(approvalId)

    const turn = this.activeTurns.get(chatId)
    if (!turn || !turn.pendingApprovals.delete(approvalId)) return

    const payload: Record<string, unknown> = { request_id: approvalId, status }
    if (scope) payload.scope = scope
    // 答案跟着结论一起回：平台把它落进 approval.resolved 事件，刷新页面后卡片仍能
    // 回显用户当时填了什么，否则只剩一个"已批准"。
    if (answers) payload.answers = answers
    this.tunnel.sendApproval(turn.requestId, turn.traceId, payload)
  }
}

// ── 辅助函数 ────────────────────────────────────────────────

function ensureDir(dir: string): void {
  fs.mkdirSync(dir, { recursive: true })
}
