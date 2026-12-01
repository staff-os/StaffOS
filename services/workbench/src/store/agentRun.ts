// Ported from staffos-portal/src/stores/agent-run.ts.
// The applyEvent reducer is the heart of the workbench: it folds the raw
// AgentEvent stream into a structured AgentRun that the UI renders. Logic is
// kept verbatim; only the reactivity layer changed (Pinia reactive -> Zustand
// + immer, which lets us keep the mutation-style reducer while getting
// structural sharing and correct React re-renders).
import { create } from 'zustand'
import { immer } from 'zustand/middleware/immer'
import type {
  AgentEvent, ApprovalStatus, Artifact, BackgroundTaskInfo, Citation, PlanStep,
  RunStatus, RunTrigger, StopReason, TaskBrief, TokenUsage, ToolSource,
} from '@/lib/agent-events'
import { api } from '@/lib/api'

export interface ToolCall {
  call_id: string
  name: string
  source: ToolSource
  args: Record<string, unknown>
  // Raw accumulated arguments JSON as it streams in. Only guaranteed
  // to parse once the upstream stream completes; UI shows it as-is.
  args_raw: string
  status: 'running' | 'done' | 'failed'
  started_at: string
  finished_at?: string
  result?: unknown
  error?: string | null
  latency_ms?: number
  progress_message?: string
  progress_percent?: number | null
}

// 引擎侧被 tool guard 拦下、正等待用户放行的工具调用。等待期间 run 保持运行态，
// 引擎最长等到 expires_at 就按拒绝处理。
export interface ApprovalRequest {
  request_id: string
  tool_name: string
  severity: string
  summary: string
  findings_count: number
  params_text?: string | null
  params?: Record<string, unknown> | null
  exact_target?: string | null
  similar_target?: string | null
  expires_at?: string | null
  status: ApprovalStatus
  scope?: string | null
  /** 交互型审批里用户的作答，问题 → 答案。 */
  answers?: Record<string, string> | null
}

/** 本轮对话里被创建或推进的黑板任务，渲染为对话内的任务卡片。 */
export interface RunTask extends TaskBrief {
  /** 收到 task.updated 的时刻，驱动卡片上短暂的"已更新"提示。 */
  updated_ts?: string
  /** 变更字段名，来自 task.updated。 */
  changed?: string[]
}

export interface AgentRun {
  id: string
  goal: string
  model: string
  /**
   * 这一轮是谁发起的。存量 run 的事件里没有这个字段，回落 'user'。
   *
   * 'background_report' 是引擎自己开的一轮（后台任务跑完后的自动汇报）：它的
   * goal 是空的，在会话里渲染成一条没有用户提问的独立回复，并带一个来源标识。
   */
  trigger: RunTrigger
  status: RunStatus
  /** status='completed' 时为什么停。其余状态恒为 null。 */
  stop_reason: StopReason | null
  plan: PlanStep[]
  thinking_text: string
  tool_calls: Record<string, ToolCall>
  approvals: Record<string, ApprovalRequest>
  final_answer: string
  final_summary: string | null
  artifacts: Artifact[]
  // Record 而非数组：同一任务在一个 run 里会被反复推进（created -> in_progress
  // -> done），Record 天然按 id 去重，且保留首次插入顺序（与 tool_calls 一致）。
  tasks: Record<string, RunTask>
  citations: Citation[]
  handoffs: { from: string; to: string; reason: string | null; ts: string }[]
  usage: TokenUsage
  /** 轮次级的一行状态（上下文压缩之类）。空串 = 没有。 */
  progress: string
  error: string | null
  started_at: string | null
  finished_at: string | null
  last_event_id: number
  events: AgentEvent[]
  /**
   * 本轮收尾时刻仍在实例里跑着的后台任务。
   *
   * null = 引擎没上报（老 bridge / 其他引擎）；空数组 = 上报了且都跑完了。
   * 会话级的「后台任务运行中」横幅取最后一条已收尾 run 的这个值。
   */
  background_tasks: BackgroundTaskInfo[] | null
}

// 从工具结果里识别"工具上报成功(ok=true)但底层实际失败"的情况。
// 典型场景：exec/bash 命令以非零码退出时，openclaw 仍按"工具执行成功"上报，
// 把失败埋进 result（details.status=failed / exitCode!=0），UI 因而错误地显示
// 成功。这里从结果结构中提取失败信号与错误文本，让工具调用能正确标红并提示。
export function detectResultFailure(result: unknown): string | null {
  if (!result || typeof result !== 'object') return null
  const r = result as Record<string, unknown>
  // MCP 风格：结果对象自带 isError
  if (r.isError === true) {
    const msg = r.error
    return typeof msg === 'string' && msg.trim() ? msg : '工具返回错误'
  }
  const details = r.details
  if (details && typeof details === 'object') {
    const d = details as Record<string, unknown>
    const status = typeof d.status === 'string' ? d.status.toLowerCase() : ''
    const exitCode = d.exitCode
    const failedByStatus = status === 'failed' || status === 'error'
    const failedByExit = typeof exitCode === 'number' && exitCode !== 0
    if (failedByStatus || failedByExit) {
      const msg = d.aggregated ?? d.error ?? r.error
      if (typeof msg === 'string' && msg.trim()) return msg
      return typeof exitCode === 'number'
        ? `命令执行失败（exitCode ${exitCode}）`
        : '工具执行失败'
    }
  }
  return null
}

export function createEmptyRun(id: string): AgentRun {
  return {
    id, goal: '', model: '', trigger: 'user', status: 'pending', stop_reason: null,
    plan: [], thinking_text: '', tool_calls: {}, approvals: {},
    final_answer: '', final_summary: null,
    artifacts: [], tasks: {}, citations: [], handoffs: [],
    usage: { input_tokens: 0, output_tokens: 0, cached_tokens: 0 },
    progress: '',
    error: null, started_at: null, finished_at: null,
    last_event_id: 0, events: [], background_tasks: null,
  }
}

export function applyEvent(run: AgentRun, ev: AgentEvent): void {
  // Out-of-order guard: drop strictly older events, but always keep
  // last_event_id monotonic so reconnect knows where we are.
  if (ev.event_id <= run.last_event_id) {
    run.last_event_id = Math.max(run.last_event_id, ev.event_id)
    return
  }
  run.last_event_id = ev.event_id
  run.events.push(ev)

  switch (ev.type) {
    case 'run.started':
      run.goal = ev.goal
      run.model = ev.model
      run.trigger = ev.trigger ?? 'user'
      run.status = 'planning'
      run.started_at = ev.ts
      break
    case 'plan.created':
    case 'plan.updated':
      run.plan = ev.steps
      run.status = 'running'
      break
    case 'step.started':
      patchStep(run, ev.step_id, { status: 'running' })
      break
    case 'step.completed':
      patchStep(run, ev.step_id, {
        status: ev.status,
        summary: ev.summary ?? undefined,
      })
      break
    case 'thinking.delta':
      run.thinking_text += ev.delta
      break
    case 'tool.invoked':
      run.tool_calls[ev.call_id] = {
        call_id: ev.call_id, name: ev.name, source: ev.source,
        args: ev.args, args_raw: '', status: 'running', started_at: ev.ts,
      }
      break
    case 'tool.args_delta': {
      const c = run.tool_calls[ev.call_id]
      if (c) {
        c.args_raw = (c.args_raw ?? '') + ev.delta
        try {
          const parsed = JSON.parse(c.args_raw)
          if (parsed && typeof parsed === 'object') c.args = parsed
        } catch { /* partial JSON — keep showing raw */ }
      }
      break
    }
    case 'tool.progress': {
      const c = run.tool_calls[ev.call_id]
      if (c) {
        c.progress_message = ev.message
        c.progress_percent = ev.percent ?? null
      }
      break
    }
    case 'tool.completed': {
      const c = run.tool_calls[ev.call_id]
      if (c) {
        // ok=false 直接失败；ok=true 时再核查结果是否暗含失败（如命令非零退出）。
        const resultErr = detectResultFailure(ev.result)
        const failed = !ev.ok || resultErr != null
        c.status = failed ? 'failed' : 'done'
        c.result = ev.result
        c.error = ev.error ?? resultErr ?? null
        c.latency_ms = ev.latency_ms
        c.finished_at = ev.ts
        // 进度是在途状态。留着的话 toolCallLabel 会一直显示最后一条进度文案
        // 而不是耗时——dataagent 的父工具卡片上尤其明显，末尾停在
        // 「子智能体 X 完成」。
        c.progress_message = undefined
        c.progress_percent = null
      }
      break
    }
    case 'approval.required':
      run.approvals[ev.request_id] = {
        request_id: ev.request_id,
        tool_name: ev.tool_name,
        severity: ev.severity,
        summary: ev.summary,
        findings_count: ev.findings_count,
        params_text: ev.params_text ?? null,
        params: ev.params ?? null,
        exact_target: ev.exact_target ?? null,
        similar_target: ev.similar_target ?? null,
        expires_at: ev.expires_at ?? null,
        status: 'pending',
      }
      break
    case 'approval.resolved': {
      const ap = run.approvals[ev.request_id]
      if (ap) {
        ap.status = ev.status
        ap.scope = ev.scope ?? null
        // 本地乐观置态时已写过一份；引擎回来的这份是权威，直接覆盖。
        if (ev.answers) ap.answers = ev.answers
      }
      break
    }
    case 'message.delta':
      run.final_answer += ev.delta
      break
    case 'artifact.created':
      run.artifacts.push(ev.artifact)
      break
    case 'citation.added':
      run.citations.push(ev.citation)
      break
    case 'task.created':
      // 重放时 created 可能落在 updated 之后（run 末兜底补发的任务一律按
      // created 发）。已有记录就只补状态，别把已经推进过的卡片打回原形。
      run.tasks[ev.task.id] = { ...run.tasks[ev.task.id], ...ev.task }
      break
    case 'task.updated':
      run.tasks[ev.task.id] = {
        ...run.tasks[ev.task.id],
        ...ev.task,
        updated_ts: ev.ts,
        changed: ev.changed,
      }
      break
    case 'agent.handoff':
      run.handoffs.push({ from: ev.from, to: ev.to, reason: ev.reason ?? null, ts: ev.ts })
      break
    case 'run.completed':
      run.status = 'completed'
      // 存量事件没有这个字段，按当时唯一的语义（答完了）回落。
      run.stop_reason = ev.stop_reason ?? 'end_turn'
      run.usage = ev.usage
      run.final_summary = ev.final_summary ?? null
      run.finished_at = ev.ts
      run.background_tasks = ev.background_tasks ?? null
      settleRunningToolCalls(run, ev.ts)
      break
    case 'run.error':
      run.status = 'failed'
      run.error = ev.error
      run.finished_at = ev.ts
      run.background_tasks = ev.background_tasks ?? null
      settleRunningToolCalls(run, ev.ts)
      break
    case 'run.progress':
      // 空串是显式的「清掉」——这行不挂在任何一张会自己结束的卡片上，
      // 没有别的收尾时机。
      run.progress = ev.message
      break
    case 'run.paused':
      run.status = 'paused'
      break
    case 'run.resumed':
      run.status = 'running'
      // 方案卡确认后在同一条 run 上接着跑，留着 requires_action 会让「运行中」
      // 和「等你操作」同时成立。
      run.stop_reason = null
      break
    case 'run.aborted':
      run.status = 'aborted'
      run.finished_at = ev.ts
      settleRunningToolCalls(run, ev.ts)
      break
  }
}

/**
 * run 收尾时把还挂着的工具调用收敛成失败。
 *
 * 工具卡的终态只认 tool.result / tool.error 事件，而这些帧是会丢的——隧道抖一下、
 * 实例重启、审批等到超时，都可能让某次调用永远等不到结果。run 都结束了还显示
 * 「正在调用 X…」并一直计时，用户只能理解为界面卡死。
 */
function settleRunningToolCalls(run: AgentRun, ts: string): void {
  // run 收尾时轮次级那行也一并清掉：引擎只在状态**变化**时报，run 是异常结束的
  // 话（隧道断连、abort）那一帧不会来，留着就永远挂在那儿。
  run.progress = ''
  for (const tc of Object.values(run.tool_calls)) {
    if (tc.status !== 'running') continue
    tc.status = 'failed'
    tc.finished_at = ts
    tc.error = tc.error ?? '运行结束前未返回结果'
  }
}

function patchStep(run: AgentRun, stepId: string, patch: Partial<PlanStep>): void {
  const step = run.plan.find((s) => s.id === stepId)
  if (step) Object.assign(step, patch)
}

interface AgentRunState {
  runs: Record<string, AgentRun>
  /** 已经拉过（或正在拉）事件的 run，避免重复请求。 */
  loadedRuns: Record<string, 'loading' | 'done' | 'failed'>
  ensureRun: (id: string) => void
  ingest: (ev: AgentEvent) => void
  /**
   * 把一条**不在当前流里**的 run 的事件补进来。
   *
   * 用途是委派子 run 的下钻：编排的子 run 事件只落库不进 SSE（两条 run 的事件
   * 编号各自从 1 开始，混进同一条流会让断线重连的锚点不再单调），所以要看它的
   * 执行过程就得单独拉一次。
   *
   * 幂等：`applyEvent` 本来就会丢掉 `event_id` 不比已有大的事件，重复调用只是
   * 白跑一趟网络；`loadedRuns` 连这一趟也省了。
   */
  loadRun: (id: string) => Promise<void>
  markAborted: (id: string) => void
  /** 单聊把这一轮交给群聊后的本地收尾：不是取消，只是这条会话不再跟着长。 */
  markDetached: (id: string) => void
  markApprovalResolved: (
    runId: string,
    requestId: string,
    status: ApprovalStatus,
    answers?: Record<string, string>,
  ) => void
}

export const useAgentRunStore = create<AgentRunState>()(
  immer((set, get) => ({
    runs: {},
    loadedRuns: {},
    ensureRun: (id) =>
      set((state) => {
        if (!state.runs[id]) state.runs[id] = createEmptyRun(id)
      }),
    ingest: (ev) =>
      set((state) => {
        if (!state.runs[ev.run_id]) state.runs[ev.run_id] = createEmptyRun(ev.run_id)
        applyEvent(state.runs[ev.run_id], ev)
      }),
    loadRun: async (id) => {
      if (get().loadedRuns[id]) return
      set((state) => { state.loadedRuns[id] = 'loading' })
      try {
        const res = await api.get<{ events: AgentEvent[] }>(
          `/workbench/runs/${id}/events`,
        )
        set((state) => {
          if (!state.runs[id]) state.runs[id] = createEmptyRun(id)
          for (const ev of res.data.events || []) applyEvent(state.runs[id], ev)
          state.loadedRuns[id] = 'done'
        })
      } catch (e) {
        console.error('Failed to load run events', id, e)
        // 标 failed 而不是删掉：留着这个状态，UI 才能说「拉不到」而不是一直转圈。
        set((state) => { state.loadedRuns[id] = 'failed' })
      }
    },
    // Optimistic abort: flip the run to 'aborted' immediately on user cancel so
    // the UI leaves the "thinking" state without waiting for the backend's
    // run.aborted event. A real run.completed/run.error already in flight wins
    // (we don't override a terminal status).
    markAborted: (id) =>
      set((state) => {
        const run = state.runs[id]
        if (run && run.status !== 'completed' && run.status !== 'failed') {
          run.status = 'aborted'
          run.finished_at = new Date().toISOString()
          settleRunningToolCalls(run, run.finished_at)
        }
      }),
    // 台面交给群聊了：这条 run 在单聊里就此收尾。用 completed 而不是 aborted ——
    // 活没被取消，只是换了个地方干，标成「已取消」会让用户以为白点了一下。后续
    // 事件已经不再进这条会话（见 workbench store 的 dispatchHandedOff）。
    markDetached: (id) =>
      set((state) => {
        const run = state.runs[id]
        if (run && run.status !== 'completed' && run.status !== 'failed') {
          run.status = 'completed'
          run.finished_at = new Date().toISOString()
          settleRunningToolCalls(run, run.finished_at)
        }
      }),
    // Optimistic approval resolution: flip the card out of the pending state as
    // soon as the decision is accepted, without waiting for the engine's
    // approval.resolved event to travel back through the run stream. The real
    // event still arrives and wins (it may report 'expired' if the engine had
    // already timed the request out).
    markApprovalResolved: (runId, requestId, status, answers) =>
      set((state) => {
        const ap = state.runs[runId]?.approvals[requestId]
        if (ap && ap.status === 'pending') {
          ap.status = status
          if (answers) ap.answers = answers
        }
      }),
  })),
)
