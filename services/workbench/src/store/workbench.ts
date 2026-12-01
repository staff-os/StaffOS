// Business store for the workbench: sessions, bound AI-employee instances,
// available resources (models/skills/KBs), message sending (SSE) and history
// replay. Ported from staffos-portal/src/stores/workbench.ts (Pinia) to
// Zustand. The streamed AgentRun state lives in the separate agentRun store;
// this store owns the session/message envelope around it.
import { create } from 'zustand'
import { ApiError, api } from '@/lib/api'
import { projectApi, type Project } from '@/lib/projectApi'
import { getCurrentProjectId, setCurrentProjectId } from '@/lib/projectScope'
import { startAgentChatStream } from '@/lib/sse'
import { useAgentRunStore } from '@/store/agentRun'
import {
  declineGroupStream,
  fetchSessionDispatchRuns,
  resumeDispatchStream,
  startDispatchStream,
  type DispatchCandidate,
  type DispatchDecisionType,
  type DispatchEvent,
  type DispatchGroupPlan,
  type DispatchStreamOptions,
} from '@/agentos/dispatch/dispatchApi'

// Abort handles for the in-flight chat SSE fetches, keyed by session id.
// Module-level (not store state) because they're imperative resources, not
// render state. abortCurrentRun() uses them to tear down the local fetch
// immediately so the loop closes without waiting for the backend; sendMessage
// owns each handle's lifecycle. Keyed by session because several sessions may
// stream at once — a single handle would let one session's stop button kill
// another session's stream.
const chatAborts = new Map<string, AbortController>()

// Snapshots of streaming sessions' live views, taken when the user switches away
// from a session whose stream is still running. The backend persists the agent
// reply only at run end, so a refetch mid-stream returns no run to replay;
// caching the in-memory view lets switchSession restore the in-flight run (and
// avoid duplicating the prompt bubble) when the user returns to that session.
// Keyed by session: any number of sessions can be streaming in the background.
const streamingViewCaches = new Map<string, {
  messages: WorkbenchMessage[]
  currentRunId: string | null
  sessionRunIds: string[]
  dispatchWorkspaceId: string | null
}>()

// True when a fetch rejection is the result of our own AbortController.abort()
// (user cancel) rather than a real network/stream failure — so we don't log it.
function isAbortError(e: unknown): boolean {
  return e instanceof DOMException && e.name === 'AbortError'
}

export type SessionKind = 'agent' | 'dispatch'

/**
 * 消费一条调度流。start 与 confirm 共用：确认门放行后接着流的是同一套事件，
 * 两处各写一遍解析必然漂移。
 *
 * agent 那一路直接喂 agentRun store —— 调度流说的是和单聊完全一样的 AgentEvent
 * 协议，所以工具卡、思考过程、计划、产物全部沿用既有渲染，不需要平行实现一套。
 */
async function consumeDispatchStream(
  sessionId: string,
  run: (opts: DispatchStreamOptions) => Promise<unknown>,
  objective: string,
): Promise<void> {
  const get = useWorkbenchStore.getState
  const set = useWorkbenchStore.setState
  const runStore = useAgentRunStore.getState()

  let activeRunId: string | null = null
  let failureReason: string | null = null

  const ac = new AbortController()
  chatAborts.set(sessionId, ac)
  set((s) => ({
    streamingSessions: s.streamingSessions.includes(sessionId)
      ? s.streamingSessions
      : [...s.streamingSessions, sessionId],
    // 这条会话又开了一条流 —— 用户在这儿说话了，回音就得回到他眼前，哪怕上一轮
    // 已经把台面交给了群。放在这里而不是 startDispatch 的某个分支：新建与复用会话
    // 走的是两条路，摘静音的时机却只有「又开始流了」这一个。
    dispatchHandedOff: s.dispatchHandedOff.filter((id) => id !== sessionId),
  }))

  const onDispatchEvent = (ev: DispatchEvent) => {
    switch (ev.type) {
      case 'decided':
        // 直接放行执行的那一路。用户没被要求选人，但纠错权要一直在手边 ——
        // 这条记录撑起执行期的「换人」出口。needs_confirm 现在恒为 false（后端不
        // 再停确认门，见 orchestrator.route_of），保留分支只为回放历史 run。
        if (ev.needs_confirm) break
        // 通用助手自己接下了、或者这一轮先反问：都没有「交给谁」这回事，别渲染
        // 成「已交给 0 位员工」。老 run 没有 route 字段，仍按 chosen_ids 判断。
        if (ev.route === 'self' || ev.route === 'clarify') break
        if (!ev.chosen_ids?.length) break
        set({
          dispatchAssignment: {
            sessionId,
            objective,
            chosenIds: ev.chosen_ids,
            reason: ev.reason,
            candidates: ev.candidates,
          },
        })
        break
      case 'confirm_required':
        set({
          dispatchGate: {
            runId: ev.dispatch_run_id,
            sessionId,
            objective,
            decision: ev.decision,
            chosenIds: ev.chosen_ids,
            coordinatorId: ev.coordinator_id,
            confidence: ev.confidence,
            reason: ev.reason,
            candidates: ev.candidates,
            groupPlan: ev.group_plan ?? null,
          },
          dispatchAssignment: null,
          dispatchFallback: null,
          dispatchGroup: null,
        })
        break
      case 'workspace_ready':
        // 群建好了——单聊只是临时载体，升级后即完成使命。当前窗口直接切到群聊，
        // 单聊从会话列表删除（§7-3 修订：不再两处都保留）。
        // 这里只做状态设置与 run 收尾；视图切换 + 删除单聊由 AgentOSApp 的
        // useEffect 监听 dispatchGroup.workspaceId 变化来触发。
        set((s) => ({
          dispatchWorkspaceId: ev.workspace_id,
          dispatchGroup: {
            sessionId,
            runId: ev.dispatch_run_id,
            workspaceId: ev.workspace_id,
            plan: s.dispatchGroup?.plan ?? null,
          },
          // 收尾单聊里的 run：不断流，只是本地视图收尾（同 handOffToGroup）。
          dispatchHandedOff: s.dispatchHandedOff.includes(sessionId)
            ? s.dispatchHandedOff
            : [...s.dispatchHandedOff, sessionId],
          streamingSessions: s.streamingSessions.filter((id) => id !== sessionId),
        }))
        {
          const rid = get().currentSessionId === sessionId
            ? get().currentRunId
            : streamingViewCaches.get(sessionId)?.currentRunId ?? null
          if (rid) useAgentRunStore.getState().markDetached(rid)
        }
        break
      case 'clarify':
        // 停在反问上：不摆卡（用户要做的就是回一句话，输入框本来就在那儿），但
        // 上一轮可能留着的卡要清掉 —— 那些卡说的是「已经定好交给谁」，跟眼下这句
        // 「我还得再问一下」摆在一起是自相矛盾的。
        set({
          dispatchGate: null,
          dispatchAssignment: null,
          dispatchFallback: null,
          dispatchGroup: null,
        })
        break
      case 'self_takeover':
        // 用户选了「先不建群，你继续帮我理一理」：没有群，也就没有成功卡
        set({ dispatchGroup: null, dispatchWorkspaceId: null })
        break
      case 'failed':
        set({
          dispatchGate: null,
          dispatchAssignment: null,
          dispatchFallback: {
            sessionId,
            objective,
            message: ev.message,
            candidates: ev.candidates ?? [],
          },
        })
        break
      case 'done':
      case 'cancelled':
        set({ dispatchGate: null, dispatchAssignment: null })
        break
    }
  }

  try {
    await run({
      signal: ac.signal,
      onAgentEvent: (ev) => {
        // 台面已经交给群了：流照读（断了后端就把这一轮判成取消），但不再往这条
        // 单聊里写 —— 委派、汇总在群里看，两边同时长内容只会让人分不清看哪边。
        if (get().dispatchHandedOff.includes(sessionId)) return
        if (!activeRunId) {
          activeRunId = ev.run_id
          if (get().currentSessionId === sessionId) {
            set({ currentRunId: ev.run_id })
          } else {
            const cache = streamingViewCaches.get(sessionId)
            if (cache) streamingViewCaches.set(sessionId, { ...cache, currentRunId: ev.run_id })
          }
        }
        runStore.ingest(ev)
      },
      onDispatchEvent,
      onError: (err) => {
        if (!isAbortError(err)) {
          failureReason = err instanceof Error ? err.message : String(err)
          console.error('Dispatch stream error', err)
        }
      },
    })
  } catch (e) {
    if (!isAbortError(e)) {
      failureReason = e instanceof Error ? e.message : String(e)
      console.error('Dispatch stream failed', e)
    }
  } finally {
    if (chatAborts.get(sessionId) === ac) chatAborts.delete(sessionId)
    set((s) => ({ streamingSessions: s.streamingSessions.filter((id) => id !== sessionId) }))
    streamingViewCaches.delete(sessionId)
    // 一个事件都没到：请求根本没落到编排上（鉴权、组织上下文、后端不可用）。
    // 后端的 failed 事件已覆盖「编排跑起来但失败」，所以这里只处理连不上的情况。
    if (!activeRunId && !ac.signal.aborted && !get().dispatchFallback) {
      set({
        dispatchFallback: {
          sessionId,
          objective,
          message: failureReason
            ? `自动分派没能开始：${failureReason}`
            : '自动分派服务暂时不可用，请稍后重试',
          candidates: [],
        },
      })
    }
    void get().fetchSessions()
  }
}

/**
 * 调度停在确认门上：由谁来做还需要用户点头（低置信度，或要多人协作）。
 * 不用工具审批那套 —— 那条路的结论要发回引擎解除阻塞，确认门的结论只回后端。
 */
export interface DispatchGate {
  runId: string
  sessionId: string
  objective: string
  decision: DispatchDecisionType
  chosenIds: string[]
  coordinatorId: string | null
  confidence: number
  reason: string
  candidates: DispatchCandidate[]
  /** 建群方案。老 run 回放时为 null，此时卡退化成原来的候选点选形态。 */
  groupPlan: DispatchGroupPlan | null
}

/**
 * 群已经建好：单聊里那张建群成功卡。
 *
 * 「升级后的会话两处都保留」（已决策 §7-3）里**单聊那一处**的落点 —— 用户顺着
 * 「我刚才跟助手说的那件事」回来，看得到发生了什么、群叫什么、谁在里面，并一键
 * 跳回群。群同时也在办公室列表里，那是另一处。
 */
export interface DispatchGroup {
  sessionId: string
  runId: string
  /** 建群完成前为 null：卡在确认那一刻就摆出来，让用户知道正在建。 */
  workspaceId: string | null
  plan: DispatchGroupPlan | null
}

/**
 * 调度没问就直接开干了：谁在做、为什么是他。执行期常驻，给用户一个「换人」出口。
 *
 * 「不让用户选」的正确形态是把选择权后置，不是拿掉 —— 决策错了得有地方纠。
 */
export interface DispatchAssignment {
  sessionId: string
  objective: string
  chosenIds: string[]
  reason: string
  candidates: DispatchCandidate[]
}

/**
 * 调度失败但候选已召回：让用户一键点选，而不是把他丢回「自己去翻员工列表」。
 * 这条兜底路径是有意保留的 —— 分派是提效功能，不该变成死路。
 */
export interface DispatchFallback {
  /** 承载它的任务会话；换会话后这张卡不该跟着串台。 */
  sessionId: string
  objective: string
  message: string
  candidates: DispatchCandidate[]
}
export interface WorkbenchSession {
  id: string
  title: string
  status: string
  /** agent = 绑定 AI 员工的单聊；dispatch = 统一工作入口的任务会话（不绑实例）。 */
  kind?: SessionKind
  instance_id: string | null
  skill_config: string[]
  kb_config: string[]
  model_override: string | null
  effort_override: string | null
  last_message_at: string | null
  last_message_preview: string | null
  message_count: number
  created_at: string
  instance_display_name?: string | null
  instance_avatar_url?: string | null
  instance_theme_color?: string | null
  project_id?: string | null
  /** 这条会话升级出来的协作群。非空即「已升级为群聊」，左栏据此打角标。 */
  group_workspace_id?: string | null
  /** 会话 token 硬上限。null = 无预算，此时 used 恒为 0、exhausted 恒为 false。 */
  budget_tokens?: number | null
  budget_tokens_used?: number
  /** 派生量（used >= budget_tokens）。调高预算后自己就变回 false。 */
  budget_exhausted?: boolean
  /** 预算被移除过。移除是单向的，据此把「设置预算」置灰。 */
  budget_removed?: boolean
  /** 建会话那一刻这个 AI 员工的配置版本。任务会话与存量会话为空。 */
  agent_config_version?: number | null
  /**
   * 这条会话还有没收尾的 run（含停在审批门上的）。后端按库里的 run 状态算，
   * 与「谁在看」无关 —— 本端的 streamingSessions 只活在当前页面里，刷新即失忆。
   * 盖不住引擎的后台任务：那种任务一丢进后台当前轮次就收尾了。
   */
  running?: boolean
  /** 该员工当前的配置版本。 */
  agent_config_current_version?: number | null
  /** 配置在本会话开始之后变过。提示用，不是错误 —— 会话照常能发消息。 */
  agent_config_drifted?: boolean
}

export interface WorkbenchMessage {
  id: string
  sender_type: string
  sender_name: string
  content: string
  created_at: string
  files?: { id: string; name: string }[]
  run_id?: string | null
}

// agent 沙箱里的一个文件（列目录结果的最小子集）。`path` 为相对 pod /root 的
// 沙箱路径，可直接喂给 /workbench/files/download 端点。
export interface SandboxFile {
  name: string
  size: number | null
  path: string
}

export interface BindableInstance {
  id: string
  name: string
  status: string
  runtime: string
  tunnel_connected: boolean
  display_name?: string | null
  avatar_url?: string | null
  theme_color?: string | null
  description?: string | null
  agent_description?: string | null
  style?: string | null
  /** 当前用户在该员工上的角色；guest 表示来自组织内共享，只读。 */
  my_role?: string | null
  /** 该员工是否开启了组织内共享。 */
  shared?: boolean
  /** 该员工是否参与自动路由（关闭时不进调度候选池，仍可手动选中对话）。 */
  auto_dispatch_enabled?: boolean
  /** 平台下发的内置员工（与用户按同一模板自建的实例区分开）。 */
  is_builtin?: boolean
  /**
   * 是不是通用助手本体。左栏「我的助理」下那一项、以及「新会话」的落点都认它。
   * 判定在后端（`workbench_service.list_bindable_instances`）—— 前端不认 slug。
   */
  is_general_assistant?: boolean
}

export type WorkbenchStatus = 'unprovisioned' | 'provisioning' | 'ready' | 'error'
export type InstanceConnectionStatus = 'unknown' | 'ready' | 'connecting' | 'offline'
// 取值对齐 qwenpaw 的 ToolExecutionLevel，透传到 request_context.approval_level：
// smart 低风险自动放行、off 从不询问、strict 每个工具调用都要审批。
export type ApprovalLevel = 'smart' | 'off' | 'strict'

/**
 * 审批决策的送达结果。审批是阻塞性交互，失败原因必须原样带到卡片上：
 * 后端对「run 已结束」「AI 员工未连接」给的是不同的可读 message，压成一个布尔量
 * 就等于把线上唯一的定位线索丢掉。
 */
export interface ApprovalSubmitResult {
  ok: boolean
  message?: string
}

/** is_default = 组织默认模型（管理端「模型」页设置），后端已把它排在首位。 */
interface ModelOption { provider: string; model: string; is_default?: boolean }
interface KbOption { id: string; name: string; description?: string }
interface SkillOption { slug: string; name: string; description?: string; category?: string }
interface InstanceConfig { model: string | null; skill_config: string[]; kb_config: string[] }

interface WorkbenchState {
  workbenchStatus: WorkbenchStatus
  workspaceId: string | null
  instanceId: string | null

  availableInstances: BindableInstance[]
  sessions: WorkbenchSession[]
  currentSessionId: string | null
  pendingInstanceId: string | null

  // 项目（工作空间）作用域。currentProjectId 决定所有资源查询的可见范围，
  // 实际下发靠 lib/api 注入的 X-Project-Id 请求头。
  projects: Project[]
  currentProjectId: string | null

  messages: WorkbenchMessage[]
  /** 会话历史消息正在加载中（切换会话后到 API 返回前为 true）。 */
  messagesLoading: boolean
  // Sessions with an in-flight stream. Each stream belongs to the session that
  // started it, and several can run at once (the engine queues per session), so
  // this is a set rather than a single flag: streaming affordances (loading
  // bubble, stop button, send guard) must key off the viewed session, otherwise
  // an unrelated session shows a bogus "outputting" state — or worse, refuses
  // to send — while another session streams in the background.
  streamingSessions: string[]
  // 本端**没在流、但确实还在跑**的会话：刷新之后接手回来的那些（见
  // adoptLiveRun）。与 streamingSessions 分开记 —— 运行态的展示要认它，而
  // 「本端是不是正持有一条流」的判断不能认，否则 usePushedRunWatch 会把自己的
  // 发现循环挡在门外，跟随一断就再也接不回来。
  adoptedLiveRuns: string[]
  currentRunId: string | null
  sessionRunIds: string[]
  // 当前会话 AI 员工沙箱里 agent 生成的文件（供右侧「文件」面板展示与下载）。
  // 产物事件只覆盖 write_file/edit_file 工具，exec 写出的文件靠列目录兜底。
  sandboxFiles: SandboxFile[]
  currentUser: {
    id: string
    name: string
    avatar_url: string | null
    org_role: string | null
    is_super_admin: boolean
    current_org_id: null
  } | null

  // composer 下拉的唯一模型来源。智能体级模型配置已下线，模型统一由管理端
  // 「模型」页维护。
  availableModels: ModelOption[]
  availableKbs: KbOption[]
  availableSkills: SkillOption[]

  pendingModel: string | null
  pendingEffort: string | null
  pendingSkillSlugs: string[]
  pendingKbIds: string[]
  /** 还没建会话时暂存的 token 预算。预算只能在创建时挂上，所以它不像其它三项
   *  那样「建完再 PUT 一次」，而是直接进 POST /workbench/sessions 的 body。 */
  pendingBudget: number | null

  // Files uploaded but not yet sent with a message.
  pendingFiles: { id: string; name: string }[]

  // 工具审批档位（qwenpaw ToolExecutionLevel：smart/off/strict）。放在 store 而不是
  // composer 的局部 state，是因为发送有两条入口（composer 与 assistant-ui 的 onNew），
  // 走参数透传必然漏掉其中一条。
  approvalLevel: ApprovalLevel

  instanceConnectionStatus: InstanceConnectionStatus

  /**
   * 每位 AI 员工「现在能不能对话」。列表页（智能体列表 / 会话列表）用它画状态点，
   * 与进了会话之后锁输入框的 instanceConnectionStatus 同一套后端判定，两处不会打脸。
   * 没探到的实例不在表里，视图按 unknown 处理（不画点，不误报离线）。
   */
  instanceStatuses: Record<string, InstanceConnectionStatus>

  // 全局调度（统一工作入口）。三者互斥：在等确认 / 已定人正在做 / 已失败可点选。
  dispatchGate: DispatchGate | null
  dispatchAssignment: DispatchAssignment | null
  dispatchFallback: DispatchFallback | null
  /** 建群成功卡。与上面三者一样按会话隔离，换会话不跟着串台。 */
  dispatchGroup: DispatchGroup | null
  // 这条会话建出来的协作群。用于「跳转到群聊」与群聊顶部的退回入口。
  // 不再据它硬切视图 —— 那会让用户以为刚才那条单聊没了。
  dispatchWorkspaceId: string | null
  // 一轮调度是否在飞。会话可能还没建好（首轮要先 createSession），视图靠它立刻切到
  // 通用助手，否则会先闪一下当前预选员工的脸。
  dispatchStarting: boolean
  /**
   * 已经把台面交给群聊的任务会话 —— 用户点了「跳转到群聊」。
   *
   * 群才是这件事往下走的主场，单聊里再跟着刷一遍委派与汇总只会让人分不清该看哪边。
   * 这里**不断流**：断流会被后端当成客户端离开（``orchestrator`` 收到
   * ``CancelledError`` 就把 run 标 cancelled），活也就跟着停了。流照读，只是从这条
   * 会话的视图里摘出去 —— 跳转之前的记录留着，跳转之后的进展只在群里长。
   */
  dispatchHandedOff: string[]

  // actions
  fetchStatus: () => Promise<WorkbenchStatus>
  provision: () => Promise<void>
  /** 拉项目列表并校准当前作用域（本地作用域失效时回落默认项目）。 */
  fetchProjects: () => Promise<void>
  /** 切换项目：清空跟项目走的资源与会话，再并发重拉。 */
  switchProject: (projectId: string) => Promise<void>
  fetchAvailableInstances: () => Promise<void>
  fetchInstanceStatuses: () => Promise<void>
  fetchSessions: () => Promise<void>
  fetchAvailableModels: () => Promise<void>
  fetchAvailableKbs: () => Promise<void>
  fetchAvailableSkills: () => Promise<void>
  fetchCurrentUser: () => Promise<void>
  fetchInstanceConfig: (instId: string) => Promise<InstanceConfig | null>

  fetchSandboxFiles: () => Promise<void>

  createSession: (
    title?: string,
    targetInstanceId?: string | null,
    kind?: SessionKind,
    /** 开局就摆在会话里的消息。留空则清空 —— 新会话默认是空的。 */
    seedMessages?: WorkbenchMessage[],
    /** token 硬上限。只能在这里挂，事后 PUT 会被后端拒掉。 */
    budgetTokens?: number | null,
  ) => Promise<WorkbenchSession | null>
  switchSession: (sessionId: string) => Promise<void>
  /**
   * 把一条**不是本端发起**的 run 收进当前会话的时间线。
   *
   * 智能体的后台任务跑完后，引擎会自己开一轮做汇报（trigger=background_report）。
   * 那一轮没有对应的 `/chat` 请求，本端按轮建立的 SSE 早断了，只能靠轮询发现，
   * 再把 id 补进 sessionRunIds 让 composeItems 渲染出来。
   *
   * 会话已经切走、或这条 run 已经在列表里时是 no-op。
   */
  adoptSessionRun: (sessionId: string, runId: string) => void
  /**
   * 接手一条**还在跑**、但不是本端发起的 run，把它当成当前这一轮。
   *
   * 刷新页面就是这个场景：那一轮由后端的泵接着驱动（见 run_stream_hub），本端
   * 的 SSE 已经断了，只能靠轮询发现它、回放它。放进 currentRunId 而不是
   * sessionRunIds —— 差别是后者只当历史渲染，审批卡点不动、停止按钮也不出现。
   *
   * 一并记进 adoptedLiveRuns（**不是** streamingSessions）：这条会话确实还在
   * 输出，输入框该是停止态，但它不是本端持有的流。混进 streamingSessions 会把
   * usePushedRunWatch 自己的早退条件触发掉 —— 跟随一断就再也接不回来，会话永远
   * 停在「思考中」。收尾时走 releaseLiveRun 摘掉。
   */
  adoptLiveRun: (sessionId: string, runId: string) => void
  /** 接手的那一轮收尾了：把会话从 adoptedLiveRuns 摘掉，输入框回到发送态。 */
  releaseLiveRun: (sessionId: string) => void
  deleteSession: (sessionId: string) => Promise<boolean>
  renameSession: (sessionId: string, title: string) => Promise<boolean>

  /** 开一条待发起会话。传 null 表示不预选员工（统一工作入口），只把当前会话挪出视图。 */
  startNewConversation: (instanceId: string | null) => void
  promotePendingSession: () => Promise<string | null>

  setApprovalLevel: (level: ApprovalLevel) => void

  sendMessage: (message: string, files?: { id: string; name: string }[]) => Promise<void>
  /** 起一轮全局调度；当前会话不是任务会话时先建一条。返回承载它的会话 id。 */
  startDispatch: (objective: string) => Promise<string | null>
  /**
   * 确认建群方案：建群、拉人、执行。agentIds 可改选执行者，留空用方案里的人选；
   * note 是「补充说明」，会并入以用户身份发的首条群消息。
   */
  confirmDispatch: (agentIds?: string[], note?: string) => Promise<void>
  /** 方案卡上的「先不建群，你继续帮我理一理」—— 不是取消，助手会接着做完这一轮。 */
  rejectDispatchGate: () => Promise<void>
  /**
   * 「跳转到群聊」：把这件事的台面交给群。单聊停在跳转那一刻，后续进展只在群里长。
   * 不断流 —— 断流等于让后端把这一轮判成取消，活会跟着停。
   */
  handOffToGroup: (sessionId: string) => void
  clearDispatchFallback: () => void
  /** 执行中换人：停掉这一轮，把候选摆出来让用户直接点一位。 */
  reassignDispatch: () => Promise<void>
  /** 打开任务会话时把停在确认门上的那一轮找回来（刷新、换设备后）。 */
  restoreDispatchGate: (sessionId: string) => Promise<void>
  abortCurrentRun: () => Promise<void>
  submitApproval: (
    runId: string,
    requestId: string,
    decision: 'approve' | 'deny',
    scope?: 'exact' | 'similar',
    /** 交互型工具（AskUserQuestion）的作答，问题 → 答案。只在放行时有意义。 */
    answers?: Record<string, string>,
  ) => Promise<ApprovalSubmitResult>
  uploadFile: (file: File) => Promise<{ file_id: string; file_name: string } | null>
  uploadAndAttach: (file: File) => Promise<void>
  removePendingFile: (id: string) => void
  clearPendingFiles: () => void

  applyModel: (model: string) => Promise<void>
  /** 改思考强度。空串 = 清掉，沿用引擎默认。 */
  applyEffort: (effort: string) => Promise<void>
  applySkillSlugs: (slugs: string[]) => Promise<void>
  applyKbIds: (ids: string[]) => Promise<void>
  /** 改 / 移除当前会话的 token 预算。传 null 即移除（单向，之后不能再挂）。
   *
   * 返回错误文案（成功为 null）而不是像 applyModel 那样吞掉：后端的三条约束
   * （不能事后补挂、新上限须大于已用量、移除单向）都是用户要看见的答复，
   * 静默失败会让人以为设成功了。 */
  applyBudget: (tokens: number | null) => Promise<string | null>

  pollInstanceConnection: (
    instId: string,
    opts?: { requireTunnel?: boolean; assumeReady?: boolean },
  ) => void
}

/**
 * 严格模式下把「靠 pod 健康推断出来的 ready」降级为 connecting。
 * 后端的 ready 有两个来源：隧道真的连上，或者 pod 健康 + 状态 running 的推断。
 * 后者在实例装技能反复重启时会误判为可用，消息发出去只会换回「消息未送达」。
 */
export function resolveConnectionStatus(
  raw: InstanceConnectionStatus | undefined,
  tunnelConnected: boolean,
  requireTunnel: boolean,
): InstanceConnectionStatus | undefined {
  return requireTunnel && raw === 'ready' && !tunnelConnected ? 'connecting' : raw
}

/**
 * 输入框是否该锁住。'unknown' 是首次探测前的短暂态，放行以免每次切换会话都闪一下
 * 禁用态。两套 UI（agentos composer 与 assistant-ui thread）共用此判定。
 */
export function isComposerBlocked(status: InstanceConnectionStatus): boolean {
  return status === 'connecting' || status === 'offline'
}

/**
 * 正在查看的会话是否还在输出。后台会话的流不算，它不该影响当前视图。
 *
 * 两个来源：本端持有的流（streamingSessions），以及刷新后接手回来、靠轮询跟着
 * 的那一轮（adoptedLiveRuns）。对用户来说两者没有区别 —— 都是「它还在干活」。
 */
export function isStreamingForCurrent(s: {
  streamingSessions: string[]
  adoptedLiveRuns?: string[]
  currentSessionId: string | null
}): boolean {
  const cur = s.currentSessionId
  if (cur == null) return false
  return s.streamingSessions.includes(cur) || !!s.adoptedLiveRuns?.includes(cur)
}

/**
 * 组件内取「当前会话是否在输出」。返回布尔量而非数组，Object.is 比较稳定，
 * 后台会话开始/结束流不会让当前视图多渲染一次。
 */
export function useStreamingForCurrent(): boolean {
  return useWorkbenchStore(isStreamingForCurrent)
}

/**
 * 离开一个仍在流式的会话时，把它的实时视图存下来，返回时才能恢复那条在跑的 run。
 * 后端只在 run 结束时才持久化 agent 回复，流中途重新拉取拿不到可回放的 run。
 *
 * 每一个「让当前会话离开视图」的入口都必须调它 —— 不只是 switchSession，点「新任务」
 * 走的 startNewConversation 同样会把当前会话挪出视图。
 */
function cacheStreamingView(
  prev: { currentSessionId: string | null; streamingSessions: string[]; messages: WorkbenchMessage[]; currentRunId: string | null; sessionRunIds: string[]; dispatchWorkspaceId: string | null },
  nextSessionId: string | null,
): void {
  const leaving = prev.currentSessionId
  if (!leaving || leaving === nextSessionId) return
  if (!prev.streamingSessions.includes(leaving)) return
  streamingViewCaches.set(leaving, {
    messages: prev.messages,
    currentRunId: prev.currentRunId,
    sessionRunIds: prev.sessionRunIds,
    dispatchWorkspaceId: prev.dispatchWorkspaceId,
  })
}

// Module-scoped polling handle (not part of reactive state).
let connectionPollTimer: ReturnType<typeof setTimeout> | null = null
let connectionPollInstId: string | null = null
// 严格模式：只认「隧道真正连上」的 ready。后端的 ready 还包含「pod 健康」推断，
// 实例装技能反复重启时会误判为可用，用户因此连发多条却都投递失败。一旦真的发生
// 过投递失败就切到严格模式，避免再次放行。
let connectionPollRequireTunnel = false
function stopConnectionPolling() {
  if (connectionPollTimer) {
    clearTimeout(connectionPollTimer)
    connectionPollTimer = null
  }
  connectionPollInstId = null
  connectionPollRequireTunnel = false
}

export const useWorkbenchStore = create<WorkbenchState>((set, get) => ({
  workbenchStatus: 'unprovisioned',
  workspaceId: null,
  instanceId: null,
  availableInstances: [],
  instanceStatuses: {},
  sessions: [],
  currentSessionId: null,
  pendingInstanceId: null,
  projects: [],
  currentProjectId: getCurrentProjectId(),
  messages: [],
  messagesLoading: false,
  streamingSessions: [],
  adoptedLiveRuns: [],
  currentRunId: null,
  sessionRunIds: [],
  sandboxFiles: [],
  currentUser: null,
  availableModels: [],
  availableKbs: [],
  availableSkills: [],
  pendingModel: null,
  pendingEffort: null,
  pendingSkillSlugs: [],
  pendingKbIds: [],
  pendingBudget: null,
  pendingFiles: [],
  // 默认走 off（自动执行）：日常任务里逐个审批工具调用打断感太强，
  // 要收紧的用户在输入框的档位下拉里自行切到 smart / strict。
  approvalLevel: 'off',
  instanceConnectionStatus: 'unknown',
  dispatchGate: null,
  dispatchAssignment: null,
  dispatchFallback: null,
  dispatchGroup: null,
  dispatchStarting: false,
  dispatchWorkspaceId: null,
  dispatchHandedOff: [],

  async fetchStatus() {
    try {
      const res = await api.get<{ status: string; workspace_id: string; instance_id: string }>(
        '/workbench/status',
      )
      const data = res.data
      set({
        workspaceId: data.workspace_id,
        instanceId: data.instance_id,
        workbenchStatus: data.status === 'unprovisioned' ? 'unprovisioned' : 'ready',
      })
      return get().workbenchStatus
    } catch {
      set({ workbenchStatus: 'error' })
      return 'error'
    }
  },

  async provision() {
    set({ workbenchStatus: 'provisioning' })
    try {
      const res = await api.post<{ workspace_id: string; instance_id: string }>(
        '/workbench/provision',
      )
      set({
        workspaceId: res.data.workspace_id,
        instanceId: res.data.instance_id,
        workbenchStatus: 'ready',
      })
    } catch (e) {
      console.error('Workbench provision failed', e)
      set({ workbenchStatus: 'error' })
    }
  },

  async fetchProjects() {
    try {
      // /projects 本身就是 PaginatedResponse，res.data 即数组，不要二次取 .data。
      const res = await projectApi.list({ page_size: 100 })
      const projects = res.data ?? []
      set({ projects })
      // 本地作用域可能指向已删除 / 已失去权限的项目（此时 lib/api 已清掉它），
      // 校准到默认项目，保证左上角永远有个落脚点。
      const current = get().currentProjectId
      if (!projects.length) return
      if (!current || !projects.some((p) => p.id === current)) {
        const fallback = projects.find((p) => p.is_default) ?? projects[0]
        setCurrentProjectId(fallback.id)
        set({ currentProjectId: fallback.id })
      }
    } catch (e) {
      console.error('Failed to fetch projects', e)
    }
  },

  async switchProject(projectId) {
    if (get().currentProjectId === projectId) return
    setCurrentProjectId(projectId)
    // 项目切换是所有资源可见范围的变更：智能体、知识库、会话、案例、决策、交付物
    // 全部跟随。手动清空 store 只能覆盖已知的几个字段，组件内部状态和其他 store
    // 无法触及。整页刷新是最可靠的方式 —— sessionStorage 已写入新 projectId，
    // 刷新后所有组件从新项目作用域重新初始化。
    window.location.reload()
  },

  async fetchAvailableInstances() {
    try {
      const res = await api.get<BindableInstance[]>('/workbench/available-instances')
      set({ availableInstances: res.data ?? [] })
    } catch (e) {
      console.error('Failed to fetch available instances', e)
    }
  },

  async fetchInstanceStatuses() {
    try {
      const res = await api.get<
        { instance_id: string; status: InstanceConnectionStatus }[]
      >('/workbench/instances/connection-statuses')
      const next: Record<string, InstanceConnectionStatus> = {}
      for (const it of res.data ?? []) next[it.instance_id] = it.status
      // 没变就不写回：这条轮询 20s 一轮，无脑 set 会让整棵列表每 20s 白重渲一次。
      const prev = get().instanceStatuses
      const keys = Object.keys(next)
      const same =
        keys.length === Object.keys(prev).length && keys.every((k) => prev[k] === next[k])
      if (!same) set({ instanceStatuses: next })
    } catch (e) {
      // 探不到就保留上一轮结果：一次网络抖动不该把整屏状态点抹成灰的。
      console.warn('Failed to fetch instance statuses', e)
    }
  },

  async fetchSessions() {
    try {
      const res = await api.get<{ sessions: WorkbenchSession[] }>('/workbench/sessions')
      set({ sessions: res.data.sessions ?? [] })
    } catch (e) {
      console.error('Failed to fetch sessions', e)
    }
  },

  async fetchSandboxFiles() {
    const sessionId = get().currentSessionId
    if (!sessionId) {
      set({ sandboxFiles: [] })
      return
    }
    // 任务会话不绑实例，列目录端点无从判断该去哪个沙箱，必然 400。这类会话的
    // 「文件」列表由编排层发出的文件型产物提供（见 useSidePanel），产物那侧的
    // 快照 diff 已经覆盖了 exec 写出的文件，不需要列目录再兜一层。
    if (get().sessions.find((s) => s.id === sessionId)?.kind === 'dispatch') {
      set({ sandboxFiles: [] })
      return
    }
    // 只列会话专属目录（空 path，后端按 runtime 解析为 {root}/workspace/{session_id}）。
    // canvas 目录是 openclaw 的脚手架（index.html 等），不作为用户产物展示；
    // 对话里的 canvas 链接仍可经下载端点取回。目录不存在/实例离线时静默跳过。
    type Listing = { path?: string; items?: { name: string; is_dir: boolean; size: number | null }[] }
    let listing: Listing
    try {
      const res = await api.get<Listing>(
        `/workbench/files?session_id=${encodeURIComponent(sessionId)}&path=`,
      )
      listing = res.data
    } catch {
      return
    }
    // 期间切换了会话则丢弃本次结果，避免污染新会话。
    if (get().currentSessionId !== sessionId) return
    const files: SandboxFile[] = []
    // path 用完整沙箱相对路径，保证与产物 id `file:<relpath>` 的去重约定一致。
    // 使用后端返回的 path 字段（已按 runtime 解析），而非硬编码 .openclaw/workspace。
    const base = listing.path ?? `.openclaw/workspace/${sessionId}`
    for (const it of listing.items ?? []) {
      if (it.is_dir) continue
      files.push({ name: it.name, size: it.size, path: `${base}/${it.name}` })
    }
    set({ sandboxFiles: files })
  },

  async fetchAvailableModels() {
    try {
      const res = await api.get<ModelOption[]>('/workbench/available-models')
      const models = res.data ?? []
      set({ availableModels: models })
      // 待创建会话还没选模型时，预置组织默认模型，让 composer 下拉有个初始选中值。
      // 已有会话读的是 model_override，不受影响。
      const orgDefault = models.find((m) => m.is_default)
      if (orgDefault && !get().pendingModel) set({ pendingModel: orgDefault.model })
    } catch (e) {
      console.error('Failed to fetch available models', e)
    }
  },

  async fetchAvailableKbs() {
    try {
      const res = await api.get<KbOption[]>('/workbench/available-knowledge-bases')
      set({ availableKbs: res.data ?? [] })
    } catch (e) {
      console.error('Failed to fetch available knowledge bases', e)
    }
  },

  async fetchAvailableSkills() {
    try {
      const res = await api.get<SkillOption[]>('/workbench/available-skills')
      set({ availableSkills: res.data ?? [] })
    } catch (e) {
      console.error('Failed to fetch available skills', e)
    }
  },

  async fetchCurrentUser() {
    try {
      const res = await api.get<{
        id: string
        name: string
        avatar_url: string | null
        org_role: string | null
        is_super_admin: boolean
        current_org_id: null
      }>('/auth/me')
      set({
        currentUser: {
          id: res.data?.id ?? '',
          name: res.data?.name ?? '',
          avatar_url: res.data?.avatar_url ?? null,
          org_role: res.data?.org_role ?? null,
          is_super_admin: res.data?.is_super_admin ?? false,
          current_org_id: null,
        },
      })
    } catch (e) {
      console.error('Failed to fetch current user', e)
    }
  },

  async fetchInstanceConfig(instId) {
    try {
      const res = await api.get<InstanceConfig>(`/workbench/instances/${instId}/config`)
      return res.data ?? null
    } catch (e) {
      console.error('Failed to fetch instance config', e)
      return null
    }
  },

  async createSession(
    title = '', targetInstanceId = null, kind = 'agent', seedMessages = [],
    budgetTokens = null,
  ) {
    try {
      // 会话归属由请求头 X-Project-Id 决定（见 lib/projectScope），无需显式传项目。
      const res = await api.post<WorkbenchSession>('/workbench/sessions', {
        title,
        instance_id: targetInstanceId,
        kind,
        budget_tokens: budgetTokens,
      })
      const session = res.data
      set((s) => ({
        sessions: [session, ...s.sessions],
        currentSessionId: session.id,
        messages: seedMessages,
      }))
      return session
    } catch (e) {
      console.error('Failed to create session', e)
      return null
    }
  },

  adoptSessionRun(sessionId, runId) {
    set((s) => {
      if (s.currentSessionId !== sessionId) return s
      if (s.currentRunId === runId || s.sessionRunIds.includes(runId)) return s
      return { sessionRunIds: [...s.sessionRunIds, runId] }
    })
  },

  adoptLiveRun(sessionId, runId) {
    set((s) => {
      if (s.currentSessionId !== sessionId) return s
      if (s.currentRunId === runId) return s
      // 上一轮让位给这一轮，进历史。它可能已经在 sessionRunIds 里（回放接手
      // 的那一轮之前先渲染过历史），去重后再追加。
      const archived = s.currentRunId && !s.sessionRunIds.includes(s.currentRunId)
        ? [...s.sessionRunIds, s.currentRunId]
        : s.sessionRunIds
      return {
        currentRunId: runId,
        sessionRunIds: archived.filter((id) => id !== runId),
        adoptedLiveRuns: s.adoptedLiveRuns.includes(sessionId)
          ? s.adoptedLiveRuns
          : [...s.adoptedLiveRuns, sessionId],
      }
    })
  },

  releaseLiveRun(sessionId) {
    set((s) => ({
      adoptedLiveRuns: s.adoptedLiveRuns.filter((id) => id !== sessionId),
    }))
  },

  async switchSession(sessionId) {
    const prev = get()
    // Switching to the session that's already current is a no-op. This happens
    // when the user navigates to another page (agents, knowledge, etc.) and
    // comes back by clicking the same conversation in the rail. Without this
    // guard, messages and run state are cleared and refetched, causing a brief
    // blank period — and if a stream is still running, the in-flight run data
    // (thinking, tool calls) is lost from the UI entirely because the backend
    // hasn't persisted the agent reply yet.
    if (prev.currentSessionId === sessionId) return
    cacheStreamingView(prev, sessionId)

    // Returning to the still-streaming session: restore the cached live view
    // instead of wiping + refetching. A mid-stream refetch returns only the
    // persisted user message (no run to replay), which would lose the in-flight
    // run and duplicate the prompt bubble.
    const cached = streamingViewCaches.get(sessionId)
    if (cached && prev.streamingSessions.includes(sessionId)) {
      stopConnectionPolling()
      set({
        currentSessionId: sessionId,
        messages: cached.messages,
        currentRunId: cached.currentRunId,
        sessionRunIds: cached.sessionRunIds,
        sandboxFiles: [],
        // Receiving stream events proves the tunnel is live.
        instanceConnectionStatus: 'ready',
        // 恢复离开时缓存的 dispatchWorkspaceId —— 切到别的调度会话期间它会被
        // 覆盖，不恢复的话 GroupChatView 会渲染上一个调度会话的群聊内容。
        dispatchWorkspaceId: cached.dispatchWorkspaceId,
      })
      void get().fetchSandboxFiles()
      const boundInstanceId = get().sessions.find((s) => s.id === sessionId)?.instance_id
      if (boundInstanceId) {
        // 已知在线，接着心跳盯住掉线（本流结束后实例仍可能重启）。
        get().pollInstanceConnection(boundInstanceId, { assumeReady: true })
      }
      return
    }

    set({
      currentSessionId: sessionId,
      messages: [],
      currentRunId: null,
      sessionRunIds: [],
      sandboxFiles: [],
      instanceConnectionStatus: 'unknown',
      // 先清空 —— 如果是调度会话，restoreDispatchGate 会从 dispatch runs 中
      // 恢复正确的值；不清空的话会残留上一个调度会话的 workspaceId。
      dispatchWorkspaceId: null,
      dispatchGroup: null,
      messagesLoading: true,
    })
    stopConnectionPolling()
    void get().fetchSandboxFiles()

    try {
      const res = await api.get<{
        messages: Record<string, unknown>[]
        runs: Record<string, { events: unknown[] }>
      }>(`/workbench/sessions/${sessionId}/messages`)
      const raw = res.data.messages ?? []
      const rawRuns = res.data.runs ?? {}
      const messages: WorkbenchMessage[] = raw.map((m) => {
        const attachments = m.attachments as { id: string; name: string }[] | null
        return {
          id: m.id as string,
          sender_type: m.sender_type as string,
          sender_name: m.sender_name as string,
          content: m.content as string,
          created_at: m.created_at as string,
          files: attachments && attachments.length > 0
            ? attachments.map((a) => ({ id: a.id, name: a.name }))
            : undefined,
          run_id: (m.run_id as string | null | undefined) ?? null,
        }
      })

      // 请求在途期间用户可能已经切走了。晚到的响应不能往当前视图上写 ——
      // 2026-09-10 线上：新会话刚发出第一句，上一条会话的历史（一条 161 分钟
      // 的 run）姗姗来迟盖了上去，看着就像「新发的消息跑进了旧会话」。
      if (get().currentSessionId !== sessionId) return
      // 先渲染消息，让 UI 立刻有内容显示，避免白屏等待。
      set({ messages, messagesLoading: false })

      // 异步分批重放 run events，避免大量事件同步阻塞主线程导致卡顿。
      const orderedRunIds: string[] = []
      const seen = new Set<string>()
      for (const m of messages) {
        if (m.sender_type !== 'agent' || !m.run_id) continue
        if (seen.has(m.run_id)) continue
        seen.add(m.run_id)
        orderedRunIds.push(m.run_id)
      }
      if (orderedRunIds.length > 0) {
        const runStore = useAgentRunStore.getState()
        // 收集所有需要重放的 events，按 run 分组
        const batches: unknown[][] = []
        for (const rid of orderedRunIds) {
          const bucket = rawRuns[rid]
          if (!bucket || !Array.isArray(bucket.events)) continue
          batches.push(bucket.events)
        }
        // 分批重放：每批最多 50 条 event，批间让出一帧给 UI 渲染
        const BATCH_SIZE = 50
        const allEvents: unknown[] = batches.flat()
        let idx = 0
        const replayNext = () => {
          // 分批重放跨越很多帧，事件多的会话（长任务那种）能拖上好几秒 ——
          // 中途切走就停手，别把上一条会话的 run 挂到新视图的时间线上。
          if (get().currentSessionId !== sessionId) return
          const end = Math.min(idx + BATCH_SIZE, allEvents.length)
          for (; idx < end; idx++) {
            runStore.ingest(allEvents[idx] as Parameters<typeof runStore.ingest>[0])
          }
          if (idx < allEvents.length) {
            requestAnimationFrame(replayNext)
          } else {
            set({ sessionRunIds: orderedRunIds })
          }
        }
        if (allEvents.length > 0) {
          requestAnimationFrame(replayNext)
        } else {
          set({ sessionRunIds: orderedRunIds })
        }
      }
    } catch (e) {
      console.error('Failed to fetch messages', e)
      // 同样要认会话：切走之后再关 loading，关掉的是新视图的。
      if (get().currentSessionId === sessionId) set({ messagesLoading: false })
    }

    // 连接探测与调度门恢复都写全局态，切走了就不该再做。
    if (get().currentSessionId !== sessionId) return
    const boundInstanceId = get().sessions.find((s) => s.id === sessionId)?.instance_id
    if (boundInstanceId) {
      get().pollInstanceConnection(boundInstanceId)
    } else {
      // 任务会话没有绑定实例。刷新时那一轮可能正停在确认门上，消息回放带不出它。
      void get().restoreDispatchGate(sessionId)
    }
  },

  async deleteSession(sessionId): Promise<boolean> {
    try {
      await api.delete(`/workbench/sessions/${sessionId}`)
      set((s) => ({
        sessions: s.sessions.filter((x) => x.id !== sessionId),
        ...(s.currentSessionId === sessionId ? { currentSessionId: null, messages: [] } : {}),
      }))
      return true
    } catch (e) {
      console.error('Failed to delete session', e)
      return false
    }
  },

  async renameSession(sessionId, title) {
    try {
      const res = await api.patch<WorkbenchSession>(`/workbench/sessions/${sessionId}`, { title })
      set((s) => ({
        sessions: s.sessions.map((x) => (x.id === sessionId ? { ...x, ...res.data } : x)),
      }))
      return true
    } catch (e) {
      console.error('Failed to rename session', e)
      return false
    }
  },

  startNewConversation(instanceId) {
    stopConnectionPolling()
    // 智能体自己没配默认模型时回落到组织默认，避免 composer 下拉是空的。
    const orgDefaultModel = get().availableModels.find((m) => m.is_default)?.model ?? null
    // 「新任务」同样是离开当前会话，正在跑的流要先留下快照才不会丢。
    cacheStreamingView(get(), null)
    // 不清 agentRun store：新会话「干净」靠下面重置 currentRunId / sessionRunIds
    // 达成（composeItems 只渲染这两处引用到的 run）。而后台会话的流仍在往 runs 里
    // 写事件，全量 clearRuns 会抹掉它已收到的思考/工具/正文，切回去只剩残缺内容。
    set({
      currentSessionId: null,
      pendingInstanceId: instanceId,
      messages: [],
      messagesLoading: false,
      currentRunId: null,
      sessionRunIds: [],
      sandboxFiles: [],
      pendingModel: orgDefaultModel,
      pendingSkillSlugs: [],
      pendingKbIds: [],
      // 调度那几张卡都挂在刚离开的那条会话上，跟着到新会话来只会误导用户。
      dispatchGate: null,
      dispatchAssignment: null,
      dispatchFallback: null,
      dispatchGroup: null,
    })
    // 不预选员工（统一工作入口）：没有实例可拉配置，到此为止即可。
    if (!instanceId) return
    void get().fetchInstanceConfig(instanceId).then((cfg) => {
      const s = get()
      if (s.pendingInstanceId !== instanceId || s.currentSessionId) return
      if (!cfg) return
      set({
        // 迟到的回包不能覆盖用户的选择：请求在途期间用户可能已经在下拉里换了
        // 模型，无条件写回等于把它弹回默认值——看起来就是「选不中别的模型」。
        ...(get().pendingModel === orgDefaultModel
          ? { pendingModel: cfg.model ?? orgDefaultModel }
          : {}),
        pendingSkillSlugs: cfg.skill_config ?? [],
        pendingKbIds: cfg.kb_config ?? [],
      })
    })
    get().pollInstanceConnection(instanceId)
  },

  // Lazily materialise a pending conversation into a real backend session,
  // flushing any staged toolbar overrides. Used by both sendMessage (first
  // send) and uploadAndAttach (needs a session to upload against).
  async promotePendingSession() {
    if (get().currentSessionId) return get().currentSessionId
    const {
      pendingInstanceId, pendingModel, pendingEffort, pendingSkillSlugs, pendingKbIds, pendingBudget,
    } = get()
    if (!pendingInstanceId) return null
    const stagedModel = pendingModel
    const stagedEffort = pendingEffort
    const stagedSkills = [...pendingSkillSlugs]
    const stagedKbs = [...pendingKbIds]
    // 通用助手的会话必须是不绑实例的任务会话：它的发送走调度链路，落一条 kind=agent
    // 的单聊后 startDispatch 还会另建一条，左栏就多出一个永远空着的壳。
    // 这条路只有「先传附件、后发送」会走到（上传需要一条真实会话）。
    const toAssistant = get().availableInstances.some(
      (i) => i.id === pendingInstanceId && i.is_general_assistant,
    )
    const s = toAssistant
      ? await get().createSession('', null, 'dispatch', [], pendingBudget)
      : await get().createSession('', pendingInstanceId, 'agent', [], pendingBudget)
    set({ pendingInstanceId: null })
    if (!s) return null
    const sameSet = (a: string[], b: string[]) =>
      a.length === b.length && a.every((x) => b.includes(x))
    if (stagedModel && stagedModel !== s.model_override) await get().applyModel(stagedModel)
    if (stagedEffort && stagedEffort !== s.effort_override) await get().applyEffort(stagedEffort)
    if (!sameSet(stagedSkills, s.skill_config ?? [])) await get().applySkillSlugs(stagedSkills)
    if (!sameSet(stagedKbs, s.kb_config ?? [])) await get().applyKbIds(stagedKbs)
    set({
      pendingModel: null, pendingEffort: null,
      pendingSkillSlugs: [], pendingKbIds: [], pendingBudget: null,
    })
    return s.id
  },

  async sendMessage(message, explicitFiles) {
    await get().promotePendingSession()
    const sessionId = get().currentSessionId
    if (!sessionId) return

    const files = explicitFiles ?? get().pendingFiles
    set({ pendingFiles: [] })

    // Archive the previous run for multi-turn history.
    const prevRun = get().currentRunId
    if (prevRun) set((s) => ({ sessionRunIds: [...s.sessionRunIds, prevRun] }))

    const tempId = 'temp-' + Date.now()
    set((s) => ({
      messages: [
        ...s.messages,
        {
          id: tempId,
          sender_type: 'user',
          sender_name: '我',
          content: message,
          created_at: new Date().toISOString(),
          files: files.length > 0 ? files : undefined,
        },
      ],
      streamingSessions: s.streamingSessions.includes(sessionId)
        ? s.streamingSessions
        : [...s.streamingSessions, sessionId],
    }))

    const runStore = useAgentRunStore.getState()
    let activeRunId: string | null = null
    // Captures the stream failure reason (backend-localized when available) so a
    // run-less send can explain itself instead of failing silently.
    let failureReason: string | null = null
    const ac = new AbortController()
    chatAborts.set(sessionId, ac)
    try {
      await startAgentChatStream(sessionId, message, {
        fileIds: files.length > 0 ? files.map((f) => f.id) : undefined,
        approvalLevel: get().approvalLevel,
        signal: ac.signal,
        onEvent: (ev) => {
          // Receiving an event proves the tunnel is live — but only override the
          // connection status when this session is the one being viewed, so a
          // background stream doesn't flip another session's status.
          if (
            get().currentSessionId === sessionId &&
            get().instanceConnectionStatus !== 'ready'
          ) {
            const instId = get().sessions.find((s) => s.id === sessionId)?.instance_id
            // 转成心跳而不是收工：装技能期间实例还会再重启，需要持续盯着。
            if (instId) get().pollInstanceConnection(instId, { assumeReady: true })
            else set({ instanceConnectionStatus: 'ready' })
          }
          if (!activeRunId) {
            activeRunId = ev.run_id
            // Only reflect into the rendered currentRunId when this session is
            // on screen; otherwise keep the snapshot's run id fresh so a return
            // to this (background-streaming) session restores the live run.
            if (get().currentSessionId === sessionId) {
              set({ currentRunId: ev.run_id })
            } else {
              const cache = streamingViewCaches.get(sessionId)
              if (cache) streamingViewCaches.set(sessionId, { ...cache, currentRunId: ev.run_id })
            }
          }
          runStore.ingest(ev)
        },
        // A user-cancel abort tears down the fetch and surfaces here — that's an
        // expected end of stream, not an error.
        onError: (err) => {
          if (!isAbortError(err)) {
            failureReason = err instanceof Error ? err.message : String(err)
            console.error('Chat stream error', err)
          }
        },
      })
    } catch (e) {
      if (!isAbortError(e)) {
        failureReason = e instanceof Error ? e.message : String(e)
        console.error('Chat stream failed', e)
      }
    } finally {
      if (chatAborts.get(sessionId) === ac) chatAborts.delete(sessionId)
      // Stream finished: drop this session's streaming markers, and only this
      // session's — other sessions may still be streaming. Returning to this
      // session now goes through the normal refetch path (the agent reply is
      // persisted at run end, so its run replays correctly).
      set((s) => ({ streamingSessions: s.streamingSessions.filter((id) => id !== sessionId) }))
      streamingViewCaches.delete(sessionId)
      // The backend never created a run: the message reached no agent run
      // (instance offline, tunnel down, model unconfigured, or the agent
      // produced nothing). The backend persists the user message before the
      // connectivity check, so refetch to replace the optimistic temp-xxx
      // bubble with the real record, then append a visible failure notice.
      // A user-initiated abort is an expected stop, so it stays silent.
      if (!activeRunId && !ac.signal.aborted) {
        // 投递失败说明「可发送」的判断此刻是错的：立刻锁住输入并以严格模式重新
        // 探测连接，避免用户对着一个连不上的员工反复输入。
        if (get().currentSessionId === sessionId) {
          const instId = get().sessions.find((s) => s.id === sessionId)?.instance_id
          if (instId) get().pollInstanceConnection(instId, { requireTunnel: true })
        }
        const notice = failureReason
          ? `消息未送达：${failureReason}。你的输入已保留，可稍后重试。`
          : 'AI 员工未响应，消息可能未送达。你的输入已保留，请确认员工在线且已配置模型后重试。'
        const noticeMsg: WorkbenchMessage = {
          id: 'notice-' + Date.now(),
          sender_type: 'system',
          sender_name: '系统',
          content: notice,
          created_at: new Date().toISOString(),
        }
        void (async () => {
          try {
            const res = await api.get<{
              messages: Record<string, unknown>[]
              runs: Record<string, { events: unknown[] }>
            }>(`/workbench/sessions/${sessionId}/messages`)
            if (get().currentSessionId !== sessionId) return
            const raw = res.data.messages ?? []
            const fetched: WorkbenchMessage[] = raw.map((m) => {
              const attachments = m.attachments as { id: string; name: string }[] | null
              return {
                id: m.id as string,
                sender_type: m.sender_type as string,
                sender_name: m.sender_name as string,
                content: m.content as string,
                created_at: m.created_at as string,
                files: attachments && attachments.length > 0
                  ? attachments.map((a) => ({ id: a.id, name: a.name }))
                  : undefined,
                run_id: (m.run_id as string | null | undefined) ?? null,
              }
            })
            set({ messages: [...fetched, noticeMsg] })
          } catch {
            if (get().currentSessionId !== sessionId) return
            set((s) => ({ messages: [...s.messages, noticeMsg] }))
          }
        })()
      }
      void get().fetchSessions()
      setTimeout(() => void get().fetchSessions(), 2500)
      // 本次回复可能写出了新文件，刷新沙箱文件列表（产物事件只覆盖部分工具）。
      void get().fetchSandboxFiles()
    }
  },

  async startDispatch(objective) {
    // 同步置位：调用方紧接着就切到对话视图，此时会话还没建好，视图要靠这个标记
    // 才知道该渲染通用助手。
    set({ dispatchStarting: true, dispatchWorkspaceId: null, dispatchGroup: null })
    const openId = get().currentSessionId
    const current = get().sessions.find((s) => s.id === openId)
    // 当前打开的是单聊（或什么都没开）时要新建一条任务会话：调度产出要挂在
    // 不绑实例的会话上，混进某位员工的单聊会让那条会话的归属变得说不清。
    const reuseId = openId && current?.kind === 'dispatch' ? openId : null

    // 附件与审批档位与单聊同一口径：调度会话也是一条正经会话，用户传进来的文件
    // 要跟着这一轮目标走（后端挂到用户消息上，建群时随首条群消息进群）。
    const files = get().pendingFiles
    set({ pendingFiles: [] })
    const approvalLevel = get().approvalLevel

    const optimistic: WorkbenchMessage = {
      id: 'temp-' + Date.now(),
      sender_type: 'user',
      sender_name: '我',
      content: objective,
      created_at: new Date().toISOString(),
      files: files.length > 0 ? files : undefined,
    }

    // 先把用户这句话摆上屏，再去建会话。调用方已经同步切到了对话视图，而
    // createSession 是一次网络往返 —— 等它回来才渲染，这段时间视图里是上一条
    // 会话的内容（或空白），用户会以为自己刚输入的内容丢了。
    let sid: string
    if (!reuseId) {
      const restore = {
        messages: get().messages,
        currentRunId: get().currentRunId,
        sessionRunIds: get().sessionRunIds,
      }
      set({
        pendingInstanceId: null,
        messages: [optimistic],
        currentRunId: null,
        sessionRunIds: [],
        sandboxFiles: [],
        dispatchGate: null,
        dispatchAssignment: null,
        dispatchFallback: null,
        dispatchGroup: null,
      })
      // 同一条消息随会话一起落位，避免 createSession 把它清掉后再补一次造成闪烁
      const created = await get().createSession(
        objective.slice(0, 24), null, 'dispatch', [optimistic],
      )
      if (!created) {
        // 会话没建成，currentSessionId 还指着上一条会话：把它的视图放回去，
        // 否则那条会话在界面上只剩这次输入的一句话。附件也一并归还输入框。
        set({ ...restore, pendingFiles: files, dispatchStarting: false })
        return null
      }
      sid = created.id
    } else {
      sid = reuseId
      // 归档上一轮，同一条任务会话里可以反复重新分派
      const prevRun = get().currentRunId
      set((s) => ({
        dispatchGate: null,
        dispatchAssignment: null,
        dispatchFallback: null,
        dispatchGroup: null,
        sessionRunIds: prevRun ? [...s.sessionRunIds, prevRun] : s.sessionRunIds,
        messages: [...s.messages, optimistic],
      }))
    }

    try {
      await consumeDispatchStream(
        sid,
        (opts) => startDispatchStream(objective, sid, {
          ...opts,
          fileIds: files.map((f) => f.id),
          approvalLevel,
        }),
        objective,
      )
    } finally {
      set({ dispatchStarting: false })
    }
    return sid
  },

  async confirmDispatch(agentIds = [], note = '') {
    const gate = get().dispatchGate
    if (!gate) return
    // 门一清，方案就只剩这一份了 —— 先把它挪进成功卡（workspaceId 还没有，
    // 等 workspace_ready 补上），否则群建好时无从渲染成员与职责。
    set({
      dispatchGate: null,
      dispatchGroup: {
        sessionId: gate.sessionId,
        runId: gate.runId,
        workspaceId: null,
        plan: gate.groupPlan,
      },
    })
    await consumeDispatchStream(
      gate.sessionId,
      (opts) => resumeDispatchStream(
        gate.runId, agentIds,
        { ...opts, approvalLevel: get().approvalLevel },
        note,
      ),
      gate.objective,
    )
  },

  async rejectDispatchGate() {
    const gate = get().dispatchGate
    if (!gate) return
    // 「先不建群，你继续帮我理一理」不是取消：这条路照样开流，助手把这一轮
    // 做完，正文流回同一条单聊。
    set({ dispatchGate: null, dispatchGroup: null })
    await consumeDispatchStream(
      gate.sessionId,
      (opts) => declineGroupStream(
        gate.runId, { ...opts, approvalLevel: get().approvalLevel },
      ),
      gate.objective,
    )
  },

  handOffToGroup(sessionId) {
    set((s) => ({
      dispatchHandedOff: s.dispatchHandedOff.includes(sessionId)
        ? s.dispatchHandedOff
        : [...s.dispatchHandedOff, sessionId],
      // 单聊的「生成回复中」也要停 —— 这条会话的这一轮，在用户眼里已经结束了，
      // 剩下的进展有群聊那边的停止按钮管。
      streamingSessions: s.streamingSessions.filter((id) => id !== sessionId),
    }))
    const rid = get().currentSessionId === sessionId
      ? get().currentRunId
      : streamingViewCaches.get(sessionId)?.currentRunId ?? null
    // 单聊里那条 run 停在跳转这一刻：不置终态的话进度条会一直转，而它的后续事件
    // 已经不再进这条会话了。只是本地视图收尾，不给后端发中止。
    if (rid) useAgentRunStore.getState().markDetached(rid)
  },

  clearDispatchFallback() {
    set({ dispatchFallback: null })
  },

  async reassignDispatch() {
    const assignment = get().dispatchAssignment
    if (!assignment) return
    set({ dispatchAssignment: null })
    await get().abortCurrentRun()
    // 复用失败兜底那张卡：形态一样（列候选、点一位直接交办），只是原因不同
    set({
      dispatchFallback: {
        sessionId: assignment.sessionId,
        objective: assignment.objective,
        message: '已停止。选一位员工，直接把这件事交给 TA',
        candidates: assignment.candidates,
      },
    })
  },

  async restoreDispatchGate(sessionId) {
    const session = get().sessions.find((s) => s.id === sessionId)
    if (session?.kind !== 'dispatch') return
    try {
      const runs = await fetchSessionDispatchRuns(sessionId)
      // 恢复 dispatchWorkspaceId 与 dispatchGroup：找到最后一条建出了群的 run。
      // §7-3 修订后单聊会被删除，但删除是异步的——刷新时可能还没删完，
      // 这里的恢复会让 AgentOSApp 的 useEffect 再触发一次跳转 + 删除。
      // abandoned 的那轮用户已经退回单聊，不再重建。
      const runWithWs = [...runs]
        .reverse()
        .find((r) => r.workspace_id && r.state !== 'abandoned')
      if (runWithWs && get().currentSessionId === sessionId) {
        set({
          dispatchWorkspaceId: runWithWs.workspace_id,
          dispatchGroup: {
            sessionId,
            runId: runWithWs.id,
            workspaceId: runWithWs.workspace_id,
            plan: runWithWs.group_plan ?? null,
          },
        })
      }
      // 只认最后一轮：更早的确认门即便还挂着 awaiting_confirm，用户也已经用
      // 下一轮把它绕过去了，再摆出来只会让人对着两张卡犯迷糊。
      const last = runs[runs.length - 1]
      if (!last || last.state !== 'awaiting_confirm' || !last.decision) return
      // 这几个 await 期间用户可能已经切走，或者又起了新一轮把门顶掉了
      if (get().currentSessionId !== sessionId || get().dispatchGate) return
      const d = last.decision
      set({
        dispatchGate: {
          runId: last.id,
          sessionId,
          objective: last.objective,
          decision: d.decision,
          chosenIds: d.chosen_ids,
          coordinatorId: d.coordinator_id,
          confidence: d.confidence,
          reason: d.reason,
          candidates: d.candidates,
          groupPlan: last.group_plan ?? null,
        },
        dispatchFallback: null,
      })
    } catch (e) {
      console.error('Failed to restore dispatch gate', e)
    }
  },

  async abortCurrentRun() {
    const rid = get().currentRunId
    const sessionId = get().currentSessionId
    if (!rid) return
    // Close the loop locally and immediately, so "thinking" clears and the send
    // button returns without waiting for the backend round-trip:
    //  1) optimistically flip the run to aborted (drives the runtime out of the
    //     running state — see useWorkbenchRuntime/convert);
    //  2) abort the viewed session's SSE fetch (its teardown drops the session
    //     from streamingSessions via sendMessage's finally). Background streams
    //     of other sessions are left alone — the stop button only stops what the
    //     user is looking at.
    useAgentRunStore.getState().markAborted(rid)
    if (sessionId) {
      chatAborts.get(sessionId)?.abort()
      set((s) => ({ streamingSessions: s.streamingSessions.filter((id) => id !== sessionId) }))
    }
    // Tell the backend to truly stop the upstream agent (forwards CHAT_CANCEL to
    // the instance). Best-effort: the loop is already visually closed.
    try {
      await api.post(`/workbench/runs/${rid}/abort`)
    } catch (e) {
      console.error('Failed to abort run', e)
    }
  },

  // 工具审批：结论直达引擎的审批服务解除阻塞，成功后先本地置态，真正的
  // approval.resolved 事件随后由同一条 run 流带回。
  async submitApproval(runId, requestId, decision, scope, answers) {
    try {
      await api.post(`/workbench/runs/${runId}/approvals/${requestId}`, { decision, scope, answers })
      useAgentRunStore.getState().markApprovalResolved(
        runId, requestId, decision === 'approve' ? 'approved' : 'denied', answers,
      )
      return { ok: true }
    } catch (e) {
      console.error('Failed to submit approval', e)
      // 后端已把「Run 已结束，无法审批」「AI 员工未连接，审批未送达」这类原因
      // 规范化到顶层 message，透出去用户才知道是该重试还是该等实例重连。
      return { ok: false, message: e instanceof ApiError ? e.message : undefined }
    }
  },

  async uploadFile(file) {
    const sessionId = get().currentSessionId
    if (!sessionId) return null
    try {
      const form = new FormData()
      form.append('file', file)
      const res = await api.upload<{ file_id: string; file_name: string }>(
        `/workbench/sessions/${sessionId}/files`,
        form,
      )
      return { file_id: res.data.file_id, file_name: res.data.file_name }
    } catch (e) {
      console.error('Failed to upload file', e)
      return null
    }
  },

  async uploadAndAttach(file) {
    // Uploads need a real session; promote a pending conversation first.
    if (!get().currentSessionId) {
      const id = await get().promotePendingSession()
      if (!id) return
    }
    const res = await get().uploadFile(file)
    if (res) {
      set((s) => ({
        pendingFiles: [...s.pendingFiles, { id: res.file_id, name: res.file_name }],
      }))
    }
  },

  removePendingFile(id) {
    set((s) => ({ pendingFiles: s.pendingFiles.filter((f) => f.id !== id) }))
  },

  clearPendingFiles() {
    set({ pendingFiles: [] })
  },

  setApprovalLevel(level) {
    set({ approvalLevel: level })
  },

  async applyModel(model) {
    const sessionId = get().currentSessionId
    if (sessionId) {
      try {
        // 不带 effort：后端把「省略」当成不动它。带空串会把用户设过的强度清掉。
        const res = await api.put<WorkbenchSession>(`/workbench/sessions/${sessionId}/model`, { model })
        set((s) => ({ sessions: s.sessions.map((x) => (x.id === sessionId ? res.data : x)) }))
      } catch (e) {
        console.error('Failed to update model', e)
      }
    } else {
      set({ pendingModel: model })
    }
  },

  async applyEffort(effort) {
    const sessionId = get().currentSessionId
    if (!sessionId) {
      set({ pendingEffort: effort || null })
      return
    }
    // 模型与强度共用一个接口，改强度时必须把当前模型一起带上（model 是必填）。
    const model = currentSession(get())?.model_override ?? ''
    try {
      const res = await api.put<WorkbenchSession>(
        `/workbench/sessions/${sessionId}/model`, { model, effort },
      )
      set((s) => ({ sessions: s.sessions.map((x) => (x.id === sessionId ? res.data : x)) }))
    } catch (e) {
      console.error('Failed to update effort', e)
    }
  },

  async applySkillSlugs(slugs) {
    const sessionId = get().currentSessionId
    if (sessionId) {
      try {
        const res = await api.put<WorkbenchSession>(
          `/workbench/sessions/${sessionId}/skills`,
          { skill_slugs: slugs },
        )
        set((s) => ({ sessions: s.sessions.map((x) => (x.id === sessionId ? res.data : x)) }))
      } catch (e) {
        console.error('Failed to update skills', e)
      }
    } else {
      set({ pendingSkillSlugs: slugs })
    }
  },

  async applyKbIds(ids) {
    const sessionId = get().currentSessionId
    if (sessionId) {
      try {
        const res = await api.put<WorkbenchSession>(
          `/workbench/sessions/${sessionId}/knowledge-bases`,
          { kb_ids: ids },
        )
        set((s) => ({ sessions: s.sessions.map((x) => (x.id === sessionId ? res.data : x)) }))
      } catch (e) {
        console.error('Failed to update KBs', e)
      }
    } else {
      set({ pendingKbIds: ids })
    }
  },

  async applyBudget(tokens) {
    const sessionId = get().currentSessionId
    if (!sessionId) {
      // 还没有真实会话：只能暂存，等 promotePendingSession 建会话时一起提交。
      // 预算只能在创建时挂上，事后 PUT 会被后端拒掉。
      set({ pendingBudget: tokens })
      return null
    }
    try {
      const res = await api.put<WorkbenchSession>(
        `/workbench/sessions/${sessionId}/budget`,
        { budget_tokens: tokens },
      )
      set((s) => ({ sessions: s.sessions.map((x) => (x.id === sessionId ? res.data : x)) }))
      return null
    } catch (e) {
      return e instanceof ApiError ? e.message : '预算更新失败，请稍后重试'
    }
  },

  pollInstanceConnection(instId, opts) {
    stopConnectionPolling()
    connectionPollInstId = instId
    connectionPollRequireTunnel = opts?.requireTunnel ?? false
    // assumeReady：调用方已经拿到「隧道活着」的证据（收到了流事件），直接进入心跳
    // 节奏，不要先闪一下「正在启动」。
    const assumeReady = opts?.assumeReady ?? false
    // 首次探测返回前留在 'unknown'（UI 视为可用），否则每次切换会话输入框都要先禁用
    // 再放开，闪一下。严格模式例外：那是已经投递失败过，必须立刻锁住。
    set({
      instanceConnectionStatus: assumeReady
        ? 'ready'
        : connectionPollRequireTunnel
          ? 'connecting'
          : 'unknown',
    })
    // 连不上的宽限期：期内显示「正在启动」，超时后才降为「未连接」。每次连上都会
    // 重置，掉线后重新计时。
    let deadline = Date.now() + 60_000
    const tick = async () => {
      if (connectionPollInstId !== instId) return
      try {
        const res = await api.get<{
          status: InstanceConnectionStatus
          tunnel_connected?: boolean
        }>(`/workbench/instances/${instId}/connection-status`)
        const status = resolveConnectionStatus(
          res.data?.status,
          res.data?.tunnel_connected === true,
          connectionPollRequireTunnel,
        )
        if (connectionPollInstId !== instId) return
        if (status === 'ready') {
          set({ instanceConnectionStatus: 'ready' })
          // 连上后不停轮询，转成低频心跳：新员工装技能期间会反复重启，若就此收工，
          // 输入框会停在「可发送」直到用户又撞上一次「消息未送达」。
          deadline = Date.now() + 60_000
          connectionPollTimer = setTimeout(() => void tick(), 15_000)
          return
        }
        if (Date.now() >= deadline) set({ instanceConnectionStatus: 'offline' })
        else set({ instanceConnectionStatus: status === 'offline' ? 'offline' : 'connecting' })
      } catch (e) {
        console.warn('connection-status poll failed', e)
        if (Date.now() >= deadline) set({ instanceConnectionStatus: 'offline' })
      }
      const interval = Date.now() >= deadline ? 5000 : 1500
      connectionPollTimer = setTimeout(() => void tick(), interval)
    }
    if (assumeReady) connectionPollTimer = setTimeout(() => void tick(), 15_000)
    else void tick()
  },
}))

// ── Derived selectors (parity with the Pinia computed getters) ──────────
export function currentSession(s: WorkbenchState): WorkbenchSession | null {
  return s.sessions.find((x) => x.id === s.currentSessionId) ?? null
}
export function currentInstance(s: WorkbenchState): BindableInstance | null {
  const id = currentSession(s)?.instance_id ?? s.pendingInstanceId
  if (!id) return null
  return s.availableInstances.find((i) => i.id === id) ?? null
}
export function effectiveModel(s: WorkbenchState): string | null {
  const cs = currentSession(s)
  return cs ? cs.model_override : s.pendingModel
}
/** 当前生效的思考强度：已有会话读会话的，还没建会话读暂存的。 */
export function effectiveEffort(s: WorkbenchState): string | null {
  const cs = currentSession(s)
  return cs ? cs.effort_override : s.pendingEffort
}
/** 当前生效的 token 预算：已有会话读会话的，还没建会话读暂存的。 */
export function effectiveBudget(s: WorkbenchState): number | null {
  const cs = currentSession(s)
  return cs ? cs.budget_tokens ?? null : s.pendingBudget
}
/** 当前会话是否已经撞上预算上限。没有会话（还没发第一句）恒为 false。 */
export function budgetExhausted(s: WorkbenchState): boolean {
  return currentSession(s)?.budget_exhausted ?? false
}
/** 当前会话开始之后，这个 AI 员工的配置被改过。 */
export function configDrifted(s: WorkbenchState): boolean {
  return currentSession(s)?.agent_config_drifted ?? false
}
export function effectiveSkillSlugs(s: WorkbenchState): string[] {
  const cs = currentSession(s)
  return cs ? cs.skill_config ?? [] : s.pendingSkillSlugs
}
export function effectiveKbIds(s: WorkbenchState): string[] {
  const cs = currentSession(s)
  return cs ? cs.kb_config ?? [] : s.pendingKbIds
}
