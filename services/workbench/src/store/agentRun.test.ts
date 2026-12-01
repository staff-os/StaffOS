import { describe, it, expect, vi, beforeEach } from 'vitest'
import { createEmptyRun, applyEvent, detectResultFailure, useAgentRunStore } from './agentRun'
import { api } from '@/lib/api'
import type { AgentEvent, TaskBrief } from '@/lib/agent-events'

const ev = (e: AgentEvent) => e

describe('applyEvent reducer', () => {
  it('folds a full run lifecycle into structured state', () => {
    const run = createEmptyRun('r1')

    applyEvent(run, ev({ type: 'run.started', event_id: 1, run_id: 'r1', ts: 't1', goal: '做报告', model: 'm', agent: 'a' }))
    expect(run.goal).toBe('做报告')
    expect(run.model).toBe('m')
    expect(run.status).toBe('planning')

    applyEvent(run, ev({ type: 'plan.created', event_id: 2, run_id: 'r1', ts: 't2', steps: [
      { id: 's1', title: '读数据', status: 'pending' },
      { id: 's2', title: '生成', status: 'pending' },
    ] }))
    expect(run.plan).toHaveLength(2)
    expect(run.status).toBe('running')

    applyEvent(run, ev({ type: 'step.started', event_id: 3, run_id: 'r1', ts: 't3', step_id: 's1' }))
    expect(run.plan[0].status).toBe('running')

    applyEvent(run, ev({ type: 'step.completed', event_id: 4, run_id: 'r1', ts: 't4', step_id: 's1', status: 'done', summary: 'ok' }))
    expect(run.plan[0].status).toBe('done')
    expect(run.plan[0].summary).toBe('ok')

    applyEvent(run, ev({ type: 'thinking.delta', event_id: 5, run_id: 'r1', ts: 't5', delta: '先想' }))
    applyEvent(run, ev({ type: 'thinking.delta', event_id: 6, run_id: 'r1', ts: 't6', delta: '再做' }))
    expect(run.thinking_text).toBe('先想再做')

    applyEvent(run, ev({ type: 'tool.invoked', event_id: 7, run_id: 'r1', ts: 't7', call_id: 'c1', name: 'sql', source: 'builtin', args: {} }))
    expect(run.tool_calls.c1.status).toBe('running')

    applyEvent(run, ev({ type: 'tool.args_delta', event_id: 8, run_id: 'r1', ts: 't8', call_id: 'c1', delta: '{"q":1}' }))
    expect(run.tool_calls.c1.args).toEqual({ q: 1 })

    applyEvent(run, ev({ type: 'tool.progress', event_id: 9, run_id: 'r1', ts: 't9', call_id: 'c1', message: '查询中', percent: 50 }))
    expect(run.tool_calls.c1.progress_message).toBe('查询中')
    expect(run.tool_calls.c1.progress_percent).toBe(50)

    applyEvent(run, ev({ type: 'tool.completed', event_id: 10, run_id: 'r1', ts: 't10', call_id: 'c1', ok: true, result: { rows: 3 }, latency_ms: 42 }))
    expect(run.tool_calls.c1.status).toBe('done')
    expect(run.tool_calls.c1.latency_ms).toBe(42)
    expect(run.tool_calls.c1.result).toEqual({ rows: 3 })
    // 进度是在途状态：留着的话工具 pill 会一直显示最后一条进度文案而不是耗时。
    expect(run.tool_calls.c1.progress_message).toBeUndefined()
    expect(run.tool_calls.c1.progress_percent).toBeNull()

    applyEvent(run, ev({ type: 'message.delta', event_id: 11, run_id: 'r1', ts: 't11', delta: 'Hello ' }))
    applyEvent(run, ev({ type: 'message.delta', event_id: 12, run_id: 'r1', ts: 't12', delta: 'World' }))
    expect(run.final_answer).toBe('Hello World')

    applyEvent(run, ev({ type: 'run.completed', event_id: 13, run_id: 'r1', ts: 't13', usage: { input_tokens: 1, output_tokens: 2, cached_tokens: 0 } }))
    expect(run.status).toBe('completed')
    expect(run.usage.output_tokens).toBe(2)
  })

  // stop_reason：completed 有两种终点，UI 据此决定收起进度区还是把输入口顶到眼前。
  it('falls back to end_turn when run.completed carries no stop_reason', () => {
    const run = createEmptyRun('r-legacy')
    applyEvent(run, ev({ type: 'run.completed', event_id: 1, run_id: 'r-legacy', ts: 't', usage: { input_tokens: 0, output_tokens: 0, cached_tokens: 0 } }))
    expect(run.stop_reason).toBe('end_turn')
  })

  it('keeps requires_action until the run resumes', () => {
    const run = createEmptyRun('r-confirm')
    applyEvent(run, ev({ type: 'run.completed', event_id: 1, run_id: 'r-confirm', ts: 't1', usage: { input_tokens: 0, output_tokens: 0, cached_tokens: 0 }, stop_reason: 'requires_action' }))
    expect(run.status).toBe('completed')
    expect(run.stop_reason).toBe('requires_action')

    // 方案卡确认后在同一条 run 上接着跑：不清掉的话「运行中」和「等你操作」会同时成立
    applyEvent(run, ev({ type: 'run.resumed', event_id: 2, run_id: 'r-confirm', ts: 't2' }))
    expect(run.status).toBe('running')
    expect(run.stop_reason).toBeNull()
  })

  it('records budget_reached so the UI can say why the run stopped short', () => {
    const run = createEmptyRun('r-budget')
    applyEvent(run, ev({ type: 'run.completed', event_id: 1, run_id: 'r-budget', ts: 't1', usage: { input_tokens: 120, output_tokens: 30, cached_tokens: 0 }, stop_reason: 'budget_reached' }))
    expect(run.status).toBe('completed')
    expect(run.stop_reason).toBe('budget_reached')
  })

  it('drops out-of-order (already-seen) events but keeps last_event_id monotonic', () => {
    const run = createEmptyRun('r2')
    applyEvent(run, ev({ type: 'message.delta', event_id: 5, run_id: 'r2', ts: 't', delta: 'A' }))
    expect(run.final_answer).toBe('A')
    // event_id <= last_event_id → ignored
    applyEvent(run, ev({ type: 'message.delta', event_id: 5, run_id: 'r2', ts: 't', delta: 'B' }))
    applyEvent(run, ev({ type: 'message.delta', event_id: 3, run_id: 'r2', ts: 't', delta: 'C' }))
    expect(run.final_answer).toBe('A')
    expect(run.last_event_id).toBe(5)
  })

  it('marks failed tool calls and run errors', () => {
    const run = createEmptyRun('r3')
    applyEvent(run, ev({ type: 'tool.invoked', event_id: 1, run_id: 'r3', ts: 't', call_id: 'c', name: 'x', source: 'mcp', args: {} }))
    applyEvent(run, ev({ type: 'tool.completed', event_id: 2, run_id: 'r3', ts: 't', call_id: 'c', ok: false, error: 'boom', latency_ms: 10 }))
    expect(run.tool_calls.c.status).toBe('failed')
    expect(run.tool_calls.c.error).toBe('boom')

    applyEvent(run, ev({ type: 'run.error', event_id: 3, run_id: 'r3', ts: 't', error: 'fatal', retryable: false }))
    expect(run.status).toBe('failed')
    expect(run.error).toBe('fatal')
  })

  it('marks tool failed when ok=true but result implies failure (exec non-zero exit)', () => {
    const run = createEmptyRun('r4')
    applyEvent(run, ev({ type: 'tool.invoked', event_id: 1, run_id: 'r4', ts: 't', call_id: 'c', name: 'exec', source: 'builtin', args: {} }))
    // openclaw 把命令失败埋进 result，仍上报 ok=true
    applyEvent(run, ev({
      type: 'tool.completed', event_id: 2, run_id: 'r4', ts: 't', call_id: 'c',
      ok: true, latency_ms: 75,
      result: {
        content: [{ type: 'text', text: 'Command not found' }],
        details: { status: 'failed', exitCode: 127, aggregated: 'bash: make.sh: No such file or directory' },
      },
    }))
    expect(run.tool_calls.c.status).toBe('failed')
    expect(run.tool_calls.c.error).toBe('bash: make.sh: No such file or directory')
  })

  it('落库工具审批请求，并在结论到达时改写状态', () => {
    const run = createEmptyRun('r5')
    applyEvent(run, ev({
      type: 'approval.required', event_id: 1, run_id: 'r5', ts: 't', request_id: 'ap1',
      tool_name: 'Bash', severity: 'INFO', summary: '沙箱不可用，需人工放行',
      findings_count: 1, params_text: '{"command":"ls -la"}',
      exact_target: 'ls -la /root', similar_target: 'ls -la *',
      expires_at: '2026-07-27T10:00:00Z',
    }))
    const ap = run.approvals.ap1
    expect(ap.status).toBe('pending')
    expect(ap.tool_name).toBe('Bash')
    expect(ap.similar_target).toBe('ls -la *')

    applyEvent(run, ev({
      type: 'approval.resolved', event_id: 2, run_id: 'r5', ts: 't',
      request_id: 'ap1', status: 'approved', scope: 'similar',
    }))
    expect(run.approvals.ap1.status).toBe('approved')
    expect(run.approvals.ap1.scope).toBe('similar')
  })

  it('乱序的审批结论仍按 event_id 丢弃', () => {
    const run = createEmptyRun('r6')
    applyEvent(run, ev({
      type: 'approval.required', event_id: 4, run_id: 'r6', ts: 't', request_id: 'ap1',
      tool_name: 'Bash', severity: 'HIGH', summary: '', findings_count: 0,
    }))
    // 迟到的旧结论（event_id 已看过）不得覆盖当前状态
    applyEvent(run, ev({
      type: 'approval.resolved', event_id: 3, run_id: 'r6', ts: 't',
      request_id: 'ap1', status: 'expired',
    }))
    expect(run.approvals.ap1.status).toBe('pending')
    expect(run.last_event_id).toBe(4)
  })

  it('run 收尾时把还挂着的工具调用收敛成失败', () => {
    // 工具结果帧会丢（隧道抖动、实例重启、审批等到超时），run 都结束了还显示
    // 「正在调用 X…」并一直计时，用户只能理解为界面卡死。
    const run = createEmptyRun('r7')
    applyEvent(run, ev({ type: 'tool.invoked', event_id: 1, run_id: 'r7', ts: 't1', call_id: 'c1', name: 'exec', source: 'builtin', args: {} }))
    applyEvent(run, ev({ type: 'tool.invoked', event_id: 2, run_id: 'r7', ts: 't2', call_id: 'c2', name: 'read', source: 'builtin', args: {} }))
    applyEvent(run, ev({ type: 'tool.completed', event_id: 3, run_id: 'r7', ts: 't3', call_id: 'c2', ok: true, result: {}, latency_ms: 5 }))

    applyEvent(run, ev({ type: 'run.completed', event_id: 4, run_id: 'r7', ts: 't4', usage: { input_tokens: 1, output_tokens: 1, cached_tokens: 0 } }))

    expect(run.tool_calls.c1.status).toBe('failed')
    expect(run.tool_calls.c1.error).toBe('运行结束前未返回结果')
    expect(run.tool_calls.c1.finished_at).toBe('t4')
    // 已经有结论的调用不能被改写
    expect(run.tool_calls.c2.status).toBe('done')
  })

  it('run 出错/中断同样收敛悬挂的工具调用', () => {
    const failed = createEmptyRun('r8')
    applyEvent(failed, ev({ type: 'tool.invoked', event_id: 1, run_id: 'r8', ts: 't', call_id: 'c', name: 'x', source: 'builtin', args: {} }))
    applyEvent(failed, ev({ type: 'run.error', event_id: 2, run_id: 'r8', ts: 't', error: 'boom', retryable: false }))
    expect(failed.tool_calls.c.status).toBe('failed')

    const aborted = createEmptyRun('r9')
    applyEvent(aborted, ev({ type: 'tool.invoked', event_id: 1, run_id: 'r9', ts: 't', call_id: 'c', name: 'x', source: 'builtin', args: {} }))
    applyEvent(aborted, ev({ type: 'run.aborted', event_id: 2, run_id: 'r9', ts: 't' }))
    expect(aborted.tool_calls.c.status).toBe('failed')
  })

  it('detectResultFailure 识别多种失败信号、放行成功结果', () => {
    // 非零退出码
    expect(detectResultFailure({ details: { exitCode: 1 } })).toMatch(/exitCode 1/)
    // status=failed，优先用 aggregated 文本
    expect(detectResultFailure({ details: { status: 'failed', aggregated: 'boom' } })).toBe('boom')
    // MCP 风格 isError
    expect(detectResultFailure({ isError: true, error: '工具异常' })).toBe('工具异常')
    // 成功结果不报错
    expect(detectResultFailure({ details: { status: 'ok', exitCode: 0 } })).toBeNull()
    expect(detectResultFailure({ rows: 3 })).toBeNull()
    expect(detectResultFailure('plain string')).toBeNull()
    expect(detectResultFailure(null)).toBeNull()
  })
})

describe('task 事件归集', () => {
  const brief = (over: Partial<TaskBrief> = {}): TaskBrief => ({
    id: 't1', seq: 1, title: '创建架构图绘制技能',
    status: 'pending', priority: 'medium', ...over,
  })

  it('created 建卡，updated 推进同一张卡而不是新增', () => {
    const run = createEmptyRun('rt1')
    applyEvent(run, ev({ type: 'task.created', event_id: 1, run_id: 'rt1', ts: 't1', task: brief() }))
    applyEvent(run, ev({
      type: 'task.updated', event_id: 2, run_id: 'rt1', ts: 't2',
      task: brief({ status: 'in_progress' }), changed: ['status'],
    }))

    const list = Object.values(run.tasks)
    expect(list).toHaveLength(1)
    expect(list[0].status).toBe('in_progress')
    expect(list[0].changed).toEqual(['status'])
    expect(list[0].updated_ts).toBe('t2')
  })

  it('迟到的 created 不新增第二张卡', () => {
    // run 末尾的兜底补发一律按 created 发，重放时可能落在 updated 之后。
    const run = createEmptyRun('rt2')
    applyEvent(run, ev({
      type: 'task.updated', event_id: 1, run_id: 'rt2', ts: 't1',
      task: brief({ status: 'done' }), changed: ['status'],
    }))
    applyEvent(run, ev({ type: 'task.created', event_id: 2, run_id: 'rt2', ts: 't2', task: brief() }))

    expect(Object.keys(run.tasks)).toEqual(['t1'])
    // updated 留下的痕迹不该被 created 抹掉
    expect(run.tasks.t1.updated_ts).toBe('t1')
  })

  it('多个任务各自成卡', () => {
    const run = createEmptyRun('rt3')
    applyEvent(run, ev({ type: 'task.created', event_id: 1, run_id: 'rt3', ts: 't', task: brief() }))
    applyEvent(run, ev({
      type: 'task.created', event_id: 2, run_id: 'rt3', ts: 't',
      task: brief({ id: 't2', seq: 2, title: '编写示例' }),
    }))

    expect(Object.keys(run.tasks)).toEqual(['t1', 't2'])
  })
})

// ── 轮次级进度行（P1-A-2） ────────────────────────────────
//
// tool.progress 必须挂在某张工具卡片上，而上下文压缩恰恰常发生在两次工具调用
// 之间——那时候没有卡片可挂，此前整条信息就丢了。

describe('run.progress', () => {
  it('把轮次级状态记在 run 上', () => {
    const run = createEmptyRun('r-prog')
    applyEvent(run, ev({ type: 'run.progress', event_id: 1, run_id: 'r-prog', ts: 't1', message: '正在压缩上下文…', phase: 'compacting' }))
    expect(run.progress).toBe('正在压缩上下文…')
  })

  it('空串是显式的清掉', () => {
    const run = createEmptyRun('r-prog')
    applyEvent(run, ev({ type: 'run.progress', event_id: 1, run_id: 'r-prog', ts: 't1', message: '正在压缩上下文…', phase: 'compacting' }))
    applyEvent(run, ev({ type: 'run.progress', event_id: 2, run_id: 'r-prog', ts: 't2', message: '', phase: null }))
    expect(run.progress).toBe('')
  })

  it('run 异常结束时也要清掉', () => {
    // 引擎只在状态变化时报，run 断在半路那一帧不会来，留着就永远挂在那儿。
    const run = createEmptyRun('r-prog')
    applyEvent(run, ev({ type: 'run.progress', event_id: 1, run_id: 'r-prog', ts: 't1', message: '正在压缩上下文…', phase: 'compacting' }))
    applyEvent(run, ev({ type: 'run.error', event_id: 2, run_id: 'r-prog', ts: 't2', error: '隧道断连', retryable: true }))
    expect(run.progress).toBe('')
  })

  it('正常收尾时也要清掉', () => {
    const run = createEmptyRun('r-prog')
    applyEvent(run, ev({ type: 'run.progress', event_id: 1, run_id: 'r-prog', ts: 't1', message: '正在压缩上下文…', phase: 'compacting' }))
    applyEvent(run, ev({ type: 'run.completed', event_id: 2, run_id: 'r-prog', ts: 't2', usage: { input_tokens: 1, output_tokens: 1, cached_tokens: 0 }, stop_reason: 'end_turn' }))
    expect(run.progress).toBe('')
  })
})

// ── 子 run 下钻（P1-A-3） ─────────────────────────────────
//
// 编排每次委派另建一条子 run，事件只落库不进 SSE（两条 run 的事件编号各自从 1
// 开始，混进同一条流会让断线重连的锚点不再单调）。要看它的执行过程就得单独拉。

describe('loadRun', () => {
  const listRun = () => useAgentRunStore.getState()

  beforeEach(() => {
    useAgentRunStore.setState({ runs: {}, loadedRuns: {} })
  })

  it('把拉回来的事件折进 run', async () => {
    const spy = vi.spyOn(api, 'get').mockResolvedValue({
      data: {
        events: [
          { type: 'run.started', event_id: 1, run_id: 'child-1', ts: 't1', goal: '查数据', model: 'm', agent: 'a' },
          { type: 'message.delta', event_id: 2, run_id: 'child-1', ts: 't2', delta: '查完了' },
        ],
      },
    } as never)

    await listRun().loadRun('child-1')

    expect(spy).toHaveBeenCalledWith('/workbench/runs/child-1/events')
    expect(listRun().runs['child-1'].goal).toBe('查数据')
    expect(listRun().loadedRuns['child-1']).toBe('done')
    spy.mockRestore()
  })

  it('同一条 run 只拉一次', async () => {
    const spy = vi.spyOn(api, 'get').mockResolvedValue({ data: { events: [] } } as never)

    await listRun().loadRun('child-1')
    await listRun().loadRun('child-1')

    expect(spy).toHaveBeenCalledTimes(1)
    spy.mockRestore()
  })

  it('拉失败留下 failed 状态，UI 才能说「拉不到」而不是一直转圈', async () => {
    const spy = vi.spyOn(api, 'get').mockRejectedValue(new Error('boom'))
    const quiet = vi.spyOn(console, 'error').mockImplementation(() => {})

    await listRun().loadRun('child-1')

    expect(listRun().loadedRuns['child-1']).toBe('failed')
    spy.mockRestore()
    quiet.mockRestore()
  })
})
