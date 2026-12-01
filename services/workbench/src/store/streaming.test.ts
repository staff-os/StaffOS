// 多会话并发流式：一个会话在跑时，另一个会话必须能独立发送、独立停止、独立结束。
// 回归的 bug：流式态曾是全局单值，导致新开的对话点发送被静默丢弃（按钮看着可点，
// 但守卫直接 return），且一条流结束会把另一条流的状态一起清掉。
import { beforeEach, describe, expect, it, vi } from 'vitest'

const streamCalls: {
  sessionId: string
  signal?: AbortSignal
  approvalLevel?: string
  resolve: () => void
}[] = []

vi.mock('@/lib/api', () => ({
  api: {
    get: vi.fn(async () => ({ data: { messages: [], runs: {}, sessions: [], files: [] } })),
    post: vi.fn(async () => ({ data: {} })),
    patch: vi.fn(async () => ({ data: {} })),
    delete: vi.fn(async () => ({ data: {} })),
  },
  downloadFile: vi.fn(),
}))

vi.mock('@/lib/sse', () => ({
  startAgentChatStream: vi.fn(
    (
      sessionId: string,
      _message: string,
      opts: { signal?: AbortSignal; approvalLevel?: string },
    ) =>
      new Promise<void>((resolve) => {
        streamCalls.push({
          sessionId,
          signal: opts.signal,
          approvalLevel: opts.approvalLevel,
          resolve,
        })
      }),
  ),
}))

const { isStreamingForCurrent, useWorkbenchStore } = await import('./workbench')

/** 直接把 store 摆到「已选中某会话」的状态，跳过建会话的网络往返。 */
function viewSession(id: string) {
  useWorkbenchStore.setState({
    currentSessionId: id,
    pendingInstanceId: null,
    messages: [],
    currentRunId: null,
    sessionRunIds: [],
  })
}

/** 等待 sendMessage 内部的 await 链推进到已发起流的那一步。 */
const flush = () => new Promise<void>((r) => setTimeout(r, 0))

describe('isStreamingForCurrent', () => {
  it('只认正在查看的会话，后台会话在跑不算', () => {
    expect(isStreamingForCurrent({ streamingSessions: ['a'], currentSessionId: 'a' })).toBe(true)
    expect(isStreamingForCurrent({ streamingSessions: ['a'], currentSessionId: 'b' })).toBe(false)
    expect(isStreamingForCurrent({ streamingSessions: [], currentSessionId: 'a' })).toBe(false)
    expect(isStreamingForCurrent({ streamingSessions: ['a'], currentSessionId: null })).toBe(false)
  })
})

describe('多会话并发流式', () => {
  beforeEach(() => {
    streamCalls.length = 0
    useWorkbenchStore.setState({ streamingSessions: [], messages: [], sessionRunIds: [] })
  })

  it('A 在跑时 B 仍能发起自己的流，两条流各自记账', async () => {
    viewSession('sess-a')
    void useWorkbenchStore.getState().sendMessage('第一条')
    await flush()
    expect(useWorkbenchStore.getState().streamingSessions).toEqual(['sess-a'])

    // 切到新对话再发送：这正是此前「点发送无反应」的路径。
    viewSession('sess-b')
    void useWorkbenchStore.getState().sendMessage('第二条')
    await flush()

    expect(streamCalls.map((c) => c.sessionId)).toEqual(['sess-a', 'sess-b'])
    expect(useWorkbenchStore.getState().streamingSessions).toEqual(['sess-a', 'sess-b'])
  })

  it('一条流结束只摘掉自己，另一条仍是流式态', async () => {
    viewSession('sess-a')
    void useWorkbenchStore.getState().sendMessage('第一条')
    await flush()
    viewSession('sess-b')
    void useWorkbenchStore.getState().sendMessage('第二条')
    await flush()

    streamCalls[0].resolve()
    await flush()

    expect(useWorkbenchStore.getState().streamingSessions).toEqual(['sess-b'])
  })

  it('点「新任务」离开在跑的会话后切回来，仍能恢复那条在跑的 run', async () => {
    viewSession('sess-a')
    void useWorkbenchStore.getState().sendMessage('第一条')
    await flush()
    useWorkbenchStore.setState({ currentRunId: 'run-a' })

    // 「新任务」不走 switchSession，快照同样要留下，否则切回去只能重新拉取，而
    // 流中途拉取拿不到未持久化的 run。
    useWorkbenchStore.getState().startNewConversation('inst-1')
    expect(useWorkbenchStore.getState().currentRunId).toBeNull()

    await useWorkbenchStore.getState().switchSession('sess-a')
    expect(useWorkbenchStore.getState().currentRunId).toBe('run-a')
  })

  it('切到其他页面再点回同一会话：不清空消息和 run 状态', async () => {
    // 回归 bug：用户在流式回复期间切到「智能体列表」等页面，再点回同一会话时，
    // switchSession 被同一个 session ID 调用，走完整清空+重拉路径，导致消息、
    // 工具调用、思考过程全部被清空，直到 API 返回才恢复。
    viewSession('sess-a')
    void useWorkbenchStore.getState().sendMessage('第一条')
    await flush()
    useWorkbenchStore.setState({
      currentRunId: 'run-a',
      messages: [
        { id: 'msg-1', sender_type: 'user', sender_name: '我', content: '第一条', created_at: '' },
      ],
    })

    // 切到其他页面（agents/knowledge 等）不改 currentSessionId，流继续在后台跑。
    // 用户从侧栏点回同一会话 → switchSession('sess-a') 被同一 ID 调用。
    await useWorkbenchStore.getState().switchSession('sess-a')

    // 消息和 run 状态不应被清空
    const s = useWorkbenchStore.getState()
    expect(s.currentRunId).toBe('run-a')
    expect(s.messages.length).toBe(1)
    expect(s.messages[0].content).toBe('第一条')
  })

  it('停止只掐断正在查看的会话，后台流不受影响', async () => {
    viewSession('sess-a')
    void useWorkbenchStore.getState().sendMessage('第一条')
    await flush()
    viewSession('sess-b')
    void useWorkbenchStore.getState().sendMessage('第二条')
    await flush()

    useWorkbenchStore.setState({ currentRunId: 'run-b' })
    await useWorkbenchStore.getState().abortCurrentRun()

    expect(streamCalls[0].signal?.aborted).toBe(false)
    expect(streamCalls[1].signal?.aborted).toBe(true)
    expect(useWorkbenchStore.getState().streamingSessions).toEqual(['sess-a'])
  })
})

// 回归的 bug：审批档位曾是 composer 的局部 state，从未随请求发出，选「自动执行」
// 照样弹审批卡。档位必须跟着每一次发送走，且两条发送入口都要带上。
describe('工具审批档位', () => {
  beforeEach(() => {
    streamCalls.length = 0
    useWorkbenchStore.setState({ streamingSessions: [], messages: [], sessionRunIds: [] })
    useWorkbenchStore.getState().setApprovalLevel('smart')
  })

  it('默认发 smart', async () => {
    viewSession('sess-a')
    void useWorkbenchStore.getState().sendMessage('你好')
    await flush()

    expect(streamCalls[0].approvalLevel).toBe('smart')
  })

  it('切换后的档位随下一次发送带上', async () => {
    viewSession('sess-a')
    useWorkbenchStore.getState().setApprovalLevel('off')
    void useWorkbenchStore.getState().sendMessage('自动执行')
    await flush()

    useWorkbenchStore.getState().setApprovalLevel('strict')
    void useWorkbenchStore.getState().sendMessage('严格模式')
    await flush()

    expect(streamCalls.map((c) => c.approvalLevel)).toEqual(['off', 'strict'])
  })
})
