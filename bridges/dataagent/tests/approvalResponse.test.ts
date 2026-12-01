/**
 * channel 侧审批回投的两个辅助：`sendPermissionResponse` / `normalizeAnswers`。
 *
 * 这里锁的是「答案怎么回到引擎」这条路：引擎的 `permission_response` 协议本身有
 * `updatedInput`，但 `adapters/common/ws-bridge.ts` 的便捷方法没开放这个参数，
 * bridge 侧要自己组帧。引擎那边哪天把内部 `send` 重构掉，兜底分支必须仍能放行。
 */

import { describe, expect, test } from 'bun:test'
import { normalizeAnswers, sendPermissionResponse } from '../src/approvalResponse.js'
import type { WsBridge } from '../common/ws-bridge.js'

type Sent = { chatId: string; message: Record<string, unknown> }

/** WsBridge 的最小替身：记录两条路径各自收到了什么。 */
function fakeBridge(options: { withRawSend?: boolean } = {}) {
  const rawFrames: Sent[] = []
  const convenience: Array<{
    chatId: string
    requestId: string
    allowed: boolean
    rule?: string
  }> = []
  const bridge = {
    sendPermissionResponse(chatId: string, requestId: string, allowed: boolean, rule?: string) {
      convenience.push({ chatId, requestId, allowed, ...(rule ? { rule } : {}) })
      return true
    },
    ...(options.withRawSend === false
      ? {}
      : {
          send(chatId: string, message: Record<string, unknown>) {
            rawFrames.push({ chatId, message })
            return true
          },
        }),
  }
  return { bridge: bridge as unknown as WsBridge, rawFrames, convenience }
}

describe('sendPermissionResponse', () => {
  test('没有 updatedInput 时走公开的便捷方法', () => {
    const { bridge, rawFrames, convenience } = fakeBridge()
    expect(sendPermissionResponse(bridge, 'chat-1', 'req-1', true, 'always')).toBe(true)
    expect(rawFrames).toEqual([])
    expect(convenience).toEqual([
      { chatId: 'chat-1', requestId: 'req-1', allowed: true, rule: 'always' },
    ])
  })

  test('带 updatedInput 时组一条完整的 permission_response 帧', () => {
    const { bridge, rawFrames, convenience } = fakeBridge()
    const updatedInput = { questions: [{ question: '起个名字吧？' }], answers: { '起个名字吧？': 'qwen3安全测试' } }
    expect(sendPermissionResponse(bridge, 'chat-1', 'req-1', true, undefined, updatedInput)).toBe(true)
    expect(convenience).toEqual([])
    expect(rawFrames).toEqual([
      {
        chatId: 'chat-1',
        message: { type: 'permission_response', requestId: 'req-1', allowed: true, updatedInput },
      },
    ])
  })

  test('rule 与 updatedInput 可以同时带上', () => {
    const { bridge, rawFrames } = fakeBridge()
    sendPermissionResponse(bridge, 'chat-1', 'req-1', true, 'always', { answers: { a: 'b' } })
    expect(rawFrames[0]?.message.rule).toBe('always')
  })

  // 引擎重构掉内部方法时，答案丢了可以接受，轮次卡死不行——引擎在
  // waiting_permission 期间停掉了自己的看门狗，没人回帧就一直挂着。
  test('内部 send 不可用时退回公开方法放行，不抛异常', () => {
    const { bridge, convenience } = fakeBridge({ withRawSend: false })
    expect(sendPermissionResponse(bridge, 'chat-1', 'req-1', true, undefined, { answers: {} })).toBe(true)
    expect(convenience).toEqual([{ chatId: 'chat-1', requestId: 'req-1', allowed: true }])
  })
})

describe('normalizeAnswers', () => {
  test('只留字符串答案', () => {
    expect(normalizeAnswers({ q1: 'a', q2: 42, q3: null, q4: 'b' })).toEqual({ q1: 'a', q4: 'b' })
  })

  test('空白的问题或答案一律丢弃', () => {
    expect(normalizeAnswers({ '  ': 'a', q: '   ' })).toBeNull()
  })

  test('非对象与空对象返回 null', () => {
    for (const raw of [null, undefined, 'text', 42, [], {}]) {
      expect(normalizeAnswers(raw)).toBeNull()
    }
  })
})
