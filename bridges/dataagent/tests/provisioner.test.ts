import { afterEach, beforeEach, describe, expect, test } from 'bun:test'
import * as fs from 'node:fs'
import * as os from 'node:os'
import * as path from 'node:path'
import {
  buildProviderPayload,
  buildSessionProviderPayload,
  MANAGED_PROVIDER_NAME,
  resetProviderRecords,
  resolveSessionRuntime,
  sessionProviderName,
} from '../src/provisioner.js'

describe('buildProviderPayload', () => {
  test('完整意图原样归一化', () => {
    expect(
      buildProviderPayload({
        name: '团队模型',
        presetId: 'deepseek',
        baseUrl: 'https://api.deepseek.com',
        apiKey: 'sk-x',
        apiFormat: 'openai_chat',
        models: {
          main: 'deepseek-chat',
          fast: 'deepseek-lite',
          balanced: 'deepseek-chat',
          powerful: 'deepseek-r1',
        },
      }),
    ).toEqual({
      presetId: 'deepseek',
      name: '团队模型',
      apiKey: 'sk-x',
      baseUrl: 'https://api.deepseek.com',
      apiFormat: 'openai_chat',
      models: {
        main: 'deepseek-chat',
        fast: 'deepseek-lite',
        balanced: 'deepseek-chat',
        powerful: 'deepseek-r1',
      },
    })
  })

  test('未列出的 fast/balanced/powerful 回落主模型', () => {
    // balanced 在引擎侧必填且无默认值，漏了会让整条请求 400。
    const payload = buildProviderPayload({
      baseUrl: 'https://api.example.com',
      models: { main: 'gpt-x' },
    })
    expect(payload?.models).toEqual({
      main: 'gpt-x',
      fast: 'gpt-x',
      balanced: 'gpt-x',
      powerful: 'gpt-x',
    })
  })

  test('引擎不认的 presetId 收敛成 custom', () => {
    // 直接透传会让 zod 整条 400，同步静默失败。
    const payload = buildProviderPayload({
      presetId: 'openai',
      baseUrl: 'https://api.example.com',
      models: { main: 'gpt-x' },
    })
    expect(payload?.presetId).toBe('custom')
  })

  test('引擎不认的 apiFormat 收敛成 openai_chat', () => {
    const payload = buildProviderPayload({
      apiFormat: 'openai_chat_completions',
      baseUrl: 'https://api.example.com',
      models: { main: 'gpt-x' },
    })
    expect(payload?.apiFormat).toBe('openai_chat')
  })

  test('messages_compatible 被保留', () => {
    const payload = buildProviderPayload({
      apiFormat: 'messages_compatible',
      baseUrl: 'https://api.example.com',
      models: { main: 'm' },
    })
    expect(payload?.apiFormat).toBe('messages_compatible')
  })

  test('缺 baseUrl 或主模型时拒绝构造', () => {
    expect(buildProviderPayload({ models: { main: 'm' } })).toBeNull()
    expect(buildProviderPayload({ baseUrl: 'https://x' })).toBeNull()
    expect(buildProviderPayload({ baseUrl: '  ', models: { main: 'm' } })).toBeNull()
    expect(buildProviderPayload({ baseUrl: 'https://x', models: { main: '  ' } })).toBeNull()
  })

  test('缺名字时用托管名，认领逻辑才找得回自己那条', () => {
    const payload = buildProviderPayload({
      baseUrl: 'https://api.example.com',
      models: { main: 'm' },
    })
    expect(payload?.name).toBe(MANAGED_PROVIDER_NAME)
  })

  test('缺 apiKey 时给空串（schema 要求该字段存在）', () => {
    const payload = buildProviderPayload({
      baseUrl: 'https://api.example.com',
      models: { main: 'm' },
    })
    expect(payload?.apiKey).toBe('')
  })
})

describe('buildSessionProviderPayload', () => {
  const intent = {
    name: MANAGED_PROVIDER_NAME,
    apiKey: 'wp-key',
    baseUrl: 'http://proxy/deepseek/v1',
    apiFormat: 'openai_chat',
    models: { main: 'deepseek-v4-flash' },
    catalog: [
      {
        model: 'deepseek-v4-flash',
        provider: 'deepseek',
        baseUrl: 'http://proxy/deepseek/v1',
        apiFormat: 'openai_chat',
        presetId: 'custom',
      },
      {
        model: 'qwen3',
        provider: 'aliyun-bailian',
        baseUrl: 'http://proxy/aliyun-bailian/v1',
        apiFormat: 'openai_chat',
        presetId: 'custom',
      },
    ],
  }

  test('换到别的供应商的模型时 baseUrl 一起换', () => {
    // 只改模型名不改 baseUrl，请求会打到上一个供应商的路由上。
    const payload = buildSessionProviderPayload(intent, 'qwen3')
    expect(payload?.baseUrl).toBe('http://proxy/aliyun-bailian/v1')
    expect(payload?.models).toEqual({
      main: 'qwen3',
      fast: 'qwen3',
      balanced: 'qwen3',
      powerful: 'qwen3',
    })
  })

  // 一模型一条记录是会话之间互不干扰的前提：复用一条改写等于回到全局切换。
  test('非默认模型落到各自派生的记录名上', () => {
    expect(buildSessionProviderPayload(intent, 'qwen3')?.name).toBe(sessionProviderName('qwen3'))
  })

  test('主模型直接复用默认那条托管记录', () => {
    // 后端把默认记录的四个槽都填成主模型，没必要再派生一条。
    const payload = buildSessionProviderPayload(intent, 'deepseek-v4-flash')
    expect(payload?.name).toBe(MANAGED_PROVIDER_NAME)
    expect(new Set(Object.values(payload!.models))).toEqual(new Set(['deepseek-v4-flash']))
  })

  test('凭据仍取意图里的平台 Key', () => {
    expect(buildSessionProviderPayload(intent, 'qwen3')?.apiKey).toBe('wp-key')
  })

  test('不在 catalog 里的模型拒绝构造', () => {
    expect(buildSessionProviderPayload(intent, 'gpt-5')).toBeNull()
  })

  test('老意图没有 catalog 时只认它的主模型', () => {
    // 平台还没升级到写 catalog 的版本，此时除主模型外都换不了。
    const legacy = { baseUrl: 'http://proxy/deepseek/v1', models: { main: 'deepseek-v4-flash' } }
    expect(buildSessionProviderPayload(legacy, 'deepseek-v4-flash')).not.toBeNull()
    expect(buildSessionProviderPayload(legacy, 'qwen3')).toBeNull()
  })

  test('空模型名不构造', () => {
    expect(buildSessionProviderPayload(intent, '  ')).toBeNull()
  })
})

describe('resolveSessionRuntime', () => {
  const config = { serverUrl: 'http://engine:3456' } as never
  let tmpDir = ''
  let calls: string[] = []
  const realFetch = globalThis.fetch

  const intentFile = {
    name: MANAGED_PROVIDER_NAME,
    apiKey: 'wp-key',
    baseUrl: 'http://proxy/deepseek/v1',
    apiFormat: 'openai_chat',
    models: { main: 'deepseek-v4-flash' },
    catalog: [
      {
        model: 'deepseek-v4-flash',
        provider: 'deepseek',
        baseUrl: 'http://proxy/deepseek/v1',
        apiFormat: 'openai_chat',
        presetId: 'custom',
      },
      {
        model: 'qwen3',
        provider: 'aliyun-bailian',
        baseUrl: 'http://proxy/aliyun-bailian/v1',
        apiFormat: 'openai_chat',
        presetId: 'custom',
      },
    ],
  }

  beforeEach(() => {
    tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'da-provisioner-'))
    fs.mkdirSync(path.join(tmpDir, 'staffos'), { recursive: true })
    fs.writeFileSync(
      path.join(tmpDir, 'staffos', 'provider.json'),
      JSON.stringify(intentFile),
    )
    process.env.AGENT_CONFIG_DIR = tmpDir
    calls = []
    resetProviderRecords()
    globalThis.fetch = (async (url: string | URL, init?: RequestInit) => {
      const href = String(url)
      calls.push(`${init?.method ?? 'GET'} ${href}`)
      if (href.endsWith('/api/providers') && (init?.method ?? 'GET') === 'GET') {
        // 引擎里只有默认那条托管记录；派生记录要靠 POST 新建。
        return new Response(
          JSON.stringify({ providers: [{ id: 'p-1', name: MANAGED_PROVIDER_NAME }] }),
        )
      }
      if (href.endsWith('/api/providers') && init?.method === 'POST') {
        return new Response(JSON.stringify({ provider: { id: 'p-new' } }))
      }
      return new Response('{}')
    }) as typeof fetch
  })

  afterEach(() => {
    globalThis.fetch = realFetch
    delete process.env.AGENT_CONFIG_DIR
    fs.rmSync(tmpDir, { recursive: true, force: true })
  })

  test('空模型名不碰引擎', async () => {
    // 空串 = 平台没指定，沿用引擎当前设置。
    expect(await resolveSessionRuntime(config, '')).toEqual({ ok: true, runtime: null })
    expect(calls).toEqual([])
  })

  // P0-B 的核心：会话级选模型只落记录、不激活。激活是引擎全局动作，
  // 会把并发的另一条会话连同引擎自己的 Web UI、定时任务一起带走。
  test('切到 catalog 里的模型：新建记录但不激活', async () => {
    expect(await resolveSessionRuntime(config, 'qwen3')).toEqual({
      ok: true,
      runtime: { providerId: 'p-new', modelId: 'qwen3' },
    })
    expect(calls).toEqual([
      'GET http://engine:3456/api/providers',
      'POST http://engine:3456/api/providers',
    ])
  })

  test('主模型认领默认那条记录，同样不激活', async () => {
    expect(await resolveSessionRuntime(config, 'deepseek-v4-flash')).toEqual({
      ok: true,
      runtime: { providerId: 'p-1', modelId: 'deepseek-v4-flash' },
    })
    expect(calls).toEqual([
      'GET http://engine:3456/api/providers',
      'PUT http://engine:3456/api/providers/p-1',
    ])
  })

  test('同一个模型连解析两次，第二次不打引擎', async () => {
    await resolveSessionRuntime(config, 'qwen3')
    calls = []
    expect(await resolveSessionRuntime(config, 'qwen3')).toEqual({
      ok: true,
      runtime: { providerId: 'p-new', modelId: 'qwen3' },
    })
    expect(calls).toEqual([])
  })

  // 两条会话各选一个模型时，各自拿到不同的记录 id，谁也不改谁。
  test('两个模型解析出两条不同的记录', async () => {
    const a = await resolveSessionRuntime(config, 'qwen3')
    const b = await resolveSessionRuntime(config, 'deepseek-v4-flash')
    expect(a).toEqual({ ok: true, runtime: { providerId: 'p-new', modelId: 'qwen3' } })
    expect(b).toEqual({
      ok: true,
      runtime: { providerId: 'p-1', modelId: 'deepseek-v4-flash' },
    })
    expect(calls.filter((c) => c.includes('/activate'))).toEqual([])
  })

  test('模型不在清单里：给出可操作的理由，且不动引擎', async () => {
    const res = await resolveSessionRuntime(config, 'gpt-5')
    expect(res.ok).toBe(false)
    expect((res as { reason: string }).reason).toContain('gpt-5')
    expect(calls).toEqual([])
  })

  test('引擎写入失败时不记住该记录，下一轮还会重试', async () => {
    globalThis.fetch = (async (url: string | URL, init?: RequestInit) => {
      const href = String(url)
      calls.push(`${init?.method ?? 'GET'} ${href}`)
      if (href.endsWith('/api/providers') && (init?.method ?? 'GET') === 'GET') {
        return new Response(JSON.stringify({ providers: [] }))
      }
      return new Response('boom', { status: 500 })
    }) as typeof fetch

    expect((await resolveSessionRuntime(config, 'qwen3')).ok).toBe(false)
    calls = []
    await resolveSessionRuntime(config, 'qwen3')
    expect(calls.length).toBeGreaterThan(0)
  })

  test('意图文件不存在时放行，让引擎用自己的配置', async () => {
    fs.rmSync(path.join(tmpDir, 'staffos', 'provider.json'))
    expect(await resolveSessionRuntime(config, 'qwen3')).toEqual({ ok: true, runtime: null })
    expect(calls).toEqual([])
  })
})
