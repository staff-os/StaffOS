/**
 * dataagent-staffos-bridge 进程入口。
 *
 * 以 DataAgent IM adapter 的形态运行（镜像里落在 `/app/adapters/staffos/`），
 * 由 entrypoint 在 `dataagent server` 之后 exec 起来：连上平台 tunnel，把
 * `chat.request` 翻成 DataAgent 会话消息，再把会话事件翻回 `chat.response.*`。
 */

import { readFileSync } from 'node:fs'

import { StaffOSChannel, SHUTDOWN_REASON } from './channel.js'
import { resolveConfig } from './config.js'
import { startScheduleWatch } from './engineSchedules.js'
import { syncProviderFromPlatform, waitForServerReady } from './provisioner.js'
import { TunnelClient } from './tunnelClient.js'

/**
 * 整个退出流程的预算，两段等待（排水 + 等引擎）共用这一份。
 *
 * 必须小于**编排层里最短的那个**宽限期，否则收尾做到一半被 SIGKILL 打断，等于没做。
 * 这里取 9 秒：`docker stop` 默认给 10 秒，K8s 的 `terminationGracePeriodSeconds`
 * 默认 30 秒——按前者定，两边都安全。宽限期调过的部署可以用
 * `STAFFOS_SHUTDOWN_BUDGET_MS` 覆盖。
 *
 * 分段各自设上限也不够：8 秒排水 + 5 秒等引擎叠起来就是 13 秒，已经越过 docker 的
 * 默认宽限期了。所以按剩余预算算，而不是给每段一个独立超时。
 */
const SHUTDOWN_BUDGET_MS = envInt('STAFFOS_SHUTDOWN_BUDGET_MS', 9_000)

/** 排水单独的上限，与预算取小。 */
const DRAIN_TIMEOUT_MS = 8_000

function envInt(name: string, fallback: number): number {
  const raw = process.env[name]?.trim()
  const value = raw ? Number.parseInt(raw, 10) : Number.NaN
  return Number.isInteger(value) && value > 0 ? value : fallback
}

/**
 * 把 SIGTERM 转给 DataAgent server 并等它退出。
 *
 * bridge 是容器的 PID 1，engine server 由 entrypoint 起在后台、exec 之后成了 bridge
 * 的子进程。**信号不会自己传过去**：编排层只把 SIGTERM 送给 PID 1。不转发的话
 * 引擎一路被 SIGKILL，会话记录来不及落盘、cronScheduler 的收尾也不跑。
 *
 * （entrypoint 里曾有一个 `trap terminate TERM INT`，写在 `exec` 之前，从来没生效
 * 过——exec 替换进程时 trap 就没了。现在改成由这里负责。）
 */
async function stopEngineServer(budgetMs: number): Promise<void> {
  const pids = pidsFromEnv('DATA_AGENT_SERVER_PID')
  await stopChildren(pids, '引擎', budgetMs)
}

/**
 * 把 SIGTERM 转给 entrypoint 拉起的 IM adapter（飞书 / 钉钉）。
 *
 * 和引擎同一个道理：它们是 exec 之后 bridge 的子进程，信号只到 PID 1。不转发的话
 * 它们一路被 SIGKILL，正在回复的那条 IM 消息就断在半路，用户那边永远等不到下文。
 *
 * **要停在引擎之前**：adapter 是入口，它还活着就可能往引擎发新一轮请求，而引擎
 * 那边已经在收尾了。
 */
async function stopImAdapters(budgetMs: number): Promise<void> {
  const pids = pidsFromEnv('DATA_AGENT_ADAPTER_PIDS')
  await stopChildren(pids, 'IM adapter', budgetMs)
}

/** 读一个装着若干 pid 的环境变量（空格分隔），过滤掉不像 pid 的值。 */
function pidsFromEnv(name: string): number[] {
  return (process.env[name]?.trim() || '')
    .split(/\s+/)
    .map((raw) => Number.parseInt(raw, 10))
    .filter((pid) => Number.isInteger(pid) && pid > 1)
}

/**
 * 给这批子进程发 SIGTERM 并等它们退出。
 *
 * **并发等而不是逐个等**：串行的话第一个进程慢下来就把整份预算吃光，后面几个
 * 只剩被 SIGKILL 的份。
 */
async function stopChildren(
  pids: number[], label: string, budgetMs: number,
): Promise<void> {
  if (budgetMs <= 0 || pids.length === 0) return

  const signalled = pids.filter((pid) => {
    try {
      process.kill(pid, 'SIGTERM')
      return true
    } catch {
      return false // 已经不在了
    }
  })
  if (signalled.length === 0) return
  console.log('[bridge] 已通知%s进程 %s 退出，等待中…', label, signalled.join(' '))

  const deadline = Date.now() + budgetMs
  while (Date.now() < deadline) {
    if (signalled.every((pid) => !isRunning(pid))) return
    await new Promise((r) => setTimeout(r, 50))
  }
  const alive = signalled.filter(isRunning)
  console.warn('[bridge] %s进程 %s 未在 %dms 内退出', label, alive.join(' '), budgetMs)
}

/**
 * 进程还在跑吗。
 *
 * **不能只用 `process.kill(pid, 0)`**：引擎退出后会变成僵尸进程——bridge 是容器的
 * PID 1，而 Bun 没有 `waitpid`，收不走子进程的退出码，进程表里那一项就一直留着。
 * 僵尸进程对 `kill(pid, 0)` 照样返回成功，于是「等它退出」永远等不到，白白耗满超时
 * （实测：引擎其实几百毫秒就退完了，却硬等 5 秒）。
 *
 * 所以先读 `/proc/<pid>/stat` 的进程状态，`Z` 视为已退出。拿不到 /proc 时退回
 * 信号探测——那是只在非 Linux 上才会走到的兜底路径。
 */
function isRunning(pid: number): boolean {
  try {
    // stat 的格式是 `pid (comm) state ...`，comm 可能含空格和括号，
    // 从最后一个 ')' 之后取状态字符才不会被文件名带偏。
    const stat = readFileSync(`/proc/${pid}/stat`, 'utf8')
    const state = stat.slice(stat.lastIndexOf(')') + 1).trim()[0]
    return state !== 'Z'
  } catch {
    /* 没有 /proc（读不到、非 Linux）时走下面的信号探测 */
  }
  try {
    process.kill(pid, 0)
    return true
  } catch {
    return false
  }
}

async function main(): Promise<void> {
  const config = resolveConfig()
  console.log(
    '[bridge] 启动 — server=%s tunnel=%s instance=%s workspace=%s',
    config.serverUrl,
    config.tunnelUrl || '<未配置>',
    config.instanceId || '<未配置>',
    config.workspaceId || '<未配置>',
  )

  // 先等本地引擎起来：tunnel 一旦认证成功平台就可能立刻下发对话，此时
  // /api/sessions 还没就绪的话第一轮必然失败。
  if (!(await waitForServerReady(config.serverUrl))) {
    console.error('[bridge] DataAgent 服务未就绪，退出让容器重启')
    process.exit(1)
  }

  // 模型配置由平台写在数据卷里，引擎自己不认那个文件，落地要靠这一步。
  // 失败不阻断启动：没配模型也应该能连上 tunnel，让工作台看到实例在线并报错。
  await syncProviderFromPlatform(config).catch((err) => {
    console.error('[bridge] 模型配置同步失败（非致命）:', err)
  })

  // 引擎自带的定时任务完全不经过 tunnel，平台看不见也管不住（见 engineSchedules.ts）。
  // 引擎目前没有关掉内部调度器的开关，这里至少把缺口写进日志。
  const stopScheduleWatch = startScheduleWatch(config.serverUrl)

  const tunnel = new TunnelClient({
    url: config.tunnelUrl,
    instanceId: config.instanceId,
    token: config.token,
    callbacks: {
      onAuthOk: () => console.log('[bridge] tunnel 认证通过'),
      onAuthError: (reason) => console.error('[bridge] tunnel 认证失败: %s', reason),
      onClose: (code, reason) => console.warn('[bridge] tunnel 断开: %d %s', code, reason),
      onReconnecting: (attempt) => console.log('[bridge] tunnel 重连中（第 %d 次）', attempt),
    },
  })

  const channel = new StaffOSChannel(config, tunnel)
  tunnel.setHandlers({
    onChatRequest: (req) => channel.handleChatRequest(req),
    onChatCancel: (requestId) => channel.handleChatCancel(requestId),
    onApprovalDecision: (payload) => channel.handleApprovalDecision(payload),
  })

  let shuttingDown = false
  const shutdown = async (signal: string) => {
    // 编排层在宽限期内可能连发两次信号；第二次跟着第一次走，别把收尾打断。
    if (shuttingDown) return
    shuttingDown = true
    console.log('[bridge] 收到 %s，正在退出…', signal)
    stopScheduleWatch()

    // 先不再接单、给在跑的轮次补收尾帧，再等它们真正出网。顺序反了就等于没做：
    // 帧还在 socket 缓冲里进程就没了，平台那边 run 一样卡在 running。
    const interrupted = channel.shutdown(SHUTDOWN_REASON)
    if (interrupted > 0) {
      console.log('[bridge] 已中断 %d 个在跑的轮次并回帧', interrupted)
    }
    const budgetEnd = Date.now() + SHUTDOWN_BUDGET_MS
    await tunnel.drainAndClose(Math.min(DRAIN_TIMEOUT_MS, budgetEnd - Date.now()))
    // IM adapter 排在引擎前面：它们是入口，还活着就可能再往引擎投一轮。
    await stopImAdapters(budgetEnd - Date.now())
    await stopEngineServer(budgetEnd - Date.now())
    console.log('[bridge] 退出完成')
    process.exit(0)
  }
  process.on('SIGTERM', () => void shutdown('SIGTERM'))
  process.on('SIGINT', () => void shutdown('SIGINT'))

  if (!tunnel.start()) {
    // 配置不全时不退出：容器仍需保持存活，等平台补下发配置后重启 bridge。
    // 直接退出会让 Pod 陷入 CrashLoopBackOff，运维看到的是"引擎起不来"。
    console.warn('[bridge] tunnel 未启动，进程保持存活等待配置')
  }

  // 常驻：所有工作都在 tunnel 与 WsBridge 的事件回调里。
  await new Promise<never>(() => {})
}

main().catch((err) => {
  console.error('[bridge] 启动失败:', err)
  process.exit(1)
})
