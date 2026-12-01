import { describe, it, expect } from 'vitest'
import { rewriteAgentText, canvasDownloadRelPath } from './chat'

describe('rewriteAgentText', () => {
  it('把 [embed url title] shortcode 转成 markdown 链接', () => {
    const out = rewriteAgentText(
      '已生成：[embed url="/__openclaw__/canvas/blank-pdf.html" title="空白 PDF 下载" height="360" /]',
    )
    expect(out).toBe('已生成：[空白 PDF 下载](/__openclaw__/canvas/blank-pdf.html)')
  })

  it('无 title 时回退为「下载」', () => {
    const out = rewriteAgentText('[embed url="/__openclaw__/canvas/a.pdf" /]')
    expect(out).toBe('[下载](/__openclaw__/canvas/a.pdf)')
  })

  it('缺 url 的 shortcode 直接移除', () => {
    expect(rewriteAgentText('x [embed title="无效" /] y')).toBe('x  y')
  })

  it('不影响普通文本与普通 markdown 链接', () => {
    const t = '见 [文档](https://example.com/doc) 以及正文。'
    expect(rewriteAgentText(t)).toBe(t)
  })
})

describe('canvasDownloadRelPath', () => {
  it('从相对 canvas 链接解析沙箱路径', () => {
    expect(canvasDownloadRelPath('/__openclaw__/canvas/blank.pdf')).toBe(
      '.openclaw/canvas/blank.pdf',
    )
  })

  it('从绝对 URL 解析并忽略 query/hash', () => {
    expect(
      canvasDownloadRelPath('http://localhost:4517/__openclaw__/canvas/sub/a.pdf?x=1#y'),
    ).toBe('.openclaw/canvas/sub/a.pdf')
  })

  it('解码百分号编码的路径段', () => {
    expect(canvasDownloadRelPath('/__openclaw__/canvas/%E6%8A%A5%E5%91%8A.pdf')).toBe(
      '.openclaw/canvas/报告.pdf',
    )
  })

  it('非 canvas 链接返回 null', () => {
    expect(canvasDownloadRelPath('https://example.com/a.pdf')).toBeNull()
    expect(canvasDownloadRelPath('/api/v1/other')).toBeNull()
  })

  it('含 .. 越权段返回 null', () => {
    expect(canvasDownloadRelPath('/__openclaw__/canvas/../../etc/passwd')).toBeNull()
  })
})
