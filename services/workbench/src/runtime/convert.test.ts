import { describe, it, expect } from 'vitest'
import { composeItems, convertItem, runToThreadMessage } from './convert'
import { createEmptyRun, applyEvent, type AgentRun } from '@/store/agentRun'
import type { WorkbenchMessage } from '@/store/workbench'

function buildRun(id: string): AgentRun {
  const run = createEmptyRun(id)
  applyEvent(run, { type: 'run.started', event_id: 1, run_id: id, ts: 't', goal: 'G', model: 'm', agent: 'a' })
  applyEvent(run, { type: 'thinking.delta', event_id: 2, run_id: id, ts: 't', delta: 'thinking' })
  applyEvent(run, { type: 'tool.invoked', event_id: 3, run_id: id, ts: 't', call_id: 'c1', name: 'sql', source: 'builtin', args: { q: 1 } })
  applyEvent(run, { type: 'tool.completed', event_id: 4, run_id: id, ts: 't', call_id: 'c1', ok: true, result: 'r', latency_ms: 5 })
  applyEvent(run, { type: 'message.delta', event_id: 5, run_id: id, ts: 't', delta: '答案' })
  applyEvent(run, { type: 'run.completed', event_id: 6, run_id: id, ts: 't', usage: { input_tokens: 0, output_tokens: 0, cached_tokens: 0 } })
  return run
}

describe('runToThreadMessage', () => {
  it('maps thinking/tools/answer to reasoning/tool-call/text parts in order', () => {
    const msg = runToThreadMessage(buildRun('r1'))
    expect(msg.role).toBe('assistant')
    expect(msg.id).toBe('r1')
    const parts = msg.content as unknown as Array<{ type: string; [k: string]: unknown }>
    expect(parts.map((p) => p.type)).toEqual(['reasoning', 'tool-call', 'text'])
    expect(parts[1].toolName).toBe('sql')
    // source is carried through for the tool/skill distinction badge
    expect(parts[1].source).toBe('builtin')
    expect(parts[1].result).toBe('r')
    expect(parts[2].text).toBe('答案')
    expect(msg.status).toEqual({ type: 'complete', reason: 'stop' })
  })

  it('carries skill source and omits result while a tool is still running', () => {
    const run = createEmptyRun('r3')
    applyEvent(run, { type: 'run.started', event_id: 1, run_id: 'r3', ts: 't', goal: 'G', model: 'm', agent: 'a' })
    applyEvent(run, { type: 'tool.invoked', event_id: 2, run_id: 'r3', ts: 't', call_id: 'c1', name: 'pptx', source: 'skill', args: {} })
    const parts = runToThreadMessage(run).content as unknown as Array<Record<string, unknown>>
    const toolPart = parts.find((p) => p.type === 'tool-call')!
    expect(toolPart.source).toBe('skill')
    // running tool: no result → assistant-ui derives "running" from message status
    expect('result' in toolPart).toBe(false)
  })

  it('surfaces the run error in the message status when a run fails', () => {
    const run = createEmptyRun('r4')
    applyEvent(run, { type: 'run.started', event_id: 1, run_id: 'r4', ts: 't', goal: 'G', model: 'm', agent: 'a' })
    applyEvent(run, { type: 'tool.invoked', event_id: 2, run_id: 'r4', ts: 't', call_id: 'c1', name: 'exec', source: 'builtin', args: {} })
    applyEvent(run, { type: 'tool.completed', event_id: 3, run_id: 'r4', ts: 't', call_id: 'c1', ok: false, error: 'FileNotFoundError', latency_ms: 5 })
    applyEvent(run, { type: 'run.error', event_id: 4, run_id: 'r4', ts: 't', error: '工具执行失败，运行已终止', retryable: false })
    const msg = runToThreadMessage(run)
    expect(msg.status).toEqual({ type: 'incomplete', reason: 'error', error: '工具执行失败，运行已终止' })
    // The failed tool falls back to its error text so the block isn't empty.
    const parts = msg.content as unknown as Array<Record<string, unknown>>
    const toolPart = parts.find((p) => p.type === 'tool-call')!
    expect(toolPart.isError).toBe(true)
    expect(toolPart.result).toBe('FileNotFoundError')
  })

  it('falls back to a generic message when a failed run carries no error text', () => {
    const run = createEmptyRun('r5')
    applyEvent(run, { type: 'run.started', event_id: 1, run_id: 'r5', ts: 't', goal: 'G', model: 'm', agent: 'a' })
    // Status forced to failed without a run.error payload.
    run.status = 'failed'
    const status = runToThreadMessage(run).status as { type: string; reason: string; error: unknown }
    expect(status.reason).toBe('error')
    expect(status.error).toBe('执行过程中出现错误，运行已终止。')
  })

  it('keeps a running run non-empty so the indicator shows', () => {
    const run = createEmptyRun('r2')
    applyEvent(run, { type: 'run.started', event_id: 1, run_id: 'r2', ts: 't', goal: 'G', model: 'm', agent: 'a' })
    const msg = runToThreadMessage(run)
    expect((msg.content as unknown[]).length).toBeGreaterThan(0)
    expect(msg.status).toEqual({ type: 'running' })
  })
})

describe('composeItems', () => {
  it('emits one user turn (from the run goal) then the matching run turn', () => {
    const run = buildRun('run-1') // goal === 'G'
    const messages: WorkbenchMessage[] = [
      { id: 'temp-1', sender_type: 'user', sender_name: '我', content: 'G', created_at: 't' },
    ]
    const items = composeItems({
      messages,
      runs: { 'run-1': run },
      sessionRunIds: [],
      currentRunId: 'run-1',
    })
    // The optimistic temp bubble is suppressed; the run carries the prompt via
    // its goal, so a single user bubble (goal-run-1) precedes the run.
    expect(items.map((i) => i.kind)).toEqual(['user', 'run'])
    expect(items.map((i) => i.id)).toEqual(['goal-run-1', 'run-1'])
    expect(convertItem(items[0]).role).toBe('user')
    expect(convertItem(items[1]).role).toBe('assistant')
  })

  it('inlines a persisted agent message with its run and skips optimistic dups', () => {
    const run = buildRun('run-2')
    const messages: WorkbenchMessage[] = [
      { id: 'm1', sender_type: 'user', sender_name: '我', content: 'hi', created_at: 't' },
      { id: 'm2', sender_type: 'agent', sender_name: 'AI', content: '答案', created_at: 't', run_id: 'run-2' },
      { id: 'agent-123', sender_type: 'agent', sender_name: 'AI', content: 'dup', created_at: 't' },
    ]
    // run-2 is in sessionRunIds too (replayed on reload) — must not double-render.
    const items = composeItems({ messages, runs: { 'run-2': run }, sessionRunIds: ['run-2'], currentRunId: null })
    expect(items.map((i) => i.kind)).toEqual(['user', 'run'])
    expect(items.map((i) => i.id)).toEqual(['m1', 'run-2'])
  })

  it('空正文的 agent 消息仍能挂出它的 run（纯工具执行 / 审批超时）', () => {
    // 后端在 run 收尾时会落一条空正文消息，只为把 run_id 带进历史，
    // 否则刷新后这段执行过程整段消失。
    const run = createEmptyRun('run-tools')
    applyEvent(run, { type: 'run.started', event_id: 1, run_id: 'run-tools', ts: 't', goal: '跑个脚本', model: 'm', agent: 'a' })
    applyEvent(run, { type: 'tool.invoked', event_id: 2, run_id: 'run-tools', ts: 't', call_id: 'c1', name: 'exec', source: 'builtin', args: {} })
    applyEvent(run, { type: 'run.completed', event_id: 3, run_id: 'run-tools', ts: 't', usage: { input_tokens: 0, output_tokens: 0, cached_tokens: 0 } })
    const messages: WorkbenchMessage[] = [
      { id: 'm1', sender_type: 'user', sender_name: '我', content: '跑个脚本', created_at: 't' },
      { id: 'm2', sender_type: 'agent', sender_name: 'AI', content: '', created_at: 't', run_id: 'run-tools' },
    ]
    const items = composeItems({ messages, runs: { 'run-tools': run }, sessionRunIds: [], currentRunId: null })
    expect(items.map((i) => i.id)).toEqual(['m1', 'run-tools'])
  })

  it('run 缺失时空正文的 agent 消息整条跳过，不留空气泡', () => {
    const messages: WorkbenchMessage[] = [
      { id: 'm1', sender_type: 'user', sender_name: '我', content: 'hi', created_at: 't' },
      { id: 'm2', sender_type: 'agent', sender_name: 'AI', content: '', created_at: 't', run_id: 'gone' },
    ]
    const items = composeItems({ messages, runs: {}, sessionRunIds: [], currentRunId: null })
    expect(items.map((i) => i.id)).toEqual(['m1'])
  })

  it('renders multiple live turns atomically in run order (no positional pairing)', () => {
    // The recurring scramble came from correlating two arrays by position.
    // Now each run carries its own goal, so order follows [...sessionRunIds,
    // currentRunId] deterministically regardless of how temp messages line up.
    const r1 = buildRun('r1')
    const r2 = buildRun('r2')
    const messages: WorkbenchMessage[] = [
      { id: 'temp-1', sender_type: 'user', sender_name: '我', content: '第一问', created_at: 't' },
      { id: 'temp-2', sender_type: 'user', sender_name: '我', content: '第二问', created_at: 't' },
    ]
    const items = composeItems({
      messages,
      runs: { r1, r2 },
      sessionRunIds: ['r1'],
      currentRunId: 'r2',
    })
    expect(items.map((i) => i.kind)).toEqual(['user', 'run', 'user', 'run'])
    expect(items.map((i) => i.id)).toEqual(['goal-r1', 'r1', 'goal-r2', 'r2'])
  })

  it('keeps correct order after reload then a new send (mixed persisted + live)', () => {
    // Reproduces the screenshot bug: persisted history reloaded, then a fresh
    // message sent. The new reply must come LAST, never jump ahead of history.
    const rA = buildRun('rA')
    const rB = buildRun('rB')
    const rC = buildRun('rC')
    const messages: WorkbenchMessage[] = [
      { id: 'u1', sender_type: 'user', sender_name: '我', content: 'hi', created_at: 't1' },
      { id: 'a1', sender_type: 'agent', sender_name: 'AI', content: '答案A', created_at: 't2', run_id: 'rA' },
      { id: 'u2', sender_type: 'user', sender_name: '我', content: '你好', created_at: 't3' },
      { id: 'a2', sender_type: 'agent', sender_name: 'AI', content: '答案B', created_at: 't4', run_id: 'rB' },
      { id: 'temp-99', sender_type: 'user', sender_name: '我', content: 'G', created_at: 't5' },
    ]
    const items = composeItems({
      messages,
      runs: { rA, rB, rC },
      sessionRunIds: ['rA', 'rB'],
      currentRunId: 'rC',
    })
    expect(items.map((i) => i.id)).toEqual([
      'u1', 'rA', 'u2', 'rB', 'goal-rC', 'rC',
    ])
  })

  it('renders an agent-initiated greeting (run with empty goal) as a standalone reply', () => {
    // A greeting run has no triggering user message (empty goal). The old
    // positional logic mis-attached it after the first user bubble.
    const greeting = createEmptyRun('g0')
    applyEvent(greeting, { type: 'run.started', event_id: 1, run_id: 'g0', ts: 't', goal: '', model: 'm', agent: 'a' })
    applyEvent(greeting, { type: 'message.delta', event_id: 2, run_id: 'g0', ts: 't', delta: '你好，我是助手' })
    const items = composeItems({
      messages: [],
      runs: { g0: greeting },
      sessionRunIds: [],
      currentRunId: 'g0',
    })
    // No synthetic user bubble (empty goal), just the run.
    expect(items.map((i) => i.kind)).toEqual(['run'])
    expect(items[0].id).toBe('g0')
  })

  it('greeting stays first when followed by a real user turn', () => {
    const greeting = createEmptyRun('g0')
    applyEvent(greeting, { type: 'run.started', event_id: 1, run_id: 'g0', ts: 't', goal: '', model: 'm', agent: 'a' })
    applyEvent(greeting, { type: 'message.delta', event_id: 2, run_id: 'g0', ts: 't', delta: '欢迎' })
    const r1 = buildRun('r1') // goal 'G'
    const messages: WorkbenchMessage[] = [
      { id: 'temp-1', sender_type: 'user', sender_name: '我', content: 'G', created_at: 't' },
    ]
    const items = composeItems({
      messages,
      runs: { g0: greeting, r1 },
      sessionRunIds: ['g0'],
      currentRunId: 'r1',
    })
    // greeting (no user bubble) → then the user turn (goal) → its run.
    expect(items.map((i) => i.id)).toEqual(['g0', 'goal-r1', 'r1'])
  })

  it('shows a loading bubble while streaming before the run produces a goal', () => {
    const messages: WorkbenchMessage[] = [
      { id: 'temp-1', sender_type: 'user', sender_name: '我', content: '在吗', created_at: 't' },
    ]
    const items = composeItems({
      messages,
      runs: {},
      sessionRunIds: [],
      currentRunId: null,
      isStreaming: true,
    })
    // No run yet → optimistic user text shows + a thinking bubble.
    expect(items.map((i) => i.kind)).toEqual(['user', 'loading'])
    expect(items[0].id).toBe('temp-1')
    const loading = convertItem(items[1])
    expect(loading.role).toBe('assistant')
    expect(loading.status).toEqual({ type: 'running' })
  })

  it('keeps the optimistic user turn and renders the failure notice when no run is created', () => {
    // Repro of the workbench revert bug: a run-less send (agent never responds)
    // must not wipe the user's input. sendMessage now keeps the temp bubble and
    // appends a system notice; both must compose (bubble + assistant-text), so
    // the thread never reverts to the empty init state.
    const messages: WorkbenchMessage[] = [
      { id: 'temp-1', sender_type: 'user', sender_name: '我', content: 'hi', created_at: 't' },
      { id: 'notice-1', sender_type: 'system', sender_name: '系统', content: '消息未送达：AI 员工实例未连接。', created_at: 't' },
    ]
    const items = composeItems({
      messages,
      runs: {},
      sessionRunIds: [],
      currentRunId: null,
      isStreaming: false,
    })
    expect(items.map((i) => i.kind)).toEqual(['user', 'assistant-text'])
    expect(items.map((i) => i.id)).toEqual(['temp-1', 'notice-1'])
    expect(convertItem(items[0]).role).toBe('user')
    expect(convertItem(items[1]).role).toBe('assistant')
  })

  it('drops the loading bubble once the current run is emitting', () => {
    const run = buildRun('run-1')
    const messages: WorkbenchMessage[] = [
      { id: 'temp-1', sender_type: 'user', sender_name: '我', content: 'G', created_at: 't' },
    ]
    const items = composeItems({
      messages,
      runs: { 'run-1': run },
      sessionRunIds: [],
      currentRunId: 'run-1',
      isStreaming: true,
    })
    expect(items.map((i) => i.kind)).toEqual(['user', 'run'])
  })

  it('后台任务的自动汇报没有用户提问，渲染成一条独立回复', () => {
    // 引擎在后台任务跑完后自己开的那一轮 goal 是空的。多造一个用户气泡出来会
    // 让用户以为是自己问的——「后台任务完成 · 自动汇报」这个标识才是真相。
    const run = createEmptyRun('run-push')
    applyEvent(run, {
      type: 'run.started', event_id: 1, run_id: 'run-push', ts: 't',
      goal: '', model: 'm', agent: 'a', trigger: 'background_report',
    })
    applyEvent(run, {
      type: 'message.delta', event_id: 2, run_id: 'run-push', ts: 't', delta: '评测已完成',
    })
    applyEvent(run, {
      type: 'run.completed', event_id: 3, run_id: 'run-push', ts: 't',
      usage: { input_tokens: 0, output_tokens: 0, cached_tokens: 0 },
      background_tasks: [],
    })

    const items = composeItems({
      messages: [],
      runs: { 'run-push': run },
      sessionRunIds: ['run-push'],
      currentRunId: null,
      isStreaming: false,
    })
    expect(items.map((i) => i.kind)).toEqual(['run'])
    expect(run.trigger).toBe('background_report')
  })
})
