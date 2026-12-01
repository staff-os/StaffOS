/**
 * 后台任务跟踪 —— 纯逻辑，不碰 WebSocket，便于单测（与 `session.ts` 拆出来同理）。
 *
 * 解决两件事：
 *
 * 1. **运行中可见**。DataAgent 把长任务丢进后台（`run_in_background`）后就收尾本轮，
 *    平台显示「已完成」，用户看不出任务是死了还是还在跑。引擎其实一路在发
 *    `task_started` / `task_progress` / 终态 `task_notification`（引擎
 *    `utils/task/framework.ts` 与 `utils/sdkEventQueue.ts`，经 `server/ws/handler.ts`
 *    映射成 `system_notification`），只是 bridge 过去把这一类整个丢掉了。这里把它们
 *    收进一个集合，由 `channel.ts` 在每一轮的收尾帧上带一份快照给平台。
 *
 *    **逐轮快照就够用**，不需要额外的推送通道：集合变化只可能发生在轮次边界上——
 *    任务启动必然在某一轮之内，任务结束必然触发下一轮（见下）——所以每轮收尾各带
 *    一份，平台看到的状态不会漏。
 *
 * 2. **自发轮次的识别**。后台任务结束时引擎 `enqueueShellNotification` 入队一条
 *    `task-notification`，`cli/print.ts` 的 `drainCommandQueue` 把它喂进 `ask()`，
 *    于是**没有任何用户消息也会开出新一轮**。这一轮在平台侧没有 requestId 可回，
 *    过去被 `channel.ts` 整轮丢弃。终态通知就是这一轮的前置信号，收到即"上膛"
 *    （`armed`），随后第一帧内容到达时开一轮 pushed turn。
 */

import type { ServerMessage } from '../common/ws-bridge.js'

/** 随收尾帧发给平台的一条后台任务。字段名即 tunnel payload 里的字段名。 */
export type BackgroundTaskSnapshot = {
  task_id: string
  description: string
  task_type: string
  /** epoch ms。前端据此显示「已运行 N 分钟」。 */
  started_at: number
}

/**
 * 上膛的有效期。
 *
 * 正常路径上膛与自发轮次之间只隔毫秒级（引擎发完终态通知就 `ask()`）。留这个上限是
 * 为了兜住"上了膛却等不到那一轮"的情况——最典型的是前台子智能体：它同样会发终态
 * `task_notification`，但按引擎 `sdkEventQueue.ts` 的注释那条**不触发 LLM 循环**。
 * 膛一直挂着的话，一次无关的迟到帧就能开出一轮内容残缺的 pushed run。
 */
export const PUSH_ARM_TTL_MS = 10 * 60_000

/** 终态状态字。引擎 `TaskNotificationSdkEvent.status` 的取值域。 */
const TERMINAL_STATUS = new Set(['completed', 'failed', 'stopped', 'killed'])

type TrackedTask = BackgroundTaskSnapshot

type ChatState = {
  tasks: Map<string, TrackedTask>
  /** 终态通知到达的时刻；`undefined` 表示没上膛。 */
  armedAt?: number
  /**
   * 上一轮是不是正常收尾（引擎自己发的 `message_complete`）。
   *
   * 这是 pushed turn 与"已作废轮次的迟到帧"之间唯一可靠的分界：轮次被取消/报错
   * 收尾时引擎并没有停，后面还会陆续吐几百帧，那些帧不该开出一轮新的 run——平台侧
   * `adapter.py` 的孤儿 chat.cancel 才是给它们准备的收场。默认 true：还没跑过任何
   * 一轮时（例如实例刚起）没有"脏"的前一轮。
   */
  lastTurnClean: boolean
}

/** 从一条 `system_notification` 里读出任务生命周期语义。读不出就返回 none。 */
export type TaskLifecycle =
  | { kind: 'none' }
  | { kind: 'started'; task: BackgroundTaskSnapshot }
  | { kind: 'terminal'; taskId: string; status: string }

export function readTaskLifecycle(
  msg: ServerMessage,
  now: () => number = Date.now,
): TaskLifecycle {
  if (msg.type !== 'system_notification') return { kind: 'none' }
  const data = (msg.data ?? {}) as Record<string, unknown>
  const taskId = typeof data.task_id === 'string' ? data.task_id : ''
  if (!taskId) return { kind: 'none' }

  if (msg.subtype === 'task_started') {
    const description =
      (typeof data.description === 'string' && data.description) ||
      (typeof msg.message === 'string' && msg.message) ||
      '后台任务'
    return {
      kind: 'started',
      task: {
        task_id: taskId,
        description,
        task_type: typeof data.task_type === 'string' ? data.task_type : 'local_bash',
        started_at: now(),
      },
    }
  }

  if (msg.subtype === 'task_notification') {
    // 没有 status 的是进度 ping（引擎 `print.ts` 对无 `<status>` 的通知只发流事件，
    // 不当终态），不能据此销账，更不能上膛。
    const status = typeof data.status === 'string' ? data.status : ''
    if (!TERMINAL_STATUS.has(status)) return { kind: 'none' }
    return { kind: 'terminal', taskId, status }
  }

  // task_progress 只更新描述性信息，对集合与上膛都没有影响。
  return { kind: 'none' }
}

/**
 * 按 chatId 维护后台任务集合与"自发轮次上膛"状态。
 *
 * 只有**本集合里的**任务终态才上膛：没经过 `task_started` 的终态通知说明这个任务
 * 不是本会话跟踪的（跨会话广播、集合被会话重建清过），拿它开一轮没有依据。
 */
export class BackgroundTaskTracker {
  private readonly states = new Map<string, ChatState>()

  constructor(private readonly now: () => number = Date.now) {}

  private state(chatId: string): ChatState {
    let s = this.states.get(chatId)
    if (!s) {
      s = { tasks: new Map(), lastTurnClean: true }
      this.states.set(chatId, s)
    }
    return s
  }

  /** 吃一条引擎消息。返回它是否改变了任务集合（调用方据此决定要不要打日志）。 */
  ingest(chatId: string, msg: ServerMessage): boolean {
    const event = readTaskLifecycle(msg, this.now)
    if (event.kind === 'none') return false
    const s = this.state(chatId)

    if (event.kind === 'started') {
      if (s.tasks.has(event.task.task_id)) return false
      s.tasks.set(event.task.task_id, event.task)
      return true
    }

    if (!s.tasks.delete(event.taskId)) return false
    s.armedAt = this.now()
    return true
  }

  /** 当前仍在跑的后台任务，按启动时间排序。 */
  snapshot(chatId: string): BackgroundTaskSnapshot[] {
    const s = this.states.get(chatId)
    if (!s) return []
    return [...s.tasks.values()].sort((a, b) => a.started_at - b.started_at)
  }

  /** 是否可以为这个 chatId 开一轮 pushed turn。 */
  canOpenPushedTurn(chatId: string): boolean {
    const s = this.states.get(chatId)
    if (!s?.armedAt) return false
    if (!s.lastTurnClean) return false
    return this.now() - s.armedAt <= PUSH_ARM_TTL_MS
  }

  /** pushed turn 已开，退膛。 */
  disarm(chatId: string): void {
    const s = this.states.get(chatId)
    if (s) s.armedAt = undefined
  }

  /** 轮次收尾时记下它是不是引擎自己正常结束的。 */
  noteTurnEnd(chatId: string, clean: boolean): void {
    this.state(chatId).lastTurnClean = clean
  }

  /**
   * 丢掉一个 chatId 的全部状态。
   *
   * 会话重建（引擎换了 session）时调用：旧 session 里的任务已经随进程走了，留着
   * 只会让平台一直显示「运行中」，也可能拿一条过期的膛开出空轮。
   */
  forget(chatId: string): void {
    this.states.delete(chatId)
  }
}
