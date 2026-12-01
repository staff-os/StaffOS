import { describe, expect, it } from 'vitest'
import { splitRunSegments } from './chat'

const ts = '2026-01-01T00:00:00Z'
const think = (k: string) => ({ kind: 'thinking' as const, key: k, ts, text: 'x' })
const tool = (k: string) => ({ kind: 'tool' as const, key: k, ts, callId: k })
const text = (k: string) => ({ kind: 'text' as const, key: k, ts, text: 'x' })
const approval = (k: string, resolved = false) => ({ kind: 'approval' as const, key: k, ts, requestId: k, resolved })

const keys = (segs: { key: string }[]) => segs.map((s) => s.key)

describe('splitRunSegments', () => {
  it('末尾连续的正文段才是最终回复', () => {
    const r = splitRunSegments([think('t1'), tool('a'), text('m1'), text('m2')])
    expect(keys(r.process)).toEqual(['t1', 'a'])
    expect(keys(r.reply)).toEqual(['m1', 'm2'])
  })

  it('工具之间的叙述留在过程区，且保持原始顺序', () => {
    const r = splitRunSegments([text('m0'), tool('a'), text('m1'), tool('b'), text('m2')])
    expect(keys(r.process)).toEqual(['m0', 'a', 'm1', 'b'])
    expect(keys(r.reply)).toEqual(['m2'])
  })

  it('没有过程段时整段都是回复', () => {
    const r = splitRunSegments([text('m0'), text('m1')])
    expect(r.process).toEqual([])
    expect(keys(r.reply)).toEqual(['m0', 'm1'])
  })

  it('过程段收尾（还没开始答复）时回复为空', () => {
    const r = splitRunSegments([text('m0'), tool('a')])
    expect(keys(r.process)).toEqual(['m0', 'a'])
    expect(r.reply).toEqual([])
  })

  it('待处理的审批不进过程区，单独拎出来保持可操作', () => {
    const r = splitRunSegments([tool('a'), approval('r1'), tool('b')])
    expect(keys(r.process)).toEqual(['a', 'b'])
    expect(keys(r.pendingApprovals)).toEqual(['r1'])
  })

  it('已有结论的审批并入过程区', () => {
    const r = splitRunSegments([tool('a'), approval('r1', true), tool('b')])
    expect(keys(r.process)).toEqual(['a', 'r1', 'b'])
    expect(r.pendingApprovals).toEqual([])
  })

  it('待处理审批在末尾时，它前面的叙述仍算过程', () => {
    const r = splitRunSegments([text('m0'), tool('a'), text('m1'), approval('r1')])
    expect(keys(r.process)).toEqual(['m0', 'a', 'm1'])
    expect(r.reply).toEqual([])
    expect(keys(r.pendingApprovals)).toEqual(['r1'])
  })
})
