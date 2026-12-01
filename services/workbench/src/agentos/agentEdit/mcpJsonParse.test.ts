import { describe, expect, it } from 'vitest'
import { parseMcpJson } from './McpTab'

describe('parseMcpJson', () => {
  it('解析 mcpServers 包裹的 stdio 配置', () => {
    const r = parseMcpJson(JSON.stringify({
      mcpServers: {
        tavily: { command: 'npx', args: ['-y', 'tavily-mcp'], env: { TAVILY_API_KEY: 'sk-x' } },
      },
    }))
    expect(r.errors).toEqual([])
    expect(r.servers).toEqual([{
      name: 'tavily',
      transport: 'stdio',
      command: 'npx',
      url: null,
      args: ['-y', 'tavily-mcp'],
      env: { TAVILY_API_KEY: 'sk-x' },
      headers: {},
    }])
  })

  it('解析裸映射并按 url 推断 http', () => {
    const r = parseMcpJson(JSON.stringify({ remote: { url: 'https://example.com/mcp' } }))
    expect(r.errors).toEqual([])
    expect(r.servers[0]).toMatchObject({ name: 'remote', transport: 'http', url: 'https://example.com/mcp', command: null })
  })

  it('归一化 streamable_http 与 sse 写法', () => {
    const r = parseMcpJson(JSON.stringify({
      mcpServers: {
        a: { type: 'streamable_http', url: 'https://a/mcp' },
        b: { transport: 'SSE', url: 'https://b/sse' },
      },
    }))
    expect(r.servers.map((s) => s.transport)).toEqual(['http', 'sse'])
  })

  it('解析带 name 的单个 server 对象', () => {
    const r = parseMcpJson(JSON.stringify({ name: 'fetch', command: 'uvx', args: ['mcp-server-fetch'] }))
    expect(r.servers).toHaveLength(1)
    expect(r.servers[0]).toMatchObject({ name: 'fetch', command: 'uvx', args: ['mcp-server-fetch'] })
  })

  it('缺少 command / url 时报错且不产出服务', () => {
    const r = parseMcpJson(JSON.stringify({ mcpServers: { bad: { type: 'stdio' }, worse: { type: 'sse' } } }))
    expect(r.servers).toEqual([])
    expect(r.errors).toEqual(['bad：stdio 缺少 command', 'worse：SSE 缺少 url'])
  })

  it('JSON 非法时给出错误', () => {
    const r = parseMcpJson('{ oops')
    expect(r.servers).toEqual([])
    expect(r.errors[0]).toMatch(/^JSON 格式错误/)
  })

  it('空文本不报错', () => {
    expect(parseMcpJson('   ')).toEqual({ servers: [], errors: [], warnings: [] })
  })

  it('保留 HTTP/SSE 的 headers', () => {
    const r = parseMcpJson(JSON.stringify({
      mcpServers: { api: { url: 'https://a/mcp', headers: { Authorization: 'Bearer x' } } },
    }))
    expect(r.warnings).toEqual([])
    expect(r.servers[0].headers).toEqual({ Authorization: 'Bearer x' })
  })

  it('stdio 的 headers 无处可用，忽略并提示', () => {
    const r = parseMcpJson(JSON.stringify({
      mcpServers: { local: { command: 'npx', headers: { Authorization: 'Bearer x' } } },
    }))
    expect(r.servers[0].headers).toEqual({})
    expect(r.warnings).toEqual(['local：stdio 不支持 headers，已忽略'])
  })

  it('disabled 字段不生效并给出提示', () => {
    const r = parseMcpJson(JSON.stringify({
      mcpServers: { api: { url: 'https://a/mcp', disabled: true } },
    }))
    expect(r.servers).toHaveLength(1)
    expect(r.warnings).toEqual(['api：disabled 字段不生效，导入后默认启用'])
  })

  it('env 值统一转为字符串', () => {
    const r = parseMcpJson(JSON.stringify({ mcpServers: { x: { command: 'npx', env: { PORT: 8080, ON: true } } } }))
    expect(r.servers[0].env).toEqual({ PORT: '8080', ON: 'true' })
  })
})
