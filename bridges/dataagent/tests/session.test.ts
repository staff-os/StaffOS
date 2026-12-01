import { describe, expect, test } from 'bun:test'
import { readFileSync } from 'node:fs'
import { chatIdFor, extractContent, sanitizeSegment } from '../src/session.js'

describe('chatIdFor', () => {
  test('带会话 id 时每个对话一条 session', () => {
    expect(chatIdFor({ workspaceId: 'ws1', sessionKey: 'sess1', requestId: 'r1' })).toBe(
      'workspace:ws1:sess1',
    )
  })

  test('同一 workspace 的不同对话互不相同', () => {
    const a = chatIdFor({ workspaceId: 'ws1', sessionKey: 'sess1', requestId: 'r1' })
    const b = chatIdFor({ workspaceId: 'ws1', sessionKey: 'sess2', requestId: 'r2' })
    expect(a).not.toBe(b)
  })

  test('无会话 id 时回落 workspace 级', () => {
    expect(chatIdFor({ workspaceId: 'ws1', sessionKey: '', requestId: 'r1' })).toBe(
      'workspace:ws1',
    )
  })

  test('无 workspace 时按请求隔离', () => {
    expect(chatIdFor({ workspaceId: '', sessionKey: '', requestId: 'r1' })).toBe(
      'staffos:r1',
    )
  })
})

describe('extractContent', () => {
  test('拼接 system 与 user，保证上下文送达', () => {
    expect(
      extractContent([
        { role: 'system', content: '你是工作台助手' },
        { role: 'user', content: '统计上月销量' },
      ]),
    ).toBe('你是工作台助手\n\n统计上月销量')
  })

  test('多模态数组只取文本块', () => {
    expect(
      extractContent([
        { role: 'user', content: [{ type: 'text', text: '看这个' }, { type: 'image', url: 'x' }] },
      ]),
    ).toBe('看这个')
  })

  test('数组里的裸字符串也算文本', () => {
    expect(extractContent([{ role: 'user', content: ['a', 'b'] }])).toBe('a\nb')
  })

  test('空消息给出空串', () => {
    expect(extractContent([])).toBe('')
    expect(extractContent([{ role: 'user', content: '' }])).toBe('')
    expect(extractContent([{ role: 'user' }])).toBe('')
  })
})

describe('sanitizeSegment', () => {
  test('放行 uuid 与 kebab-case', () => {
    expect(sanitizeSegment('9f8c1b2a-0000-4444-8888-abcdefabcdef')).toBe(
      '9f8c1b2a-0000-4444-8888-abcdefabcdef',
    )
    expect(sanitizeSegment('sess_1')).toBe('sess_1')
  })

  test('挡掉路径穿越与分隔符', () => {
    expect(sanitizeSegment('../../etc/passwd')).toBe('')
    expect(sanitizeSegment('a/b')).toBe('')
    expect(sanitizeSegment('a\\b')).toBe('')
    expect(sanitizeSegment('')).toBe('')
  })
})

// workDir 的末段就是审计的会话键：引擎侧补丁
// （artifacts/dataagent-image/patch-session-key-header.js）从 CALLER_DIR 的最后一段
// 取值，能取到才在模型请求上带 x-staffos-session-key。这个契约横跨两个目录，
// 谁改了一边都不会有编译错误 —— 症状是「审计里所有调用都归不了位」，
// 而那要到线上排查时才发现。所以直接读补丁源码里的正则来对。
describe('workDir 末段与引擎补丁的会话键契约', () => {
  const patchSource = readFileSync(
    new URL('../../../artifacts/dataagent-image/patch-session-key-header.js', import.meta.url),
    'utf-8',
  )
  const declared = patchSource.match(/STAFFOS_SESSION_KEY_RE =\s*(\/.+\/)\r?\n/)
  const enginePattern = new RegExp(declared![1]!.slice(1, -1))

  test('单聊与调度两种会话键都能被引擎认出来', () => {
    for (const key of [
      '9f8c1b2a-0000-4444-8888-abcdefabcdef',
      'dispatch-9f8c1b2a-0000-4444-8888-abcdefabcdef',
    ]) {
      expect(sanitizeSegment(key)).toBe(key)
      expect(enginePattern.test(key)).toBe(true)
    }
  })

  test('会话键不合规时 workDir 退回根目录，引擎不会误报一个假会话', () => {
    // sanitizeSegment 返回空串 → resolveWorkDir 用 defaultWorkDir，末段是 workspace
    expect(sanitizeSegment('a/b')).toBe('')
    expect(enginePattern.test('workspace')).toBe(false)
  })
})
