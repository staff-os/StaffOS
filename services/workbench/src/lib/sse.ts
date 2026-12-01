// Ported from staffos-portal/src/services/agent-run-stream.ts.
// Streams the workbench chat SSE and parses each `data:` frame into an
// AgentEvent. Framework-agnostic: just fetch + a ReadableStream reader.
import type { AgentEvent } from '@/lib/agent-events'
import { getToken } from '@/lib/auth'

export interface StreamOptions {
  onEvent: (ev: AgentEvent) => void
  onError?: (err: unknown) => void
  fileIds?: string[]
  /** 工具审批档位，后端透传给引擎的 request_context.approval_level。 */
  approvalLevel?: string
  signal?: AbortSignal
}

export async function startAgentChatStream(
  sessionId: string,
  message: string,
  opts: StreamOptions,
): Promise<void> {
  const token = getToken()
  const res = await fetch(`/api/v1/workbench/sessions/${sessionId}/chat`, {
    method: 'POST',
    headers: {
      Authorization: `Bearer ${token}`,
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
    },
    body: JSON.stringify({
      message,
      file_ids: opts.fileIds,
      approval_level: opts.approvalLevel,
    }),
    signal: opts.signal,
  })
  if (!res.ok || !res.body) {
    // Surface the backend's localized reason (e.g. 实例未连接) when present so
    // the caller can show it instead of an opaque status code.
    let detail = ''
    try {
      const body = await res.json()
      detail = body?.message || body?.data?.message || ''
    } catch { /* non-JSON body */ }
    opts.onError?.(new Error(detail || `HTTP ${res.status}`))
    return
  }
  await consumeSse(res.body, opts.onEvent, opts.onError)
}

export async function replayRunFrom(
  runId: string,
  sinceEventId: number,
  onEvent: (ev: AgentEvent) => void,
): Promise<number> {
  const token = getToken()
  const res = await fetch(
    `/api/v1/workbench/runs/${runId}/events?since=${sinceEventId}`,
    { headers: { Authorization: `Bearer ${token}` } },
  )
  if (!res.ok) return sinceEventId
  const body = await res.json()
  const events: AgentEvent[] = body.data.events
  for (const ev of events) onEvent(ev)
  return body.data.last_event_id ?? sinceEventId
}

/**
 * Read an SSE body frame by frame, handing `(eventName, data)` to `onFrame`.
 *
 * 一条流上可能有多种 event 名（调度流就同时发 `agent` 与 `dispatch`），
 * 按名字分派是调用方的事，这里只负责切帧。
 */
export async function consumeSseFrames(
  body: ReadableStream<Uint8Array>,
  onFrame: (eventName: string, data: string) => void,
  onError?: (e: unknown) => void,
): Promise<void> {
  const reader = body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      let idx: number
      while ((idx = buffer.indexOf('\n\n')) >= 0) {
        const block = buffer.slice(0, idx)
        buffer = buffer.slice(idx + 2)
        let eventName = ''
        let data = ''
        for (const line of block.split('\n')) {
          if (line.startsWith('event:')) eventName = line.slice(6).trim()
          else if (line.startsWith('data:')) data += line.slice(5).trimStart()
        }
        if (data) onFrame(eventName, data)
      }
    }
  } catch (e) {
    onError?.(e)
  }
}

/** Read an SSE body and hand each `data:` frame's parsed JSON to `onEvent`. */
export async function consumeSse<T>(
  body: ReadableStream<Uint8Array>,
  onEvent: (ev: T) => void,
  onError?: (e: unknown) => void,
): Promise<void> {
  await consumeSseFrames(
    body,
    (_name, data) => {
      try {
        onEvent(JSON.parse(data) as T)
      } catch (e) {
        onError?.(e)
      }
    },
    onError,
  )
}
