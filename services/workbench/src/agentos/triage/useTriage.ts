// useTriage.ts — 分诊状态机。
// idle → recalling → deciding → (ready | confirming | failed)
// 落地动作（开单聊 / 进群）由调用方通过 onSingleReady / onGroupReady 承接：
// 本 hook 不碰会话与视图，避免和 AgentOSApp 的路由状态打成一团。
import { useCallback, useRef, useState } from 'react'
import {
  confirmTriage,
  consumeTriage,
  type TriageCandidate,
  type TriageDecision,
} from './triageApi'

export type TriagePhase = 'idle' | 'recalling' | 'deciding' | 'confirming' | 'ready' | 'failed'

export interface TriageHandlers {
  /** 单聊已就绪：绑定该员工并进入对话，首条消息由调用方发出。 */
  onSingleReady: (instanceId: string, sessionId: string | null) => void
  /** 群组已就绪：切到该工作区，首条消息由群聊视图发出。 */
  onGroupReady: (workspaceId: string) => void
}

export interface TriageState {
  phase: TriagePhase
  objective: string
  candidates: TriageCandidate[]
  decision: TriageDecision | null
  error: string
}

const INITIAL: TriageState = {
  phase: 'idle',
  objective: '',
  candidates: [],
  decision: null,
  error: '',
}

export function useTriage(handlers: TriageHandlers) {
  const [state, setState] = useState<TriageState>(INITIAL)
  const abortRef = useRef<AbortController | null>(null)

  const reset = useCallback(() => {
    abortRef.current?.abort()
    abortRef.current = null
    setState(INITIAL)
  }, [])

  const start = useCallback(
    async (objective: string) => {
      abortRef.current?.abort()
      const ac = new AbortController()
      abortRef.current = ac
      setState({ ...INITIAL, phase: 'recalling', objective })

      try {
        await consumeTriage(
          objective,
          (ev) => {
            switch (ev.type) {
              case 'started':
                setState((s) => ({ ...s, phase: 'recalling' }))
                break
              case 'candidates':
                setState((s) => ({ ...s, phase: 'deciding', candidates: ev.candidates }))
                break
              case 'decided':
                setState((s) => ({
                  ...s,
                  decision: ev.decision,
                  candidates: ev.decision.candidates.length ? ev.decision.candidates : s.candidates,
                }))
                break
              case 'confirm_required':
                setState((s) => ({ ...s, phase: 'confirming', decision: ev.decision }))
                break
              case 'ready':
                setState((s) => ({ ...s, phase: 'ready', decision: ev.decision }))
                if (ev.decision.decision === 'group' && ev.decision.result_workspace_id) {
                  handlers.onGroupReady(ev.decision.result_workspace_id)
                } else if (ev.decision.chosen_ids.length) {
                  handlers.onSingleReady(
                    ev.decision.chosen_ids[0],
                    ev.decision.result_session_id,
                  )
                }
                break
              case 'failed':
                // 后端把已召回的候选一起带回来了就用它：失败时仍能一键点选
                setState((s) => ({
                  ...s,
                  phase: 'failed',
                  error: ev.message,
                  candidates: ev.candidates?.length ? ev.candidates : s.candidates,
                }))
                break
            }
          },
          ac.signal,
        )
      } catch (e) {
        if (ac.signal.aborted) return
        setState((s) => ({
          ...s,
          phase: 'failed',
          error: e instanceof Error ? e.message : '智能分派失败，请稍后重试',
        }))
      }
    },
    [handlers],
  )

  /** 用户确认（可改选成员）；agentIds 长度为 1 时后端会落成单聊。 */
  const confirm = useCallback(
    async (agentIds: string[], coordinatorId?: string | null) => {
      const decision = state.decision
      if (!decision) return
      setState((s) => ({ ...s, phase: 'deciding' }))
      try {
        const done = await confirmTriage(decision.id, {
          approved: true,
          agent_ids: agentIds,
          coordinator_id: coordinatorId ?? decision.coordinator_id,
          group_name: decision.group_name,
        })
        setState((s) => ({ ...s, phase: 'ready', decision: done }))
        if (done.decision === 'group' && done.result_workspace_id) {
          handlers.onGroupReady(done.result_workspace_id)
        } else if (done.chosen_ids.length) {
          handlers.onSingleReady(done.chosen_ids[0], done.result_session_id)
        }
      } catch (e) {
        setState((s) => ({
          ...s,
          phase: 'failed',
          error: e instanceof Error ? e.message : '执行失败，请稍后重试',
        }))
      }
    },
    [state.decision, handlers],
  )

  /** 重跑同一个目标。失败多为瞬时（LLM 超时、网络抖动），重试比让用户重打一遍便宜。 */
  const retry = useCallback(() => {
    if (state.objective) void start(state.objective)
  }, [state.objective, start])

  const reject = useCallback(async () => {
    const decision = state.decision
    reset()
    if (!decision) return
    try {
      await confirmTriage(decision.id, { approved: false })
    } catch {
      // 否决只是留痕，失败无需打扰用户
    }
  }, [state.decision, reset])

  return {
    ...state,
    busy: state.phase === 'recalling' || state.phase === 'deciding',
    start,
    retry,
    confirm,
    reject,
    reset,
  }
}
