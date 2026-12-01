// workspaceEvents.ts — 订阅群聊（workspace）SSE 事件。
// 流程：POST /workspaces/sse-token 取短时 token → fetch GET /workspaces/{id}/events?token=
// 用 fetch + ReadableStream 解析（EventSource 不能带短 token 之外的控制）。
// 每个事件把事件名与解析后的 data payload 一并回调（流式渲染需要 payload）。
import { api } from '@/lib/api'

export type WorkspaceEventData = Record<string, unknown>

/** 订阅直到 signal abort；断流自动重连（取新 token）。onEvent 收到事件名与 data。 */
export async function subscribeWorkspaceEvents(
  workspaceId: string,
  onEvent: (eventName: string, data: WorkspaceEventData) => void,
  signal: AbortSignal,
): Promise<void> {
  while (!signal.aborted) {
    try {
      const { data } = await api.post<{ sse_token: string }>('/workspaces/sse-token', {})
      const token = data?.sse_token
      if (!token) throw new Error('no sse token')
      const res = await fetch(`/api/v1/workspaces/${workspaceId}/events?token=${encodeURIComponent(token)}`, { signal })
      if (!res.ok || !res.body) throw new Error(`events ${res.status}`)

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
          let name = 'message'
          const dataLines: string[] = []
          for (const line of block.split('\n')) {
            if (line.startsWith('event:')) name = line.slice(6).trim()
            else if (line.startsWith('data:')) dataLines.push(line.slice(5).trimStart())
          }
          if (dataLines.length === 0) continue
          let payload: WorkspaceEventData = {}
          try {
            const parsed = JSON.parse(dataLines.join('\n'))
            if (parsed && typeof parsed === 'object') payload = parsed as WorkspaceEventData
          } catch {
            /* 非 JSON data（如心跳）按空 payload 处理 */
          }
          onEvent(name, payload)
        }
      }
    } catch {
      if (signal.aborted) return
    }
    // 断流后稍等再重连（避免抖动）。
    if (!signal.aborted) await new Promise((r) => setTimeout(r, 1500))
  }
}
