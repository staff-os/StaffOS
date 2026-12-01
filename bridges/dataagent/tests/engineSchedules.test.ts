/**
 * 引擎自带定时任务巡检的判定规则测试。
 *
 * 这些任务不经过 tunnel，平台既不落 run 也不过预算门禁，所以「哪些算数」
 * 与「什么时候该报」两条规则必须锁住，别把告警刷成噪音、也别把真任务漏掉。
 */

import { describe, expect, test } from 'bun:test'
import {
  sameSchedules,
  scanScheduledTasks,
  startScheduleWatch,
} from '../src/engineSchedules.js'

describe('scanScheduledTasks', () => {
  test('从 {tasks:[...]} 里取出启用中的任务', () => {
    const scan = scanScheduledTasks({
      tasks: [
        { id: 'b', name: '日报', cron: '0 9 * * *', enabled: true },
        { id: 'a', name: '巡检', cron: '*/5 * * * *' },
      ],
    })
    // 按 id 排序，两次巡检才好比较
    expect(scan.activeIds).toEqual(['a', 'b'])
    expect(scan.descriptions).toEqual(['巡检 [*/5 * * * *]', '日报 [0 9 * * *]'])
  })

  // 引擎的 CronTask.enabled 语义是「允许停用而不删除」，缺省即启用。
  test('enabled 缺省算启用，只有显式 false 才算停用', () => {
    const scan = scanScheduledTasks({
      tasks: [
        { id: 'on', name: 'A', cron: '* * * * *' },
        { id: 'off', name: 'B', cron: '* * * * *', enabled: false },
      ],
    })
    expect(scan.activeIds).toEqual(['on'])
  })

  test('顶层就是数组时也认', () => {
    const scan = scanScheduledTasks([{ id: 'x', name: 'A', cron: '* * * * *' }])
    expect(scan.activeIds).toEqual(['x'])
  })

  test('缺 id 的条目跳过，没法用来比较两次巡检', () => {
    expect(scanScheduledTasks({ tasks: [{ name: 'A', cron: '* * * * *' }] }).activeIds).toEqual([])
  })

  test('缺名字或表达式时给出可读占位，不影响计数', () => {
    const scan = scanScheduledTasks({ tasks: [{ id: 'x' }] })
    expect(scan.activeIds).toEqual(['x'])
    expect(scan.descriptions).toEqual(['(未命名) [(无表达式)]'])
  })

  test('形状不对时给空结果而不是抛异常', () => {
    for (const body of [null, undefined, 42, 'nope', {}, { tasks: 'nope' }]) {
      expect(scanScheduledTasks(body).activeIds).toEqual([])
    }
  })
})

describe('sameSchedules', () => {
  test('同一组 id 视为没变', () => {
    expect(sameSchedules(['a', 'b'], ['a', 'b'])).toBe(true)
  })

  test('增删或替换都视为变了', () => {
    expect(sameSchedules(['a'], ['a', 'b'])).toBe(false)
    expect(sameSchedules(['a', 'b'], ['a'])).toBe(false)
    expect(sameSchedules(['a'], ['b'])).toBe(false)
  })
})

describe('startScheduleWatch', () => {
  /** 收集日志的假 logger。 */
  function collector() {
    const lines: string[] = []
    return {
      lines,
      log: (message: string, ...args: unknown[]) => lines.push(`${message} ${JSON.stringify(args)}`),
    }
  }

  test('发现启用中的任务时报出数量与清单', async () => {
    const { lines, log } = collector()
    const stop = startScheduleWatch('http://engine:3456', {
      intervalMs: 60_000,
      fetchTasks: async () => ({ tasks: [{ id: 'a', name: '日报', cron: '0 9 * * *' }] }),
      log,
    })
    await Promise.resolve()
    await Promise.resolve()
    stop()
    expect(lines.length).toBe(1)
    expect(lines[0]).toContain('1')
    expect(lines[0]).toContain('日报')
  })

  test('没有任务时也报一次，让日志里有明确的「干净」结论', async () => {
    const { lines, log } = collector()
    const stop = startScheduleWatch('http://engine:3456', {
      intervalMs: 60_000,
      fetchTasks: async () => ({ tasks: [] }),
      log,
    })
    await Promise.resolve()
    await Promise.resolve()
    stop()
    expect(lines.length).toBe(1)
    expect(lines[0]).toContain('没有启用中的定时任务')
  })

  // 读不到就当本轮没发生：引擎重启、鉴权变了都可能读不到，
  // 记进集合会刷出一对「消失了 / 又出现了」。
  test('读不到时不打日志也不改记忆', async () => {
    const { lines, log } = collector()
    const stop = startScheduleWatch('http://engine:3456', {
      intervalMs: 60_000,
      fetchTasks: async () => {
        throw new Error('boom')
      },
      log,
    })
    await Promise.resolve()
    await Promise.resolve()
    stop()
    expect(lines).toEqual([])
  })
})
