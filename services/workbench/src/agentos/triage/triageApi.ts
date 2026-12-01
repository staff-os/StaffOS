// triageApi.ts — 智能体分诊。以 fetch + ReadableStream 消费 SSE（EventSource 无法带 Bearer），
// 与 newAgent/deployProgress.ts 同一套解析范式。
// 对应后端 POST /api/v1/workbench/triage，事件名 triage。
import { api } from '@/lib/api'
import { getToken } from '@/lib/auth'

export type TriageDecisionType = 'single' | 'group' | 'ask'

export interface TriageCandidate {
  instance_id: string
  name: string
  description: string
  summary: string
  keywords: string[]
  cluster_id: string
  online: boolean
  score: number
}

export interface TriageDecision {
  id: string
  objective: string
  decision: TriageDecisionType
  status: 'pending' | 'confirmed' | 'rejected' | 'done' | 'failed'
  chosen_ids: string[]
  coordinator_id: string | null
  confidence: number
  reason: string
  group_name: string
  llm_used: boolean
  needs_confirm: boolean
  candidates: TriageCandidate[]
  result_session_id: string | null
  result_workspace_id: string | null
}

export type TriageEvent =
  | { type: 'started'; objective: string }
  | { type: 'candidates'; candidates: TriageCandidate[] }
  | { type: 'decided'; decision: TriageDecision }
  | { type: 'confirm_required'; decision: TriageDecision }
  | { type: 'ready'; reused: boolean; decision: TriageDecision }
  | {
      type: 'failed'
      message: string
      message_key?: string
      retryable?: boolean
      candidates?: TriageCandidate[]
    }

export async function consumeTriage(
  objective: string,
  onEvent: (ev: TriageEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const token = getToken()
  const res = await fetch('/api/v1/workbench/triage', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify({ objective }),
    signal,
  })
  if (!res.ok || !res.body) {
    // 状态码只写进控制台：给用户看的必须是人话，不是 "triage stream 500"
    console.warn('[triage] stream request failed', res.status)
    throw new Error('智能分派服务暂时不可用')
  }

  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buf = ''

  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    buf += decoder.decode(value, { stream: true })
    let sep: number
    while ((sep = buf.indexOf('\n\n')) >= 0) {
      const block = buf.slice(0, sep)
      buf = buf.slice(sep + 2)
      let event = ''
      let dataStr = ''
      for (const line of block.split('\n')) {
        if (line.startsWith('event:')) event = line.slice(6).trim()
        else if (line.startsWith('data:')) dataStr += line.slice(5).trim()
      }
      if (event === 'triage' && dataStr) {
        try {
          onEvent(JSON.parse(dataStr) as TriageEvent)
        } catch {
          // ignore malformed event
        }
      }
    }
  }
}

export interface ConfirmPayload {
  approved: boolean
  agent_ids?: string[]
  coordinator_id?: string | null
  group_name?: string
}

export async function confirmTriage(
  decisionId: string,
  payload: ConfirmPayload,
): Promise<TriageDecision> {
  const res = await api.post<TriageDecision>(
    `/workbench/triage/${decisionId}/confirm`,
    payload,
  )
  return res.data
}

/** 冷启动时批量回填能力画像；失败不影响分诊（会退化为关键词匹配）。 */
export async function refreshProfiles(force = false): Promise<void> {
  await api.post('/workbench/triage/profiles/refresh', { force })
}
