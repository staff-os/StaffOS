/**
 * 会话键与消息拼装 —— 纯逻辑，不碰 DataAgent 的 `adapters/common`。
 *
 * 单独成文件是为了可单测：`channel.ts` 依赖的 `adapters/common/*` 只有在镜像里
 * 才有实现（平台仓库里只有类型替身），import 它的模块在本地跑不起来。
 */

import type { ChatRequest } from './tunnelClient.js'

/**
 * chatId 即 DataAgent 侧的会话键。
 *
 * 带上平台会话 id，让同一 workspace 的不同对话各自持有一个 DataAgent session
 * 并发执行——共用一个的话，任何一轮卡住（等审批、长工具调用）都会把该用户的
 * 全部新对话堵死。与 `bridges/qwenpaw/channel.py::_session_id_for` 同构。
 */
export function chatIdFor(
  req: Pick<ChatRequest, 'workspaceId' | 'sessionKey' | 'requestId'>,
): string {
  if (!req.workspaceId) return `staffos:${req.requestId}`
  return req.sessionKey
    ? `workspace:${req.workspaceId}:${req.sessionKey}`
    : `workspace:${req.workspaceId}`
}

/** 拼接所有消息正文，保证 system prompt 与上下文都送到 agent。 */
export function extractContent(messages: Array<Record<string, unknown>>): string {
  const parts: string[] = []
  for (const msg of messages) {
    const content = msg?.content
    if (typeof content === 'string') {
      if (content) parts.push(content)
      continue
    }
    if (!Array.isArray(content)) continue
    const texts: string[] = []
    for (const item of content) {
      if (typeof item === 'string') {
        texts.push(item)
        continue
      }
      const text = (item as Record<string, unknown> | null)?.text
      if (typeof text === 'string') texts.push(text)
    }
    if (texts.length > 0) parts.push(texts.join('\n'))
  }
  return parts.join('\n\n')
}

/** 只留下能安全作为单层目录名的字符，挡掉路径穿越。 */
export function sanitizeSegment(value: string): string {
  return /^[A-Za-z0-9_-]+$/.test(value) ? value : ''
}

/** DataAgent HTTP 地址 → WebSocket 地址（WsBridge 要的是 ws:// 形式）。 */
export function toWsUrl(httpUrl: string): string {
  return httpUrl.replace(/^https:/, 'wss:').replace(/^http:/, 'ws:')
}

/**
 * 审批等待上限。
 *
 * DataAgent 在 `waiting_permission` 阶段会**暂停**自己的轮次看门狗
 * （`src/server/ws/handler.ts`），审批本身没有超时，无人处理就永远挂着。平台侧
 * portal 网关 `/api/` 的 proxy_read_timeout 是 300s，压到 240s 保证是 bridge 先
 * 给出结论、工作台卡片能落地，而不是网关先掐断 SSE。
 *
 * `0` 表示不设上限，交由平台侧自己收敛；非法值回落默认。
 */
export function resolveApprovalTimeoutMs(
  raw = process.env.STAFFOS_APPROVAL_TIMEOUT_MS,
): number {
  if (!raw?.trim()) return 240_000
  const parsed = Number.parseInt(raw, 10)
  if (parsed === 0) return 0
  return Number.isFinite(parsed) && parsed > 0 ? parsed : 240_000
}
