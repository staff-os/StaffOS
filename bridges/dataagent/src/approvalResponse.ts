/**
 * 审批结论回投引擎的那一帧。
 *
 * 单独成文件而不是塞在 channel.ts 里，是为了能脱离 `../common/*` 的运行时单测：
 * 那个目录在本仓库只有 `.d.ts` 类型替身，真实实现在镜像里（见 common/README.md），
 * 所以这里只能 `import type`。
 */

import type { WsBridge } from '../common/ws-bridge.js'

/**
 * `WsBridge` 的内部发帧口。
 *
 * `adapters/common/ws-bridge.ts` 里 `send` 声明为 `private` —— 那是 TS 的编译期
 * 约束（不是 `#private` 字段），运行时就是原型上的普通方法。
 */
type RawFrameSender = {
  send?: (chatId: string, message: Record<string, unknown>) => boolean
}

/**
 * 回投 `permission_response`，需要时带上 `updatedInput`。
 *
 * 为什么不直接用 `bridge.sendPermissionResponse`：那个便捷方法的签名只有
 * `(chatId, requestId, allowed, rule)`，没开放 `updatedInput`。而引擎的
 * `permission_response` 协议本身是有这个字段的（DataAgent `src/server/ws/events.ts`
 * 的 ClientMessage，`ws/handler.ts` 透传给 `conversationService.respondToPermission`），
 * 桌面端 AskUserQuestion 的答案走的就是它。引擎仓库不归我们改，所以这里自己组同一
 * 条合法帧发出去——发的不是私货字段，只是绕过一个没开放参数的封装。
 *
 * 内部方法要是哪天被重构掉，退回公开方法放行：这一轮的答案丢了（模型会拿到一个没有
 * answers 的工具结果），但引擎不会一直阻塞在 waiting_permission —— 它在等审批期间
 * 停掉了自己的轮次看门狗，没人回帧这一轮就永远挂着。
 */
export function sendPermissionResponse(
  bridge: WsBridge,
  chatId: string,
  requestId: string,
  allowed: boolean,
  rule?: string,
  updatedInput?: Record<string, unknown>,
): boolean {
  if (!updatedInput) return bridge.sendPermissionResponse(chatId, requestId, allowed, rule)

  const send = (bridge as unknown as RawFrameSender).send
  if (typeof send !== 'function') {
    console.warn('[dataagent] WsBridge.send 不可用，审批答案无法回传，退回普通放行')
    return bridge.sendPermissionResponse(chatId, requestId, allowed, rule)
  }
  const message: Record<string, unknown> = {
    type: 'permission_response',
    requestId,
    allowed,
    updatedInput,
  }
  if (rule) message.rule = rule
  return send.call(bridge, chatId, message)
}

/** 平台回传的审批答案：只收 `问题 → 答案` 的字符串映射，其余形状一概丢弃。 */
export function normalizeAnswers(raw: unknown): Record<string, string> | null {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null
  const answers: Record<string, string> = {}
  for (const [question, answer] of Object.entries(raw as Record<string, unknown>)) {
    if (typeof answer !== 'string') continue
    if (!question.trim() || !answer.trim()) continue
    answers[question] = answer
  }
  return Object.keys(answers).length > 0 ? answers : null
}
