import { describe, it, expect } from 'vitest'
import { statusMeta, isConversable } from './agentStatus'

describe('statusMeta', () => {
  it('三档各自有自己的文案与颜色，不共用一套', () => {
    const ready = statusMeta('ready')!
    const connecting = statusMeta('connecting')!
    const offline = statusMeta('offline')!
    expect(new Set([ready.label, connecting.label, offline.label]).size).toBe(3)
    expect(new Set([ready.color, connecting.color, offline.color]).size).toBe(3)
  })

  it('只有「启动中」会呼吸：状态会变的那一档才需要动效', () => {
    expect(statusMeta('connecting')!.pulse).toBe(true)
    expect(statusMeta('ready')!.pulse).toBeFalsy()
    expect(statusMeta('offline')!.pulse).toBeFalsy()
  })

  it('状态未知时什么都不画，不拿灰点冒充离线', () => {
    expect(statusMeta('unknown')).toBeNull()
    expect(statusMeta(undefined)).toBeNull()
  })
})

describe('isConversable', () => {
  it('只有明确的 offline 才算发不出消息', () => {
    expect(isConversable('offline')).toBe(false)
    expect(isConversable('ready')).toBe(true)
    expect(isConversable('connecting')).toBe(true)
    // 还没探到就当能用：宁可让用户点进去看输入框的提示，也别凭猜测拦人。
    expect(isConversable('unknown')).toBe(true)
    expect(isConversable(undefined)).toBe(true)
  })
})
