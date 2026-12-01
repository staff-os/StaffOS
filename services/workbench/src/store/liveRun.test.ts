// 刷新页面之后接手还在跑的那一轮。
//
// 那一轮由后端的泵接着驱动（run_stream_hub），本端的 SSE 随旧页面一起没了。
// 前端靠轮询发现它、回放它，再把它当成「当前这一轮」—— 只补进 sessionRunIds
// 的话它只是历史，审批卡点不动、停止按钮也不出现。
import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('@/lib/api', () => ({
  api: {
    get: vi.fn(async () => ({ data: { messages: [], runs: {}, sessions: [], files: [] } })),
    post: vi.fn(async () => ({ data: {} })),
    patch: vi.fn(async () => ({ data: {} })),
    delete: vi.fn(async () => ({ data: {} })),
  },
  downloadFile: vi.fn(),
}))

vi.mock('@/lib/sse', () => ({ startAgentChatStream: vi.fn() }))

const { isStreamingForCurrent, useWorkbenchStore } = await import('./workbench')

function viewSession(id: string) {
  useWorkbenchStore.setState({
    currentSessionId: id,
    currentRunId: null,
    sessionRunIds: [],
    streamingSessions: [],
    adoptedLiveRuns: [],
    messages: [],
  })
}

describe('adoptLiveRun', () => {
  beforeEach(() => viewSession('sess-a'))

  it('接手的那一轮成为当前 run，会话同时进流式态', () => {
    useWorkbenchStore.getState().adoptLiveRun('sess-a', 'run-live')

    const s = useWorkbenchStore.getState()
    expect(s.currentRunId).toBe('run-live')
    expect(s.sessionRunIds).toEqual([])
    // 输入框该是停止态：这条会话确实还在输出。
    expect(isStreamingForCurrent(s)).toBe(true)
    // 但它不是本端持有的流 —— 混进 streamingSessions 会把 usePushedRunWatch
    // 自己的发现循环挡在门外，跟随一断就再也接不回来（2026-09-10 线上：会话
    // 卡在「思考中」11 分钟，后端那一轮其实早跑完了）。
    expect(s.streamingSessions).toEqual([])
    expect(s.adoptedLiveRuns).toEqual(['sess-a'])
  })

  it('上一轮让位给新接手的这一轮，进历史而不是被丢掉', () => {
    useWorkbenchStore.setState({ currentRunId: 'run-old' })

    useWorkbenchStore.getState().adoptLiveRun('sess-a', 'run-live')

    const s = useWorkbenchStore.getState()
    expect(s.currentRunId).toBe('run-live')
    expect(s.sessionRunIds).toEqual(['run-old'])
  })

  it('接手的 run 已经在历史里（先回放后接手）时不会重复出现', () => {
    useWorkbenchStore.setState({ sessionRunIds: ['run-live'], currentRunId: 'run-old' })

    useWorkbenchStore.getState().adoptLiveRun('sess-a', 'run-live')

    const s = useWorkbenchStore.getState()
    expect(s.currentRunId).toBe('run-live')
    expect(s.sessionRunIds).toEqual(['run-old'])
  })

  it('会话已经切走就不认了，别把别人的 run 挂到当前视图上', () => {
    useWorkbenchStore.getState().adoptLiveRun('sess-other', 'run-live')

    const s = useWorkbenchStore.getState()
    expect(s.currentRunId).toBeNull()
    expect(s.adoptedLiveRuns).toEqual([])
  })

  it('重复接手同一条是 no-op', () => {
    useWorkbenchStore.getState().adoptLiveRun('sess-a', 'run-live')
    useWorkbenchStore.getState().adoptLiveRun('sess-a', 'run-live')

    const s = useWorkbenchStore.getState()
    expect(s.currentRunId).toBe('run-live')
    expect(s.sessionRunIds).toEqual([])
    expect(s.adoptedLiveRuns).toEqual(['sess-a'])
  })
})

describe('releaseLiveRun', () => {
  it('接手的那一轮收尾后，输入框回到发送态', () => {
    viewSession('sess-a')
    useWorkbenchStore.getState().adoptLiveRun('sess-a', 'run-live')

    useWorkbenchStore.getState().releaseLiveRun('sess-a')

    expect(isStreamingForCurrent(useWorkbenchStore.getState())).toBe(false)
  })

  it('只摘这一条，别的会话不受影响', () => {
    viewSession('sess-a')
    useWorkbenchStore.setState({ adoptedLiveRuns: ['sess-a', 'sess-b'] })

    useWorkbenchStore.getState().releaseLiveRun('sess-a')

    expect(useWorkbenchStore.getState().adoptedLiveRuns).toEqual(['sess-b'])
  })

  it('不碰本端自己那条流：用户在接手期间开了新一轮也不会被摘掉', () => {
    viewSession('sess-a')
    useWorkbenchStore.setState({
      adoptedLiveRuns: ['sess-a'],
      streamingSessions: ['sess-a'],
    })

    useWorkbenchStore.getState().releaseLiveRun('sess-a')

    const s = useWorkbenchStore.getState()
    expect(s.streamingSessions).toEqual(['sess-a'])
    expect(isStreamingForCurrent(s)).toBe(true)
  })
})
