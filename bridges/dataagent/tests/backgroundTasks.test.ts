import { describe, expect, test } from 'bun:test'
import {
  BackgroundTaskTracker,
  PUSH_ARM_TTL_MS,
  readTaskLifecycle,
} from '../src/backgroundTasks.js'

/** 引擎 `server/ws/handler.ts` 映射出来的三种任务通知，字段与实机一致。 */
function started(taskId: string, description = '运行安全评测', taskType = 'local_bash') {
  return {
    type: 'system_notification',
    subtype: 'task_started',
    message: description,
    data: { task_id: taskId, description, task_type: taskType },
  }
}

function terminal(taskId: string, status = 'completed') {
  return {
    type: 'system_notification',
    subtype: 'task_notification',
    message: `后台命令"${taskId}"已完成`,
    data: { task_id: taskId, status, output_file: `/tmp/${taskId}` },
  }
}

/** 无 status 的通知：引擎用它做进度 ping，不代表任务结束。 */
function progressPing(taskId: string) {
  return {
    type: 'system_notification',
    subtype: 'task_notification',
    message: 'still running',
    data: { task_id: taskId },
  }
}

describe('readTaskLifecycle', () => {
  test('task_started 读出描述与类型', () => {
    const event = readTaskLifecycle(started('t1'), () => 1000)
    expect(event).toEqual({
      kind: 'started',
      task: {
        task_id: 't1',
        description: '运行安全评测',
        task_type: 'local_bash',
        started_at: 1000,
      },
    })
  })

  test('终态通知读出 status', () => {
    expect(readTaskLifecycle(terminal('t1', 'failed'))).toEqual({
      kind: 'terminal',
      taskId: 't1',
      status: 'failed',
    })
  })

  test('无 status 的进度 ping 不算终态', () => {
    expect(readTaskLifecycle(progressPing('t1'))).toEqual({ kind: 'none' })
  })

  test('非 system_notification 一律不认', () => {
    expect(readTaskLifecycle({ type: 'content_delta', text: 'hi' })).toEqual({ kind: 'none' })
  })

  test('缺 task_id 不认', () => {
    expect(
      readTaskLifecycle({ type: 'system_notification', subtype: 'task_started', data: {} }),
    ).toEqual({ kind: 'none' })
  })
})

describe('BackgroundTaskTracker 任务集合', () => {
  test('启动进集合，终态出集合', () => {
    const t = new BackgroundTaskTracker(() => 1000)
    t.ingest('c1', started('t1'))
    expect(t.snapshot('c1')).toHaveLength(1)
    t.ingest('c1', terminal('t1'))
    expect(t.snapshot('c1')).toEqual([])
  })

  test('快照按启动时间排序', () => {
    let now = 1000
    const t = new BackgroundTaskTracker(() => now)
    t.ingest('c1', started('slow', '慢任务'))
    now = 2000
    t.ingest('c1', started('fast', '快任务'))
    expect(t.snapshot('c1').map((task) => task.task_id)).toEqual(['slow', 'fast'])
  })

  test('重复的 task_started 不叠加', () => {
    const t = new BackgroundTaskTracker(() => 1000)
    expect(t.ingest('c1', started('t1'))).toBe(true)
    expect(t.ingest('c1', started('t1'))).toBe(false)
    expect(t.snapshot('c1')).toHaveLength(1)
  })

  test('会话之间互不干扰', () => {
    const t = new BackgroundTaskTracker(() => 1000)
    t.ingest('c1', started('t1'))
    expect(t.snapshot('c2')).toEqual([])
  })

  test('forget 清掉整条会话的状态', () => {
    const t = new BackgroundTaskTracker(() => 1000)
    t.ingest('c1', started('t1'))
    t.ingest('c1', terminal('t1'))
    t.forget('c1')
    expect(t.snapshot('c1')).toEqual([])
    expect(t.canOpenPushedTurn('c1')).toBe(false)
  })
})

describe('BackgroundTaskTracker 自发轮次上膛', () => {
  test('跟踪中的任务报终态才上膛', () => {
    const t = new BackgroundTaskTracker(() => 1000)
    t.ingest('c1', started('t1'))
    expect(t.canOpenPushedTurn('c1')).toBe(false)
    t.ingest('c1', terminal('t1'))
    expect(t.canOpenPushedTurn('c1')).toBe(true)
  })

  test('没经过 task_started 的终态不上膛', () => {
    const t = new BackgroundTaskTracker(() => 1000)
    t.ingest('c1', terminal('unknown'))
    expect(t.canOpenPushedTurn('c1')).toBe(false)
  })

  test('进度 ping 不上膛', () => {
    const t = new BackgroundTaskTracker(() => 1000)
    t.ingest('c1', started('t1'))
    t.ingest('c1', progressPing('t1'))
    expect(t.canOpenPushedTurn('c1')).toBe(false)
    expect(t.snapshot('c1')).toHaveLength(1)
  })

  test('开过一轮就退膛', () => {
    const t = new BackgroundTaskTracker(() => 1000)
    t.ingest('c1', started('t1'))
    t.ingest('c1', terminal('t1'))
    t.disarm('c1')
    expect(t.canOpenPushedTurn('c1')).toBe(false)
  })

  test('上一轮不是引擎自己收尾的就不开', () => {
    const t = new BackgroundTaskTracker(() => 1000)
    t.ingest('c1', started('t1'))
    t.ingest('c1', terminal('t1'))
    t.noteTurnEnd('c1', false)
    expect(t.canOpenPushedTurn('c1')).toBe(false)
    t.noteTurnEnd('c1', true)
    expect(t.canOpenPushedTurn('c1')).toBe(true)
  })

  test('膛过期后不再开', () => {
    let now = 1000
    const t = new BackgroundTaskTracker(() => now)
    t.ingest('c1', started('t1'))
    t.ingest('c1', terminal('t1'))
    now += PUSH_ARM_TTL_MS
    expect(t.canOpenPushedTurn('c1')).toBe(true)
    now += 1
    expect(t.canOpenPushedTurn('c1')).toBe(false)
  })

  test('任务结束在轮次进行中时，膛要留到那一轮收尾之后', () => {
    // 用户轮跑着的时候后台任务完成：引擎把通知排在队列里，等这一轮结束才 ask()。
    // 收尾时 noteTurnEnd(true) 不能把膛抹掉，否则那一轮自发汇报会被整轮丢弃。
    const t = new BackgroundTaskTracker(() => 1000)
    t.ingest('c1', started('t1'))
    t.ingest('c1', terminal('t1'))
    t.noteTurnEnd('c1', true)
    expect(t.canOpenPushedTurn('c1')).toBe(true)
  })
})
