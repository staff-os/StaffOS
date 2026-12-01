import { describe, expect, it } from 'vitest'
import { isComposerBlocked, resolveConnectionStatus } from './workbench'

describe('resolveConnectionStatus', () => {
  it('非严格模式下原样透传后端判定', () => {
    expect(resolveConnectionStatus('ready', false, false)).toBe('ready')
    expect(resolveConnectionStatus('connecting', false, false)).toBe('connecting')
    expect(resolveConnectionStatus('offline', false, false)).toBe('offline')
  })

  it('严格模式下把「pod 健康推断」的 ready 降级为 connecting', () => {
    expect(resolveConnectionStatus('ready', false, true)).toBe('connecting')
  })

  it('严格模式下隧道真的连上才认 ready', () => {
    expect(resolveConnectionStatus('ready', true, true)).toBe('ready')
  })

  it('严格模式不影响非 ready 的判定', () => {
    expect(resolveConnectionStatus('offline', false, true)).toBe('offline')
    expect(resolveConnectionStatus(undefined, false, true)).toBeUndefined()
  })
})

describe('isComposerBlocked', () => {
  it('未连接与连接中都锁住输入', () => {
    expect(isComposerBlocked('connecting')).toBe(true)
    expect(isComposerBlocked('offline')).toBe(true)
  })

  it('就绪可发送；unknown 是首次探测前的短暂态，同样放行', () => {
    expect(isComposerBlocked('ready')).toBe(false)
    expect(isComposerBlocked('unknown')).toBe(false)
  })
})
