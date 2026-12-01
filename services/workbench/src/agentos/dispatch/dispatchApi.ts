// dispatchApi.ts — 统一工作入口（全局调度）。对应后端
// POST /api/v1/workbench/dispatch 与 /workbench/dispatch/{run_id}/confirm。
//
// 与 triage 的差别在于「干不干活」：triage 判断完把用户送去对应会话就结束，
// dispatch 判断完继续在同一条任务会话里执行并把结果流回来。
//
// 一条流上有两种 event 名：
//   event: agent    —— 标准 AgentEvent，直接喂给 agentRun store（协议与单聊一致）
//   event: dispatch —— 编排层元信息（候选、决策、确认门、每次委派的结果）
import { api } from '@/lib/api'
import type { AgentEvent } from '@/lib/agent-events'
import { getToken } from '@/lib/auth'
import { consumeSseFrames } from '@/lib/sse'

/** planner 的原始决策。`self` = 通用助手自己做，`clarify` = 先反问一句再判。 */
export type DispatchDecisionType = 'self' | 'clarify' | 'single' | 'group' | 'ask'

/**
 * 编排层的落点。`single` 与 `group` 在这里合并成 `delegate` —— 两者只差群里拉几个人。
 *
 * `clarify` 不在「自己做 / 交出去」这条轴上，它是「先别急着分岔」：助手问一句，
 * 用户在输入框里回答，下一轮从头再判一次。
 */
export type DispatchRoute = 'self' | 'clarify' | 'delegate'

export type DispatchState =
  | 'planning'
  | 'awaiting_confirm'
  /** 助手反问了一句，等用户在会话里回答。没有确认端点可点，出口是输入框。 */
  | 'clarifying'
  /** 反问已被回答，接力棒交给了新一轮 run。终态。 */
  | 'clarified'
  | 'delegating'
  | 'summarizing'
  | 'done'
  | 'failed'
  | 'cancelled'
  /** 用户点了「退回单聊继续」：群协作这条路他不要了（群保留不删）。 */
  | 'abandoned'

/** 建群方案里的一位成员。 */
export interface DispatchGroupMember {
  instance_id: string
  name: string
  /** 一句职责，用户扫方案卡时要的是「他来干嘛」而不是完整履历。 */
  role: string
  online: boolean
}

/**
 * 建群方案 —— 方案卡与建群成功卡共用的那份内容。
 *
 * **这不是已废除的确认门**：卡上是一份已经定好的方案，用户不操作也会由倒计时
 * 自动前进；确认门上是一堆候选，不选就卡死。改这里之前先读
 * docs/任务交互流程整理-通用助手与群聊升级.md §4.3 的对照表。
 */
export interface DispatchGroupPlan {
  group_name: string
  /** 群目标就是用户的原话，后端不改写。 */
  goal: string
  members: DispatchGroupMember[]
  coordinator_id: string | null
  /** 将同步过去的东西：`{ messages, attachments }` */
  context: { messages: number; attachments: number }
  /** 用户在方案卡「补充说明」里填的话，确认后才有。 */
  note?: string
}

export interface DispatchCandidate {
  instance_id: string
  name: string
  description: string
  summary: string
  keywords: string[]
  cluster_id: string
  online: boolean
  score: number
}

/** 决策类事件共有的载荷（decided / confirm_required）。 */
export interface DispatchDecision {
  dispatch_run_id: string
  triage_decision_id: string | null
  decision: DispatchDecisionType
  /** 后端 `orchestrator.route_of()` 的落点；回放老 run 时可能没有这个字段。 */
  route?: DispatchRoute
  chosen_ids: string[]
  coordinator_id: string | null
  confidence: number
  reason: string
  llm_used: boolean
  /** `route === 'delegate'` 时为真：有一张建群方案卡要摆。 */
  needs_confirm: boolean
  candidates: DispatchCandidate[]
  /** 仅 `confirm_required` 带；老 run 回放时可能没有。 */
  group_plan?: DispatchGroupPlan | null
}

export interface DispatchAction {
  kind: string
  instance_id: string
  agent: string
  child_run_id?: string
  status: string
  text?: string
  error?: string
  latency_ms?: number
  truncated?: boolean
}

export type DispatchEvent =
  | { type: 'started'; dispatch_run_id: string; objective: string }
  | { type: 'candidates'; dispatch_run_id: string; candidates: DispatchCandidate[] }
  | ({ type: 'decided' } & DispatchDecision)
  | ({ type: 'confirm_required' } & DispatchDecision)
  | {
      /**
       * 这一轮停在反问上。问题本身已经作为助手消息流进会话了，这条事件只是让
       * 前端知道「流结束了但事情没完」—— 出口是用户在输入框里回一句话，那句话
       * 会开出新一轮并把这轮的问答一并带上。
       */
      type: 'clarify'
      dispatch_run_id: string
      question: string
      reason: string
    }
  | {
      type: 'workspace_ready'
      dispatch_run_id: string
      workspace_id: string
    }
  /** 方案卡被否决：不建群，通用助手自己把这一轮做完。 */
  | { type: 'self_takeover'; dispatch_run_id: string }
  | {
      type: 'delegating'
      dispatch_run_id: string
      agent: string
      instance_id: string
      child_run_id: string
    }
  | {
      type: 'delegated'
      dispatch_run_id: string
      agent: string
      instance_id: string
      child_run_id?: string
      status: string
      latency_ms?: number
      error?: string
    }
  | {
      type: 'done'
      dispatch_run_id: string
      actions: DispatchAction[]
      budget_used: Record<string, number>
    }
  | { type: 'cancelled'; dispatch_run_id: string }
  | {
      type: 'failed'
      dispatch_run_id: string
      message: string
      message_key?: string
      retryable?: boolean
      candidates?: DispatchCandidate[]
    }

export interface DispatchStreamOptions {
  onAgentEvent: (ev: AgentEvent) => void
  onDispatchEvent: (ev: DispatchEvent) => void
  onError?: (err: unknown) => void
  signal?: AbortSignal
}

/**
 * 停在方案卡上的那次决策 —— 刷新后据此把卡重新摆出来。
 *
 * 候选由后端按 candidate_ids 重新加载：决策之后被收回权限、已下线的人不会还
 * 留在卡上等着被点。卡上另一半内容（建群方案）在 `DispatchRunOut.group_plan`。
 */
export interface DispatchDecisionSnapshot {
  decision: DispatchDecisionType
  chosen_ids: string[]
  coordinator_id: string | null
  confidence: number
  reason: string
  llm_used: boolean
  candidates: DispatchCandidate[]
}

export interface DispatchRunOut {
  id: string
  session_id: string
  objective: string
  state: DispatchState
  triage_decision_id: string | null
  actions: DispatchAction[]
  summary: string
  error: string
  budget_used: Record<string, number>
  /** 这一轮建出来的协作群。建群即转正，它同时出现在办公室列表里。 */
  workspace_id: string | null
  /** 是否已向用户弹出过保存为群组的提示。**只剩存量意义**，新 run 恒为 false。 */
  convert_prompted: boolean
  /**
   * 这一轮的建群方案，方案卡与建群成功卡共用。
   *
   * 它**不跟 `decision` 走**：确认之后 decision 就是 null 了，而成功卡在那之后
   * 才需要这份内容 —— 刷新一下页面卡还得能重建出来。存量 run 没有，为 null。
   */
  group_plan?: DispatchGroupPlan | null
  /** 仅 state === 'awaiting_confirm' 时非空，用于刷新后重建建群方案卡。 */
  decision: DispatchDecisionSnapshot | null
}

async function readErrorDetail(res: Response): Promise<string> {
  try {
    const body = await res.json()
    return body?.message || body?.data?.message || ''
  } catch {
    return ''
  }
}

async function pipe(res: Response, opts: DispatchStreamOptions): Promise<void> {
  await consumeSseFrames(
    res.body!,
    (name, data) => {
      try {
        if (name === 'dispatch') opts.onDispatchEvent(JSON.parse(data) as DispatchEvent)
        else opts.onAgentEvent(JSON.parse(data) as AgentEvent)
      } catch (e) {
        opts.onError?.(e)
      }
    },
    opts.onError,
  )
}

/**
 * 起一轮调度。返回承载本轮的任务会话 id（后端在响应头 X-Session-Id 上给出，
 * 早于任何事件到达 —— 前端要用它立刻切到会话视图，让用户看着活被干完）。
 */
export async function startDispatchStream(
  objective: string,
  sessionId: string | null,
  opts: DispatchStreamOptions & {
    /** 随这一轮目标带出去的附件（已上传到会话工作区）。 */
    fileIds?: string[]
    /** 工具审批档位，与单聊同一套语义，透传给执行这一轮的引擎。 */
    approvalLevel?: string
  },
): Promise<string | null> {
  const token = getToken()
  const res = await fetch('/api/v1/workbench/dispatch', {
    method: 'POST',
    headers: {
      Authorization: `Bearer ${token}`,
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
    },
    body: JSON.stringify({
      objective,
      session_id: sessionId,
      file_ids: opts.fileIds && opts.fileIds.length > 0 ? opts.fileIds : undefined,
      approval_level: opts.approvalLevel,
    }),
    signal: opts.signal,
  })
  if (!res.ok || !res.body) {
    const detail = await readErrorDetail(res)
    opts.onError?.(new Error(detail || `HTTP ${res.status}`))
    return null
  }
  const sid = res.headers.get('X-Session-Id')
  await pipe(res, opts)
  return sid
}

async function confirmStream(
  runId: string,
  body: Record<string, unknown>,
  opts: DispatchStreamOptions,
): Promise<void> {
  const token = getToken()
  const res = await fetch(`/api/v1/workbench/dispatch/${runId}/confirm`, {
    method: 'POST',
    headers: {
      Authorization: `Bearer ${token}`,
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
    },
    body: JSON.stringify(body),
    signal: opts.signal,
  })
  if (!res.ok || !res.body) {
    const detail = await readErrorDetail(res)
    opts.onError?.(new Error(detail || `HTTP ${res.status}`))
    return
  }
  await pipe(res, opts)
}

/**
 * 确认建群方案：建群、拉人、执行。agentIds 留空则用方案里原本的人选。
 * note 是「补充说明」里填的话，会并入首条群消息。
 */
export async function resumeDispatchStream(
  runId: string,
  agentIds: string[],
  opts: DispatchStreamOptions & { approvalLevel?: string },
  note = '',
): Promise<void> {
  await confirmStream(
    runId,
    {
      approved: true, agent_ids: agentIds, note,
      approval_level: opts.approvalLevel,
    },
    opts,
  )
}

/**
 * 否决建群方案 —— 卡上那句「先不建群，你继续帮我理一理」。
 *
 * 这**不是取消**：用户要的是助手接着说，所以这条路照样开流，正文流回同一条
 * 单聊。真要放弃整件事是另一回事，卡上没有那个按钮。
 */
export async function declineGroupStream(
  runId: string,
  opts: DispatchStreamOptions & { approvalLevel?: string },
): Promise<void> {
  await confirmStream(
    runId, { approved: false, approval_level: opts.approvalLevel }, opts,
  )
}

/** 拉一条编排的当前状态。刷新页面后据此决定是否还要显示确认门。 */
export async function fetchDispatchRun(runId: string): Promise<DispatchRunOut> {
  const res = await api.get<DispatchRunOut>(`/workbench/dispatch/${runId}`)
  return res.data
}

/** 列出一条任务会话里的全部编排（会话内可以多轮分派）。 */
export async function fetchSessionDispatchRuns(
  sessionId: string,
): Promise<DispatchRunOut[]> {
  const res = await api.get<DispatchRunOut[]>(
    `/workbench/dispatch/sessions/${sessionId}/runs`,
  )
  return res.data
}

/** 将临时群聊转为正式工作区（移除 is_temporary 标记）。 */
export async function convertTempWorkspace(runId: string): Promise<void> {
  await api.post(`/workbench/dispatch/${runId}/workspace/convert`)
}
