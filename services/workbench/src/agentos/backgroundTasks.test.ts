// 后台任务的会话级状态：横幅取哪一条 run 的快照、时长怎么显示。
//
// 智能体把长任务丢进后台后就收尾本轮，界面上只剩一句「已完成」。这批用例锁住
// 「运行中」这个状态是怎么从 run 的收尾快照推出来的。

import { describe, it, expect } from 'vitest'
import { applyEvent, createEmptyRun } from '@/store/agentRun'
import { formatRunningFor } from './useBackgroundTasks'
import type { AgentEvent, BackgroundTaskInfo } from '@/lib/agent-events'

const ev = (e: AgentEvent) => e

/** 复刻 useSessionBackgroundTasks 的取值规则，脱开 React 单测。 */
function pickTasks(
  runs: Record<string, { background_tasks: BackgroundTaskInfo[] | null }>,
  order: string[],
): BackgroundTaskInfo[] {
  for (let i = order.length - 1; i >= 0; i -= 1) {
    const run = runs[order[i]!]
    if (!run || run.background_tasks == null) continue
    return run.background_tasks
  }
  return []
}

describe('run 收尾事件里的后台任务快照', () => {
  it('run.completed 带回来的快照落到 run 上', () => {
    const run = createEmptyRun('r1')
    applyEvent(run, ev({
      type: 'run.completed', event_id: 1, run_id: 'r1', ts: 't1',
      usage: { input_tokens: 1, output_tokens: 2, cached_tokens: 0 },
      background_tasks: [{ task_id: 'b1', description: '运行安全评测', started_at: 1000 }],
    }))
    expect(run.background_tasks).toEqual([
      { task_id: 'b1', description: '运行安全评测', started_at: 1000 },
    ])
  })

  it('run.error 也要带 —— 失败的轮次一样可能留着后台任务在跑', () => {
    const run = createEmptyRun('r1')
    applyEvent(run, ev({
      type: 'run.error', event_id: 1, run_id: 'r1', ts: 't1',
      error: 'boom', retryable: false,
      background_tasks: [{ task_id: 'b1', description: '评测' }],
    }))
    expect(run.background_tasks).toHaveLength(1)
  })

  it('引擎没上报时是 null，不是空数组', () => {
    // 这两者对 UI 不是一回事：null = 不知道，空数组 = 都跑完了、撤掉横幅。
    const run = createEmptyRun('r1')
    applyEvent(run, ev({
      type: 'run.completed', event_id: 1, run_id: 'r1', ts: 't1',
      usage: { input_tokens: 0, output_tokens: 0, cached_tokens: 0 },
    }))
    expect(run.background_tasks).toBeNull()
  })
})

describe('会话级的「还有几个在跑」', () => {
  const withTasks = (tasks: BackgroundTaskInfo[] | null) => ({ background_tasks: tasks })

  it('取最后一条有快照的 run', () => {
    const runs = {
      r1: withTasks([{ task_id: 'b1', description: '旧的' }]),
      r2: withTasks([{ task_id: 'b2', description: '新的' }]),
    }
    expect(pickTasks(runs, ['r1', 'r2'])[0]!.task_id).toBe('b2')
  })

  it('最新一轮报了空数组就当都跑完了', () => {
    const runs = {
      r1: withTasks([{ task_id: 'b1', description: '评测' }]),
      r2: withTasks([]),
    }
    expect(pickTasks(runs, ['r1', 'r2'])).toEqual([])
  })

  it('还在跑的 run 没有快照，要往前找上一条', () => {
    // 在跑的那一轮收尾帧还没来，background_tasks 是 null，不能拿它当「没有任务」。
    const runs = {
      r1: withTasks([{ task_id: 'b1', description: '评测' }]),
      r2: withTasks(null),
    }
    expect(pickTasks(runs, ['r1', 'r2'])[0]!.task_id).toBe('b1')
  })

  it('一条快照都没有时为空', () => {
    expect(pickTasks({ r1: withTasks(null) }, ['r1'])).toEqual([])
  })
})

describe('formatRunningFor', () => {
  const base = 1_000_000_000_000

  it('不到一分钟按秒', () => {
    expect(formatRunningFor(base, base + 45_000)).toBe('45 秒')
  })

  it('不到一小时按分钟', () => {
    expect(formatRunningFor(base, base + 52 * 60_000)).toBe('52 分钟')
  })

  it('超过一小时带上小时', () => {
    expect(formatRunningFor(base, base + 90 * 60_000)).toBe('1 小时 30 分钟')
  })

  it('没有起始时间就不显示', () => {
    expect(formatRunningFor(undefined, base)).toBe('')
  })

  it('时钟回拨不出负数', () => {
    expect(formatRunningFor(base, base - 5_000)).toBe('0 秒')
  })
})
