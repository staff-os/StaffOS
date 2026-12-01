/**
 * 引擎自带定时任务的巡检。
 *
 * DataAgent 有自己的一套定时任务（`/api/scheduled-tasks` + `cronScheduler`），
 * 它直接 spawn CLI 跑 agent 轮次，**完全不经过 tunnel**。于是这些执行：
 *
 * - 不产生 `AgentRun`，因此不落 `InstanceScheduleRun`、没有事件、没有 stop_reason
 * - 不过 `session_budget` 的门禁，`InstanceSchedule.budget_tokens` 管不到它
 * - 不触发平台 Webhook，失败了没人知道
 *
 * 唯一还看得见的是钱：任务默认用引擎的 active provider，也就是平台下发的那条托管
 * 记录，凭据是 `wp_api_key`，所以 token 开销仍会以本实例身份记进平台的 `LlmUsageLog`。
 * 换句话说这是**审计与门禁的缺口，不是隐形消费的缺口**——除非用户在引擎界面里自己
 * 加了一条带私有 Key 的 provider，那属于更大范围的问题。
 *
 * 根治要靠引擎提供「托管模式下不启动内部调度器」的开关（`cronScheduler.start()`
 * 目前是无条件调用的）。在那之前，这里至少把缺口从「无人知晓」变成「日志里写着」。
 */

const REQUEST_TIMEOUT_MS = 10_000

/** 巡检间隔。只在集合变化时才打日志，所以这个频率不会刷屏。 */
export const SCAN_INTERVAL_MS = 15 * 60 * 1000

/** `/api/scheduled-tasks` 返回的一条任务，只取巡检要用的字段。 */
export type EngineScheduledTask = {
  id?: unknown
  name?: unknown
  cron?: unknown
  enabled?: unknown
}

export type ScheduleScan = {
  /** 会真的被触发的任务，按 id 排序，便于比较两次巡检。 */
  activeIds: string[]
  /** 给日志用的可读描述。 */
  descriptions: string[]
}

/**
 * 从响应体里挑出「会真的被触发」的任务。
 *
 * `enabled` 缺省即启用（引擎 `CronTask.enabled?: boolean` 的语义是「允许停用而不删除」），
 * 所以只有显式 `false` 才算停用。
 */
export function scanScheduledTasks(body: unknown): ScheduleScan {
  const tasks = extractTasks(body)
  const active: Array<{ id: string; text: string }> = []
  for (const task of tasks) {
    if (task.enabled === false) continue
    const id = typeof task.id === 'string' && task.id ? task.id : ''
    if (!id) continue
    const name = typeof task.name === 'string' && task.name.trim() ? task.name.trim() : '(未命名)'
    const cron = typeof task.cron === 'string' && task.cron.trim() ? task.cron.trim() : '(无表达式)'
    active.push({ id, text: `${name} [${cron}]` })
  }
  active.sort((a, b) => (a.id < b.id ? -1 : a.id > b.id ? 1 : 0))
  return {
    activeIds: active.map((entry) => entry.id),
    descriptions: active.map((entry) => entry.text),
  }
}

function extractTasks(body: unknown): EngineScheduledTask[] {
  if (Array.isArray(body)) return body as EngineScheduledTask[]
  if (body && typeof body === 'object') {
    const tasks = (body as Record<string, unknown>).tasks
    if (Array.isArray(tasks)) return tasks as EngineScheduledTask[]
  }
  return []
}

/** 两次巡检的结果是否相同（只比 id 集合，改名字不值得再报一次）。 */
export function sameSchedules(a: string[], b: string[]): boolean {
  if (a.length !== b.length) return false
  return a.every((id, index) => id === b[index])
}

/**
 * 起一个常驻巡检：发现引擎侧有启用中的定时任务就写一条告警日志，
 * 集合恢复为空时写一条恢复日志。返回停止函数。
 *
 * 读不到就跳过本轮（引擎在重启、鉴权变了都可能读不到），不打日志也不改记忆中的
 * 集合——否则引擎一抖就会刷出一对「消失了/又出现了」。
 */
export function startScheduleWatch(
  serverUrl: string,
  options: {
    intervalMs?: number
    fetchTasks?: (serverUrl: string) => Promise<unknown>
    log?: (message: string, ...args: unknown[]) => void
  } = {},
): () => void {
  const intervalMs = options.intervalMs ?? SCAN_INTERVAL_MS
  const fetchTasks = options.fetchTasks ?? fetchScheduledTasks
  const log = options.log ?? ((msg: string, ...args: unknown[]) => console.warn(msg, ...args))

  let known: string[] | null = null
  let stopped = false

  const tick = async () => {
    let body: unknown
    try {
      body = await fetchTasks(serverUrl)
    } catch {
      return // 读不到就当本轮没发生，见函数注释
    }
    if (stopped) return
    const scan = scanScheduledTasks(body)
    if (known !== null && sameSchedules(known, scan.activeIds)) return
    known = scan.activeIds

    if (scan.activeIds.length === 0) {
      log('[schedules] 引擎侧没有启用中的定时任务')
      return
    }
    log(
      '[schedules] 引擎侧有 %d 个启用中的定时任务，它们不经过平台：不落 InstanceScheduleRun、' +
        '不过会话预算门禁、失败不触发 Webhook（token 开销仍会记进 LlmUsageLog）。任务：%s',
      scan.activeIds.length,
      scan.descriptions.join('、'),
    )
  }

  void tick()
  const timer = setInterval(() => void tick(), intervalMs)
  timer.unref?.()
  return () => {
    stopped = true
    clearInterval(timer)
  }
}

/** 读引擎的定时任务列表。鉴权头与 `WsBridge` / `AdapterHttpClient` 同源。 */
async function fetchScheduledTasks(serverUrl: string): Promise<unknown> {
  const headers: Record<string, string> = {}
  const adapterToken = process.env.DATA_AGENT_ADAPTER_AUTH_TOKEN?.trim()
  if (adapterToken) headers['X-Data-Agent-Adapter-Token'] = adapterToken

  const res = await fetch(`${serverUrl.replace(/\/$/, '')}/api/scheduled-tasks`, {
    headers,
    signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
  })
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  return res.json()
}
