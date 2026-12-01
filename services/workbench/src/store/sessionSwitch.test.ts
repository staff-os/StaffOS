// 切换会话时晚到的消息响应不能污染当前视图。
//
// 回归的 bug（2026-09-10 线上）：新会话刚发出第一句话，上一条会话的历史姗姗来
// 迟，`set({ messages })` 无条件盖了上去 —— 看着就像「新发的消息跑进了旧会话」。
// 事件多的会话（长任务那种）尤其明显：run events 分帧重放要好几秒，
// `set({ sessionRunIds })` 落得比消息还晚。
import { beforeEach, describe, expect, it, vi } from 'vitest'

/** 每条会话的消息响应，以及它要拖多久才回来。 */
const fixtures: Record<string, { delayMs: number; messages: unknown[]; runs: unknown }> = {}

vi.mock('@/lib/api', () => ({
  api: {
    get: vi.fn(async (url: string) => {
      const m = /sessions\/([^/]+)\/messages/.exec(url)
      if (m) {
        const f = fixtures[m[1]!] ?? { delayMs: 0, messages: [], runs: {} }
        if (f.delayMs) await new Promise((r) => setTimeout(r, f.delayMs))
        return { data: { messages: f.messages, runs: f.runs } }
      }
      return { data: { items: [], sessions: [], files: [], runs: [] } }
    }),
    post: vi.fn(async () => ({ data: {} })),
    patch: vi.fn(async () => ({ data: {} })),
    delete: vi.fn(async () => ({ data: {} })),
  },
  downloadFile: vi.fn(),
}))

vi.mock('@/lib/sse', () => ({ startAgentChatStream: vi.fn(), replayRunFrom: vi.fn() }))

const { useWorkbenchStore } = await import('./workbench')

const msg = (id: string, content: string, runId: string | null = null) => ({
  id, sender_type: 'agent', sender_name: 'AI助手', content,
  created_at: '2026-09-10T14:10:00+08:00', attachments: null, run_id: runId,
})

const settle = () => new Promise<void>((r) => setTimeout(r, 60))

describe('switchSession 的响应竞态', () => {
  beforeEach(() => {
    for (const k of Object.keys(fixtures)) delete fixtures[k]
    useWorkbenchStore.setState({
      currentSessionId: null,
      messages: [],
      sessionRunIds: [],
      currentRunId: null,
      streamingSessions: [],
      sessions: [],
    })
  })

  it('慢会话的消息晚到时被丢弃，不覆盖已经切过去的新会话', async () => {
    fixtures['slow'] = { delayMs: 40, messages: [msg('m-old', '旧会话的长篇回复')], runs: {} }
    fixtures['fast'] = { delayMs: 0, messages: [msg('m-new', '新会话的第一句')], runs: {} }

    const slow = useWorkbenchStore.getState().switchSession('slow')
    const fast = useWorkbenchStore.getState().switchSession('fast')
    await Promise.all([slow, fast])
    await settle()

    const s = useWorkbenchStore.getState()
    expect(s.currentSessionId).toBe('fast')
    expect(s.messages.map((m) => m.id)).toEqual(['m-new'])
  })

  it('慢会话的 run 也不会挂到新视图的时间线上', async () => {
    fixtures['slow'] = {
      delayMs: 40,
      messages: [msg('m-old', '旧会话的长篇回复', 'run-old')],
      runs: {
        'run-old': {
          events: [
            { type: 'run.started', event_id: 1, run_id: 'run-old', ts: 't1' },
            { type: 'run.completed', event_id: 2, run_id: 'run-old', ts: 't2' },
          ],
        },
      },
    }
    fixtures['fast'] = { delayMs: 0, messages: [msg('m-new', '新会话的第一句')], runs: {} }

    const slow = useWorkbenchStore.getState().switchSession('slow')
    const fast = useWorkbenchStore.getState().switchSession('fast')
    await Promise.all([slow, fast])
    await settle()

    expect(useWorkbenchStore.getState().sessionRunIds).toEqual([])
  })

  it('没被切走时照常渲染', async () => {
    fixtures['only'] = { delayMs: 5, messages: [msg('m-1', '正常加载', 'run-1')], runs: {
      'run-1': { events: [{ type: 'run.completed', event_id: 1, run_id: 'run-1', ts: 't1' }] },
    } }

    await useWorkbenchStore.getState().switchSession('only')
    await settle()

    const s = useWorkbenchStore.getState()
    expect(s.messages.map((m) => m.id)).toEqual(['m-1'])
    expect(s.sessionRunIds).toEqual(['run-1'])
    expect(s.messagesLoading).toBe(false)
  })
})
