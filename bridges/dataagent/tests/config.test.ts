import { afterAll, describe, expect, test } from 'bun:test'
import * as fs from 'node:fs'
import * as os from 'node:os'
import * as path from 'node:path'
import { readAdapterSection, resolveConfig } from '../src/config.js'
import { deriveTunnelUrl } from '../src/tunnelClient.js'

/** 只传测试关心的键，其余按未设置处理。 */
function env(overrides: Record<string, string>): NodeJS.ProcessEnv {
  return overrides as NodeJS.ProcessEnv
}

// adapters.json 的 staffos 节由三方共同操作：后端 DataAgentConfigAdapter、
// 镜像 entrypoint 的 inject-staffos-adapter.js、以及这里的 readAdapterSection。
// 三方都约定节在**顶层**。RuntimeSpec 里那个 channels_section_key="adapters"
// 是没有消费点的声明性字段，别被它带偏改成读 parsed.adapters.staffos——
// 其余用例都直接传 section、绕开文件解析，那样改了照样全绿，只有这里能拦住。
describe('adapters.json 节的落盘契约', () => {
  const dirs: string[] = []

  function configDirWith(content: string): NodeJS.ProcessEnv {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'dataagent-cfg-'))
    dirs.push(dir)
    fs.writeFileSync(path.join(dir, 'adapters.json'), content, 'utf-8')
    return env({ AGENT_CONFIG_DIR: dir })
  }

  afterAll(() => {
    for (const dir of dirs) fs.rmSync(dir, { recursive: true, force: true })
  })

  test('从顶层 staffos 节读出身份，不受同级 IM adapter 干扰', () => {
    // inject 脚本产出的真实形状：staffos 与飞书等 adapter 平级。
    const section = readAdapterSection(
      configDirWith(
        JSON.stringify({
          feishu: { enabled: true, appId: 'cli_xxx' },
          staffos: {
            enabled: true,
            apiUrl: 'http://backend:4510/api/v1',
            instanceId: 'inst-1',
            token: 'tok-1',
          },
        }),
      ),
    )
    expect(section.instanceId).toBe('inst-1')
    expect(section.token).toBe('tok-1')
    expect(section.appId).toBeUndefined()
  })

  test('嵌套在 adapters 下的节读不到——层级写错必须暴露', () => {
    const section = readAdapterSection(
      configDirWith(JSON.stringify({ adapters: { staffos: { instanceId: 'inst-2' } } })),
    )
    expect(section).toEqual({})
  })

  test('文件损坏时按空配置处理，不抛异常', () => {
    expect(readAdapterSection(configDirWith('{ 这不是 JSON'))).toEqual({})
  })

  test('文件不存在时按空配置处理', () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'dataagent-cfg-'))
    dirs.push(dir)
    expect(readAdapterSection(env({ AGENT_CONFIG_DIR: dir }))).toEqual({})
  })
})

describe('deriveTunnelUrl', () => {
  test('http → ws', () => {
    expect(deriveTunnelUrl('http://backend:4510/api/v1')).toBe(
      'ws://backend:4510/api/v1/tunnel/connect',
    )
  })

  test('https → wss', () => {
    expect(deriveTunnelUrl('https://api.example.com/api/v1')).toBe(
      'wss://api.example.com/api/v1/tunnel/connect',
    )
  })

  test('尾部斜杠不会产生双斜杠', () => {
    expect(deriveTunnelUrl('http://backend:4510/api/v1//')).toBe(
      'ws://backend:4510/api/v1/tunnel/connect',
    )
  })
})

describe('resolveConfig 优先级', () => {
  test('adapters.json 的字段优先于环境变量', () => {
    const config = resolveConfig(
      env({
        STAFFOS_API_URL: 'http://env-host/api/v1',
        STAFFOS_INSTANCE_ID: 'env-instance',
        STAFFOS_TOKEN: 'env-token',
      }),
      { apiUrl: 'http://cfg-host/api/v1', instanceId: 'cfg-instance', token: 'cfg-token' },
    )
    expect(config.apiUrl).toBe('http://cfg-host/api/v1')
    expect(config.instanceId).toBe('cfg-instance')
    expect(config.token).toBe('cfg-token')
  })

  test('配置缺项时回退环境变量', () => {
    const config = resolveConfig(
      env({
        STAFFOS_API_URL: 'http://env-host/api/v1',
        STAFFOS_INSTANCE_ID: 'env-instance',
        STAFFOS_TOKEN: 'env-token',
      }),
      {},
    )
    expect(config.instanceId).toBe('env-instance')
    expect(config.token).toBe('env-token')
  })

  test('STAFFOS_* 环境变量可独立配置工作区', () => {
    const config = resolveConfig(
      env({
        STAFFOS_API_URL: 'http://platform/api/v1',
        STAFFOS_INSTANCE_ID: 'platform-instance',
        STAFFOS_TOKEN: 'platform-token',
        STAFFOS_WORKSPACE_ID: 'ws-1',
      }),
      {},
    )
    expect(config.apiUrl).toBe('http://platform/api/v1')
    expect(config.instanceId).toBe('platform-instance')
    expect(config.workspaceId).toBe('ws-1')
  })

  test('tunnelUrl 缺省由 apiUrl 推导', () => {
    const config = resolveConfig(env({ STAFFOS_API_URL: 'http://backend:4510/api/v1' }), {})
    expect(config.tunnelUrl).toBe('ws://backend:4510/api/v1/tunnel/connect')
  })

  test('显式 tunnelUrl 不被推导覆盖', () => {
    const config = resolveConfig(
      env({
        STAFFOS_API_URL: 'http://backend:4510/api/v1',
        STAFFOS_TUNNEL_URL: 'wss://edge/tunnel/connect',
      }),
      {},
    )
    expect(config.tunnelUrl).toBe('wss://edge/tunnel/connect')
  })

  test('全空时不推导出半截地址', () => {
    const config = resolveConfig(env({}), {})
    expect(config.tunnelUrl).toBe('')
    expect(config.apiUrl).toBe('')
  })

  test('serverUrl 跟随 SERVER_PORT', () => {
    expect(resolveConfig(env({ SERVER_PORT: '18791' }), {}).serverUrl).toBe(
      'http://127.0.0.1:18791',
    )
    expect(resolveConfig(env({}), {}).serverUrl).toBe('http://127.0.0.1:3456')
  })

  test('空白字符串当作未设置', () => {
    const config = resolveConfig(env({ STAFFOS_TOKEN: '   ' }), { token: '  ' })
    expect(config.token).toBe('')
  })

  test('defaultWorkDir 默认落在数据目录下的 workspace', () => {
    const config = resolveConfig(env({ AGENT_CONFIG_DIR: '/root/.data-agent' }), {})
    expect(config.defaultWorkDir.replace(/\\/g, '/')).toBe(
      '/root/.data-agent/workspace',
    )
  })
})
