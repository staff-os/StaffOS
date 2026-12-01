// 统一工作入口的会话编排：一条任务会话里可以反复重新分派，确认门要能放行，
// 失败必须留下可点选的出路（分派是提效功能，不允许变成死路）。
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { DispatchEvent, DispatchStreamOptions } from '@/agentos/dispatch/dispatchApi'

// 每次调用记一笔，并把 opts 留给测试自己驱动事件 —— 真流由 fetch 推，这里由测试推。
type StartOpts = DispatchStreamOptions & { fileIds?: string[]; approvalLevel?: string }
const startCalls: { objective: string; sessionId: string | null; opts: StartOpts }[] = []
const resumeCalls: { runId: string; agentIds: string[]; note: string; opts: DispatchStreamOptions }[] = []
const declineCalls: { runId: string; opts: DispatchStreamOptions }[] = []

vi.mock('@/lib/api', () => ({
  ApiError: class ApiError extends Error {},
  api: {
    get: vi.fn(async () => ({ data: { messages: [], runs: {}, sessions: [], files: [] } })),
    post: vi.fn(async (url: string) => ({
      data: url === '/workbench/sessions'
        ? { id: 'sess-1', title: 't', status: 'active', kind: 'dispatch', instance_id: null }
        : {},
    })),
    patch: vi.fn(async () => ({ data: {} })),
    delete: vi.fn(async () => ({ data: {} })),
  },
  downloadFile: vi.fn(),
}))

vi.mock('@/lib/sse', () => ({ startAgentChatStream: vi.fn() }))

vi.mock('@/agentos/dispatch/dispatchApi', () => ({
  startDispatchStream: vi.fn(
    (objective: string, sessionId: string | null, opts: StartOpts) =>
      new Promise<string | null>((resolve) => {
        startCalls.push({ objective, sessionId, opts })
        finishers.push(() => resolve(sessionId))
      }),
  ),
  resumeDispatchStream: vi.fn(
    (runId: string, agentIds: string[], opts: DispatchStreamOptions, note = '') =>
      new Promise<void>((resolve) => {
        resumeCalls.push({ runId, agentIds, note, opts })
        finishers.push(() => resolve())
      }),
  ),
  // 否决建群同样是一条流：用户要的是助手接着说，不是把这一轮扔掉
  declineGroupStream: vi.fn(
    (runId: string, opts: DispatchStreamOptions) =>
      new Promise<void>((resolve) => {
        declineCalls.push({ runId, opts })
        finishers.push(() => resolve())
      }),
  ),
  fetchSessionDispatchRuns: vi.fn(async () => sessionRuns),
}))

// 未结束的流的 resolve 句柄，测试按需收尾
const finishers: (() => void)[] = []
// restoreDispatchGate 拉到的历史编排，按用例设置
let sessionRuns: unknown[] = []

const { useWorkbenchStore } = await import('@/store/workbench')
const { useAgentRunStore } = await import('@/store/agentRun')
const { api } = await import('@/lib/api')

const candidate = {
  instance_id: 'inst-a',
  name: '数据分析师',
  description: '',
  summary: '',
  keywords: [],
  cluster_id: 'c1',
  online: true,
  score: 0.8,
}

function confirmRequired(runId = 'disp-1'): DispatchEvent {
  return {
    type: 'confirm_required',
    dispatch_run_id: runId,
    decision: 'group',
    chosen_ids: ['inst-a'],
    coordinator_id: 'inst-a',
    confidence: 0.6,
    reason: '需要多人协作',
    triage_decision_id: 'dec-1',
    llm_used: true,
    needs_confirm: true,
    candidates: [candidate],
    group_plan: groupPlan,
  }
}

/** 建群方案：方案卡与建群成功卡共用的那份内容，摆卡时随事件一起下来。 */
const groupPlan = {
  group_name: '毛利分析',
  goal: '做个方案',
  members: [{ instance_id: 'inst-a', name: '数据分析师', role: '负责数据口径', online: true }],
  coordinator_id: 'inst-a',
  context: { messages: 6, attachments: 2 },
}

/** 决策已定人、后端不会停门 —— 用户不用选，直接开干。 */
function decided(overrides: Partial<DispatchEvent> = {}): DispatchEvent {
  return {
    type: 'decided',
    dispatch_run_id: 'disp-1',
    decision: 'single',
    chosen_ids: ['inst-a'],
    coordinator_id: null,
    confidence: 0.82,
    reason: '他装了数据分析技能',
    triage_decision_id: 'dec-1',
    llm_used: true,
    needs_confirm: false,
    candidates: [candidate],
    ...overrides,
  } as DispatchEvent
}

beforeEach(() => {
  startCalls.length = 0
  resumeCalls.length = 0
  declineCalls.length = 0
  finishers.length = 0
  sessionRuns = []
  vi.mocked(api.post).mockClear()
  useWorkbenchStore.setState({
    sessions: [],
    currentSessionId: null,
    pendingInstanceId: null,
    availableInstances: [],
    pendingFiles: [],
    approvalLevel: 'smart',
    messages: [],
    currentRunId: null,
    sessionRunIds: [],
    streamingSessions: [],
    dispatchGate: null,
    dispatchGroup: null,
    dispatchWorkspaceId: null,
    dispatchAssignment: null,
    dispatchFallback: null,
    dispatchStarting: false,
    dispatchHandedOff: [],
  })
  useAgentRunStore.setState({ runs: {} })
})

describe('startDispatch', () => {
  it('新建任务会话并把目标乐观上屏', async () => {
    const p = useWorkbenchStore.getState().startDispatch('把这周的数据整理一下')
    await vi.waitFor(() => expect(startCalls).toHaveLength(1))

    const s = useWorkbenchStore.getState()
    expect(s.currentSessionId).toBe('sess-1')
    expect(s.sessions[0].kind).toBe('dispatch')
    expect(s.messages.map((m) => m.content)).toEqual(['把这周的数据整理一下'])
    expect(s.streamingSessions).toContain('sess-1')
    expect(s.dispatchStarting).toBe(true)
    expect(startCalls[0].sessionId).toBe('sess-1')

    finishers[0]()
    await p
    expect(useWorkbenchStore.getState().dispatchStarting).toBe(false)
    expect(useWorkbenchStore.getState().streamingSessions).not.toContain('sess-1')
  })

  it('已在任务会话里则复用它，并把上一轮 run 归档', async () => {
    useWorkbenchStore.setState({
      sessions: [{ id: 'sess-9', kind: 'dispatch', instance_id: null } as never],
      currentSessionId: 'sess-9',
      currentRunId: 'run-prev',
    })

    const p = useWorkbenchStore.getState().startDispatch('再来一轮')
    await vi.waitFor(() => expect(startCalls).toHaveLength(1))

    expect(startCalls[0].sessionId).toBe('sess-9')
    expect(useWorkbenchStore.getState().sessionRunIds).toEqual(['run-prev'])
    expect(useWorkbenchStore.getState().sessions).toHaveLength(1)

    finishers[0]()
    await p
  })

  it('建会话的往返期间目标就已经在屏幕上了', async () => {
    // 调用方是同步切到对话视图的，而建会话要一次网络往返。等它回来才渲染，这段
    // 时间视图里是上一条会话的内容 —— 用户看到的就是「我刚输入的东西没了」。
    let releaseCreate: () => void = () => {}
    vi.mocked(api.post).mockImplementationOnce(
      () => new Promise((resolve) => {
        releaseCreate = () => resolve({
          data: { id: 'sess-1', title: 't', status: 'active', kind: 'dispatch', instance_id: null },
        } as never)
      }),
    )
    useWorkbenchStore.setState({
      sessions: [{ id: 'sess-old', kind: 'agent', instance_id: 'inst-x' } as never],
      currentSessionId: 'sess-old',
      messages: [{ id: 'm1', sender_type: 'user', sender_name: '我', content: '上一条会话的旧消息', created_at: '' }],
    })

    const p = useWorkbenchStore.getState().startDispatch('把这周的数据整理一下')

    // 会话还没建好，但目标已经上屏，且旧会话的内容没有残留
    expect(startCalls).toHaveLength(0)
    expect(useWorkbenchStore.getState().messages.map((m) => m.content))
      .toEqual(['把这周的数据整理一下'])

    releaseCreate()
    await vi.waitFor(() => expect(startCalls).toHaveLength(1))
    // 建好之后也只有这一条，不能因为「先摆一次、建完再补一次」变成两条
    expect(useWorkbenchStore.getState().messages.map((m) => m.content))
      .toEqual(['把这周的数据整理一下'])

    finishers[0]()
    await p
  })

  it('会话建不出来时把上一条会话的视图放回去', async () => {
    vi.mocked(api.post).mockImplementationOnce(async () => { throw new Error('HTTP 500') })
    const old = [{ id: 'm1', sender_type: 'user', sender_name: '我', content: '旧消息', created_at: '' }]
    useWorkbenchStore.setState({
      sessions: [{ id: 'sess-old', kind: 'agent', instance_id: 'inst-x' } as never],
      currentSessionId: 'sess-old',
      messages: old,
      currentRunId: 'run-old',
    })

    expect(await useWorkbenchStore.getState().startDispatch('做点什么')).toBeNull()

    const s = useWorkbenchStore.getState()
    expect(s.messages).toEqual(old)
    expect(s.currentRunId).toBe('run-old')
    expect(s.dispatchStarting).toBe(false)
    expect(startCalls).toHaveLength(0)
  })

  it('附件与审批档位随这一轮目标一起带出去', async () => {
    // 通用助手的会话从单聊挪到调度链路，附件不能在这一步掉队 —— 那是功能退化。
    useWorkbenchStore.setState({
      pendingFiles: [{ id: 'file-1', name: '销售明细.xlsx' }],
      approvalLevel: 'strict',
    })

    const p = useWorkbenchStore.getState().startDispatch('按这份明细做个同比')
    await vi.waitFor(() => expect(startCalls).toHaveLength(1))

    expect(startCalls[0].opts.fileIds).toEqual(['file-1'])
    expect(startCalls[0].opts.approvalLevel).toBe('strict')
    const s = useWorkbenchStore.getState()
    expect(s.messages[0].files).toEqual([{ id: 'file-1', name: '销售明细.xlsx' }])
    // 已经发出去了，输入框里的暂存要清掉，否则下一轮会重复带一遍
    expect(s.pendingFiles).toEqual([])

    finishers[0]()
    await p
  })

  it('当前是单聊会话时另建任务会话，不混进那条单聊', async () => {
    useWorkbenchStore.setState({
      sessions: [{ id: 'sess-agent', kind: 'agent', instance_id: 'inst-x' } as never],
      currentSessionId: 'sess-agent',
    })

    const p = useWorkbenchStore.getState().startDispatch('换个活')
    await vi.waitFor(() => expect(startCalls).toHaveLength(1))

    expect(startCalls[0].sessionId).toBe('sess-1')
    expect(useWorkbenchStore.getState().pendingInstanceId).toBeNull()

    finishers[0]()
    await p
  })
})

describe('通用助手的待发起会话', () => {
  it('落成任务会话而不是绑实例的单聊', async () => {
    // 「先传附件、后发送」会先把待发起会话坐实（上传要有会话可挂）。这一步若按
    // 普通单聊落库，紧接着的 startDispatch 会再建一条任务会话，左栏留下空壳。
    useWorkbenchStore.setState({
      availableInstances: [
        { id: 'inst-ga', name: '通用助手', status: 'running', runtime: 'qwenpaw', tunnel_connected: true, is_general_assistant: true },
      ],
      pendingInstanceId: 'inst-ga',
      pendingModel: null,
      pendingSkillSlugs: [],
      pendingKbIds: [],
    })

    expect(await useWorkbenchStore.getState().promotePendingSession()).toBe('sess-1')

    const body = vi.mocked(api.post).mock.calls.at(-1)?.[1] as Record<string, unknown>
    expect(body.kind).toBe('dispatch')
    expect(body.instance_id).toBeNull()
  })

  it('其他员工照旧落成绑实例的单聊', async () => {
    useWorkbenchStore.setState({
      availableInstances: [
        { id: 'inst-a', name: '数据分析师', status: 'running', runtime: 'qwenpaw', tunnel_connected: true },
      ],
      pendingInstanceId: 'inst-a',
      pendingModel: null,
      pendingSkillSlugs: [],
      pendingKbIds: [],
    })

    await useWorkbenchStore.getState().promotePendingSession()

    const body = vi.mocked(api.post).mock.calls.at(-1)?.[1] as Record<string, unknown>
    expect(body.kind).toBe('agent')
    expect(body.instance_id).toBe('inst-a')
  })
})

describe('确认门', () => {
  it('confirm_required 事件停在门上，放行后接着同一条编排', async () => {
    const p = useWorkbenchStore.getState().startDispatch('做个方案')
    await vi.waitFor(() => expect(startCalls).toHaveLength(1))
    startCalls[0].opts.onDispatchEvent(confirmRequired())

    const gate = useWorkbenchStore.getState().dispatchGate
    expect(gate?.runId).toBe('disp-1')
    expect(gate?.sessionId).toBe('sess-1')
    expect(gate?.objective).toBe('做个方案')
    expect(gate?.candidates).toHaveLength(1)

    finishers[0]()
    await p

    const q = useWorkbenchStore.getState().confirmDispatch(['inst-a', 'inst-b'], '预算别超 5 万')
    await vi.waitFor(() => expect(resumeCalls).toHaveLength(1))
    expect(resumeCalls[0].runId).toBe('disp-1')
    expect(resumeCalls[0].agentIds).toEqual(['inst-a', 'inst-b'])
    expect(resumeCalls[0].note).toBe('预算别超 5 万')
    // 门已经放行，卡片不该继续挂在界面上
    expect(useWorkbenchStore.getState().dispatchGate).toBeNull()

    finishers[1]()
    await q
  })

  it('方案卡上的内容跟着走进成功卡：清门时不能把它一起扔了', async () => {
    const p = useWorkbenchStore.getState().startDispatch('做个方案')
    await vi.waitFor(() => expect(startCalls).toHaveLength(1))
    startCalls[0].opts.onDispatchEvent(confirmRequired())
    expect(useWorkbenchStore.getState().dispatchGate?.groupPlan?.group_name).toBe('毛利分析')
    finishers[0]()
    await p

    const q = useWorkbenchStore.getState().confirmDispatch(['inst-a'])
    await vi.waitFor(() => expect(resumeCalls).toHaveLength(1))
    // 群还没建出来，卡上先只有方案；workspace_ready 到了才补 id
    const pending = useWorkbenchStore.getState().dispatchGroup
    expect(pending?.plan?.group_name).toBe('毛利分析')
    expect(pending?.workspaceId).toBeNull()

    resumeCalls[0].opts.onDispatchEvent({
      type: 'workspace_ready', dispatch_run_id: 'disp-1', workspace_id: 'ws-1',
    })
    const ready = useWorkbenchStore.getState().dispatchGroup
    expect(ready?.workspaceId).toBe('ws-1')
    expect(ready?.plan?.members).toHaveLength(1)

    finishers[1]()
    await q
  })

  it('「先不建群」照样开一条流：用户要的是助手接着说，不是把这一轮扔掉', async () => {
    const p = useWorkbenchStore.getState().startDispatch('做个方案')
    await vi.waitFor(() => expect(startCalls).toHaveLength(1))
    startCalls[0].opts.onDispatchEvent(confirmRequired())
    finishers[0]()
    await p

    const q = useWorkbenchStore.getState().rejectDispatchGate()
    await vi.waitFor(() => expect(declineCalls).toHaveLength(1))
    expect(declineCalls[0].runId).toBe('disp-1')
    expect(resumeCalls).toHaveLength(0)
    expect(useWorkbenchStore.getState().dispatchGate).toBeNull()
    expect(useWorkbenchStore.getState().dispatchGroup).toBeNull()

    finishers[1]()
    await q
  })
})

describe('建群之后', () => {
  /** 摆卡 → 确认 → 群就绪。返回这条流的 opts，供用例继续推事件。 */
  async function upToGroup(): Promise<DispatchStreamOptions> {
    const p = useWorkbenchStore.getState().startDispatch('做个方案')
    await vi.waitFor(() => expect(startCalls).toHaveLength(1))
    startCalls[0].opts.onDispatchEvent(confirmRequired())
    finishers[0]()
    await p
    const q = useWorkbenchStore.getState().confirmDispatch(['inst-a'])
    await vi.waitFor(() => expect(resumeCalls).toHaveLength(1))
    resumeCalls[0].opts.onDispatchEvent({
      type: 'workspace_ready', dispatch_run_id: 'disp-1', workspace_id: 'ws-1',
    })
    finishers[1]()
    await q
    return resumeCalls[0].opts
  }

  it('群建好后 dispatchGroup 就绪、单聊 run 已收尾（§7-3 修订：自动跳转）', async () => {
    await upToGroup()
    const s = useWorkbenchStore.getState()
    // dispatchGroup 带上 workspaceId，AgentOSApp 的 useEffect 会据此跳转
    expect(s.dispatchWorkspaceId).toBe('ws-1')
    expect(s.dispatchGroup?.workspaceId).toBe('ws-1')
    // 单聊的 run 已收尾：streamingSessions 不再含这条会话
    expect(s.streamingSessions).not.toContain('sess-1')
    // dispatchHandedOff 标记了这条会话：后续事件不再落到单聊
    expect(s.dispatchHandedOff).toContain('sess-1')
  })

  it('助手接管这一轮时收掉成功卡：群这条路已经不作数了', async () => {
    const opts = await upToGroup()
    opts.onDispatchEvent({ type: 'self_takeover', dispatch_run_id: 'disp-1' })
    const s = useWorkbenchStore.getState()
    expect(s.dispatchGroup).toBeNull()
    expect(s.dispatchWorkspaceId).toBeNull()
  })

  it('跳转到群聊后单聊停在那一刻：run 收尾、后续事件不再往这条会话里写', async () => {
    // 「生成回复中…」不能跟着群里的委派一直转，两边同时长内容用户也分不清看哪边。
    const p = useWorkbenchStore.getState().startDispatch('做个方案')
    await vi.waitFor(() => expect(startCalls).toHaveLength(1))
    const opts = startCalls[0].opts
    opts.onAgentEvent({
      type: 'run.started', event_id: 1, run_id: 'run-1', ts: 't1',
      goal: '做个方案', model: 'm', agent: '通用助手',
    })
    const sid = useWorkbenchStore.getState().currentSessionId!
    expect(useWorkbenchStore.getState().currentRunId).toBe('run-1')

    useWorkbenchStore.getState().handOffToGroup(sid)

    expect(useWorkbenchStore.getState().streamingSessions).not.toContain(sid)
    // 收尾按「完成」而不是「已取消」：活还在群里跑着，只是不在这儿看了
    expect(useAgentRunStore.getState().runs['run-1'].status).toBe('completed')

    // 流没断（断了后端会把这一轮判成客户端离开→取消），但事件不再落到单聊
    opts.onAgentEvent({ type: 'message.delta', event_id: 2, run_id: 'run-1', ts: 't2', delta: '委派给数据分析师…' })
    expect(useAgentRunStore.getState().runs['run-1'].final_answer).toBe('')

    finishers[0]()
    await p
  })

  it('用户又在这条任务会话里说话时，回音重新回到单聊', async () => {
    const p = useWorkbenchStore.getState().startDispatch('做个方案')
    await vi.waitFor(() => expect(startCalls).toHaveLength(1))
    const sid = useWorkbenchStore.getState().currentSessionId!
    useWorkbenchStore.getState().handOffToGroup(sid)
    finishers[0]()
    await p

    const q = useWorkbenchStore.getState().startDispatch('再补一件事')
    await vi.waitFor(() => expect(startCalls).toHaveLength(2))
    expect(useWorkbenchStore.getState().dispatchHandedOff).not.toContain(sid)

    startCalls[1].opts.onAgentEvent({ type: 'message.delta', event_id: 1, run_id: 'run-2', ts: 't', delta: '好的' })
    expect(useAgentRunStore.getState().runs['run-2'].final_answer).toBe('好的')

    finishers[1]()
    await q
  })

})

describe('放行执行', () => {
  it('决策达标就直接开干，只留一个换人出口，不要求用户先点头', async () => {
    const p = useWorkbenchStore.getState().startDispatch('算一下上季度毛利')
    await vi.waitFor(() => expect(startCalls).toHaveLength(1))
    startCalls[0].opts.onDispatchEvent(decided())

    const s = useWorkbenchStore.getState()
    expect(s.dispatchGate).toBeNull()
    expect(s.dispatchAssignment?.chosenIds).toEqual(['inst-a'])
    expect(s.dispatchAssignment?.reason).toBe('他装了数据分析技能')
    expect(s.dispatchAssignment?.candidates).toHaveLength(1)

    finishers[0]()
    await p
  })

  it('通用助手自己接下的那一轮不摆换人卡：没有「交给谁」这回事', async () => {
    const p = useWorkbenchStore.getState().startDispatch('帮我算个数')
    await vi.waitFor(() => expect(startCalls).toHaveLength(1))
    startCalls[0].opts.onDispatchEvent(
      decided({ decision: 'self', route: 'self', chosen_ids: [] } as never),
    )

    const s = useWorkbenchStore.getState()
    expect(s.dispatchAssignment).toBeNull()
    expect(s.dispatchGate).toBeNull()

    finishers[0]()
    await p
  })

  it('这一轮先反问时不摆任何卡：用户要做的就是回一句话', async () => {
    const p = useWorkbenchStore.getState().startDispatch('把这批数据导进系统')
    await vi.waitFor(() => expect(startCalls).toHaveLength(1))
    startCalls[0].opts.onDispatchEvent(
      decided({ decision: 'clarify', route: 'clarify', chosen_ids: [] } as never),
    )
    startCalls[0].opts.onDispatchEvent({
      type: 'clarify',
      dispatch_run_id: 'disp-1',
      question: '你是要导进 CRM 还是 ERP？',
      reason: '不知道是哪个系统',
    } as never)

    const s = useWorkbenchStore.getState()
    expect(s.dispatchAssignment).toBeNull()
    expect(s.dispatchGate).toBeNull()
    expect(s.dispatchFallback).toBeNull()

    finishers[0]()
    await p
  })

  it('反问会收掉上一轮留下的卡：「已定好交给谁」和「我还得再问」不能并排摆着', async () => {
    const p = useWorkbenchStore.getState().startDispatch('做个方案')
    await vi.waitFor(() => expect(startCalls).toHaveLength(1))
    startCalls[0].opts.onDispatchEvent(confirmRequired())
    expect(useWorkbenchStore.getState().dispatchGate).not.toBeNull()

    startCalls[0].opts.onDispatchEvent({
      type: 'clarify',
      dispatch_run_id: 'disp-2',
      question: '这份方案是对内还是对外？',
      reason: '受众不同写法完全不同',
    } as never)
    expect(useWorkbenchStore.getState().dispatchGate).toBeNull()

    finishers[0]()
    await p
  })

  it('会停门的那一路不摆换人卡，免得和确认门打架', async () => {
    const p = useWorkbenchStore.getState().startDispatch('做个方案')
    await vi.waitFor(() => expect(startCalls).toHaveLength(1))
    // 后端在 decided 里就报了 dispatch 的实际口径，前端不必等下一帧
    startCalls[0].opts.onDispatchEvent(decided({ needs_confirm: true } as never))
    expect(useWorkbenchStore.getState().dispatchAssignment).toBeNull()

    startCalls[0].opts.onDispatchEvent(confirmRequired())
    expect(useWorkbenchStore.getState().dispatchGate).not.toBeNull()

    finishers[0]()
    await p
  })

  it('换人：停掉这一轮，候选原样交给用户点选', async () => {
    const p = useWorkbenchStore.getState().startDispatch('算一下上季度毛利')
    await vi.waitFor(() => expect(startCalls).toHaveLength(1))
    startCalls[0].opts.onDispatchEvent(decided())

    await useWorkbenchStore.getState().reassignDispatch()

    const s = useWorkbenchStore.getState()
    expect(s.dispatchAssignment).toBeNull()
    expect(s.dispatchFallback?.objective).toBe('算一下上季度毛利')
    expect(s.dispatchFallback?.candidates).toHaveLength(1)

    finishers[0]()
    await p
  })

  it('done 清掉换人卡', async () => {
    const p = useWorkbenchStore.getState().startDispatch('算一下上季度毛利')
    await vi.waitFor(() => expect(startCalls).toHaveLength(1))
    startCalls[0].opts.onDispatchEvent(decided())
    startCalls[0].opts.onDispatchEvent({
      type: 'done', dispatch_run_id: 'disp-1', actions: [], budget_used: {},
    })
    expect(useWorkbenchStore.getState().dispatchAssignment).toBeNull()

    finishers[0]()
    await p
  })
})

describe('确认门的刷新恢复', () => {
  const pendingRun = {
    id: 'disp-7',
    session_id: 'sess-9',
    objective: '把上季度销售数据做成周报',
    state: 'awaiting_confirm',
    triage_decision_id: 'dec-1',
    actions: [],
    summary: '',
    error: '',
    budget_used: {},
    decision: {
      decision: 'group',
      chosen_ids: ['inst-a'],
      coordinator_id: 'inst-a',
      confidence: 0.55,
      reason: '要跨两个领域',
      llm_used: true,
      candidates: [candidate],
    },
  }

  beforeEach(() => {
    useWorkbenchStore.setState({
      sessions: [{ id: 'sess-9', kind: 'dispatch', instance_id: null } as never],
      currentSessionId: 'sess-9',
    })
  })

  it('把停在门上的那一轮连同任务原文一起找回来', async () => {
    sessionRuns = [pendingRun]
    await useWorkbenchStore.getState().restoreDispatchGate('sess-9')

    const gate = useWorkbenchStore.getState().dispatchGate
    expect(gate?.runId).toBe('disp-7')
    expect(gate?.objective).toBe('把上季度销售数据做成周报')
    expect(gate?.candidates).toHaveLength(1)
    expect(gate?.chosenIds).toEqual(['inst-a'])
  })

  it('只认最后一轮 —— 早先的门用户已经用下一轮绕过去了', async () => {
    sessionRuns = [pendingRun, { ...pendingRun, id: 'disp-8', state: 'done', decision: null }]
    await useWorkbenchStore.getState().restoreDispatchGate('sess-9')
    expect(useWorkbenchStore.getState().dispatchGate).toBeNull()
  })

  it('单聊会话不去问调度接口', async () => {
    useWorkbenchStore.setState({
      sessions: [{ id: 'sess-a', kind: 'agent', instance_id: 'inst-x' } as never],
      currentSessionId: 'sess-a',
    })
    sessionRuns = [pendingRun]
    await useWorkbenchStore.getState().restoreDispatchGate('sess-a')
    expect(useWorkbenchStore.getState().dispatchGate).toBeNull()
  })
})

describe('失败兜底', () => {
  it('failed 事件带着候选落到 fallback 上，用户还能点选', async () => {
    const p = useWorkbenchStore.getState().startDispatch('查个东西')
    await vi.waitFor(() => expect(startCalls).toHaveLength(1))
    startCalls[0].opts.onDispatchEvent({
      type: 'failed',
      dispatch_run_id: 'disp-1',
      message: '没有员工给出可用结果',
      message_key: 'errors.dispatch.no_delivery',
      retryable: true,
      candidates: [candidate],
    })

    const fb = useWorkbenchStore.getState().dispatchFallback
    expect(fb?.sessionId).toBe('sess-1')
    expect(fb?.objective).toBe('查个东西')
    expect(fb?.candidates).toHaveLength(1)
    expect(useWorkbenchStore.getState().dispatchGate).toBeNull()

    finishers[0]()
    await p
    // 后端已经给过失败原因，收尾不该再覆盖成一条泛泛的「服务不可用」
    expect(useWorkbenchStore.getState().dispatchFallback?.message).toBe('没有员工给出可用结果')
  })

  it('一个事件都没到（请求根本没落到编排上）也要给出路', async () => {
    const p = useWorkbenchStore.getState().startDispatch('查个东西')
    await vi.waitFor(() => expect(startCalls).toHaveLength(1))
    startCalls[0].opts.onError?.(new Error('HTTP 500'))
    finishers[0]()
    await p

    const fb = useWorkbenchStore.getState().dispatchFallback
    expect(fb?.objective).toBe('查个东西')
    expect(fb?.message).toContain('HTTP 500')
  })

  it('done 事件清掉确认门', async () => {
    const p = useWorkbenchStore.getState().startDispatch('做个方案')
    await vi.waitFor(() => expect(startCalls).toHaveLength(1))
    startCalls[0].opts.onDispatchEvent(confirmRequired())
    expect(useWorkbenchStore.getState().dispatchGate).not.toBeNull()

    startCalls[0].opts.onDispatchEvent({
      type: 'done', dispatch_run_id: 'disp-1', actions: [], budget_used: {},
    })
    expect(useWorkbenchStore.getState().dispatchGate).toBeNull()

    finishers[0]()
    await p
  })
})

describe('agent 事件', () => {
  it('第一条事件的 run_id 成为当前 run，供对话视图渲染', async () => {
    const p = useWorkbenchStore.getState().startDispatch('做个方案')
    await vi.waitFor(() => expect(startCalls).toHaveLength(1))

    startCalls[0].opts.onAgentEvent({
      type: 'run.started',
      event_id: 1,
      run_id: 'run-top',
      ts: new Date().toISOString(),
      goal: '做个方案',
      model: 'platform-dispatcher',
    } as never)

    expect(useWorkbenchStore.getState().currentRunId).toBe('run-top')

    finishers[0]()
    await p
  })
})
