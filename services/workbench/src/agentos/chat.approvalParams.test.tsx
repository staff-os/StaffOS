// 授权卡片参数区：按字段语义拆开摆，解析不了才退回原始 JSON 文本。
import { describe, expect, it } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { ApprovalParams, parseParams } from './chat.approvalParams'

describe('parseParams', () => {
  it('优先用结构化 params', () => {
    expect(parseParams({ command: 'ls' }, '{"command":"忽略我"}')).toEqual([
      { key: 'command', value: 'ls' },
    ])
  })

  it('没有 params 时退回解析 params_text', () => {
    expect(parseParams(null, '{"file_path":"/tmp/a"}')).toEqual([
      { key: 'file_path', value: '/tmp/a' },
    ])
  })

  // bridge 侧把 params_text 截到 2000 字符，截断后就不是合法 JSON 了。
  it('截断过的 JSON 解析不出来时返回 null', () => {
    expect(parseParams(null, '{"command":"ls -la /roo…(truncated)')).toBeNull()
  })

  it('非对象与空对象一律返回 null', () => {
    expect(parseParams(null, '[1,2]')).toBeNull()
    expect(parseParams(null, '"text"')).toBeNull()
    expect(parseParams(null, '{}')).toBeNull()
    expect(parseParams(null, null)).toBeNull()
  })
})

describe('ApprovalParams', () => {
  it('命令与路径按语义单独成块，其余走 key-value', () => {
    render(
      <ApprovalParams
        params={{ command: 'rm -rf /tmp/x', file_path: '/root/a.md', timeout: 30 }}
        paramsText={null}
      />,
    )
    expect(screen.getByText('rm -rf /tmp/x')).toBeTruthy()
    expect(screen.getByText('/root/a.md')).toBeTruthy()
    // 标量字段带上字段名，命令和路径不带——它们自己就说明了是什么
    expect(screen.getByText('timeout')).toBeTruthy()
    expect(screen.queryByText('command')).toBeNull()
  })

  it('长值默认收起，点展开看全文', () => {
    const long = Array.from({ length: 12 }, (_, i) => `line-${i}`).join('\n')
    render(<ApprovalParams params={{ content: long }} paramsText={null} />)

    expect(screen.queryByText(/line-11/)).toBeNull()
    fireEvent.click(screen.getByText('展开'))
    expect(screen.getByText(/line-11/)).toBeTruthy()
  })

  it('对象值展开成缩进 JSON', () => {
    render(<ApprovalParams params={{ filter: { level: 'high' } }} paramsText={null} />)
    expect(document.body.textContent).toContain('"level": "high"')
  })

  // 解析不了也不能什么都不显示：原始文本至少还能读。
  it('解析失败时原样显示 params_text', () => {
    render(<ApprovalParams params={null} paramsText={'{"command":"ls -la…(truncated)'} />)
    expect(screen.getByText(/ls -la…\(truncated\)/)).toBeTruthy()
  })
})
