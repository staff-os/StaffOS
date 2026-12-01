// deployProgress.ts — 以 fetch + ReadableStream 消费部署 SSE（EventSource 无法带 Bearer）。
// 对应后端 GET /api/v1/deploy/progress/{deploy_id}，事件名 deploy_progress。
import { getToken } from '@/lib/auth'

export interface DeployProgressEvent {
  percent?: number
  step?: number
  status?: 'in_progress' | 'success' | 'failed'
  message?: string
}

export async function consumeDeployProgress(
  deployId: string,
  onEvent: (ev: DeployProgressEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const token = getToken()
  const res = await fetch(`/api/v1/deploy/progress/${deployId}`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
    signal,
  })
  if (!res.ok || !res.body) throw new Error(`progress stream ${res.status}`)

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
      if (event === 'deploy_progress' && dataStr) {
        try {
          onEvent(JSON.parse(dataStr) as DeployProgressEvent)
        } catch {
          // ignore malformed event
        }
      }
    }
  }
}
