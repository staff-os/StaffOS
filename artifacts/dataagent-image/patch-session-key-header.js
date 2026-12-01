#!/usr/bin/env node
/**
 * 构建期补丁：让引擎在每次模型请求上带回平台的会话键。
 *
 * 为什么要打补丁而不是改上游：这一跳没有替代路径。真正发模型请求的是引擎
 * spawn 出来的 CLI 子进程，bridge 不在那条链路上，llm-proxy 只看得见请求头。
 * 不带这个头，平台就只能拿「实例 + 轮次时间区间」反推调用归属 —— 同一个
 * 智能体同时服务多路对话时那种反推是靠不住的（见
 * docs/细粒度日志审计.md §5）。而上游 DataAgent 仓库不归本项目改，
 * 于是收口在镜像构建这一层：改动只存在于派生镜像里，上游怎么演进都不受影响。
 *
 * 会话键从哪来：bridge 建会话时把 workDir 定为 `<workspace 根>/<sessionKey>`
 * （`bridges/dataagent/src/channel.ts` 的 `resolveWorkDir`），而 CLI 子进程的
 * cwd 与 `CALLER_DIR` 就是这个 workDir。所以路径末段即平台会话键，
 * 不需要新协议、不需要映射表、bridge 一行都不用改。
 *
 * 只认平台会话键的形态（uuid 或 dispatch-uuid）才注入：会话键不合规时
 * bridge 会退回 workspace 根目录（`sanitizeSegment` 返回空串），那时末段是
 * 「workspace」这类普通目录名，注入它等于往审计里灌垃圾。宁可不注入 ——
 * 平台侧会退回推断归位，并在界面上标明是推断的。
 *
 * 幂等：重复执行会跳过。锚点对不上直接以非 0 退出，让镜像构建失败 ——
 * 上游改了这个函数而补丁静默不生效的话，症状是「审计里所有调用都归不了位」，
 * 那种问题要到线上排查时才发现。
 */

const fs = require('node:fs')

const TARGET = process.argv[2]

/** 上游那两行原样保留，补丁追加在后面。对不上说明上游动过这个函数。 */
const ANCHOR = `export function applyModelProviderRequestHeaders(headers: Headers): void {
  headers.set(MODEL_PROVIDER_USER_AGENT_HEADER, getModelProviderUserAgent())
  headers.set(MODEL_PROVIDER_TRACE_ID_HEADER, randomUUID())
}`

const MARKER = 'STAFFOS_SESSION_KEY_HEADER'

const REPLACEMENT = `// ── StaffOS 平台注入（artifacts/dataagent-image/patch-session-key-header.js）──
// 平台按这个头把每次模型调用归到具体会话（细粒度日志审计的钻取入口）。
// 独立运行时 cwd 不是平台的会话目录，取不到就不带，行为与上游一致。
export const STAFFOS_SESSION_KEY_HEADER = 'x-staffos-session-key'

// 平台会话键的两种形态：单聊直接是会话 id，调度链路带 dispatch- 前缀。
const STAFFOS_SESSION_KEY_RE =
  /^(?:dispatch-)?[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$/

function staffosSessionKey(): string | null {
  // CALLER_DIR 优先：子进程由 conversationService 显式设成 workDir，
  // 而 cwd 在极端情况下会被上游的 fallback 分支换掉（workDir 不可写时）。
  for (const dir of [process.env.CALLER_DIR, process.cwd()]) {
    if (!dir) continue
    const segment = dir.replace(/[/\\\\]+$/, '').split(/[/\\\\]/).pop()
    if (segment && STAFFOS_SESSION_KEY_RE.test(segment)) return segment
  }
  return null
}

export function applyModelProviderRequestHeaders(headers: Headers): void {
  headers.set(MODEL_PROVIDER_USER_AGENT_HEADER, getModelProviderUserAgent())
  headers.set(MODEL_PROVIDER_TRACE_ID_HEADER, randomUUID())
  const staffosKey = staffosSessionKey()
  if (staffosKey) headers.set(STAFFOS_SESSION_KEY_HEADER, staffosKey)
}`

function main() {
  let source
  try {
    source = fs.readFileSync(TARGET, 'utf-8')
  } catch (err) {
    console.error(`[patch] 读不到 ${TARGET}：${err.message}`)
    console.error('[patch] 上游镜像的源码布局变了，补丁需要重新定位')
    process.exit(1)
  }

  if (source.includes(MARKER)) {
    console.log('[patch] 会话键请求头补丁已存在，跳过')
    return
  }

  if (!source.includes(ANCHOR)) {
    console.error(`[patch] 在 ${TARGET} 里找不到预期的 applyModelProviderRequestHeaders 实现`)
    console.error('[patch] 上游改了这个函数，补丁必须跟着改 —— 不能静默放过：')
    console.error('[patch] 那样审计里所有模型调用都会归不了位，而这要到线上才看得出来')
    process.exit(1)
  }

  const patched = source.replace(ANCHOR, REPLACEMENT)
  fs.writeFileSync(TARGET, patched, 'utf-8')
  console.log(`[patch] 已注入会话键请求头到 ${TARGET}`)
}

main()
