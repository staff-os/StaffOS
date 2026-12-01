/**
 * 引擎就绪探测 + 平台模型配置落地。
 *
 * DataAgent 的 provider 凭证走加密存储（`provider-credentials`），
 * 平台从数据卷直接写文件是拿不进去的——三个既有引擎那套「后端写配置文件」
 * 在这里走不通。所以平台只写一份明文意图（`staffos/provider.json`），
 * 由 bridge 在容器内调 DataAgent 自己的 `/api/providers` 落地，
 * 凭证仍由引擎按自己的方式加密保管。
 *
 * 这份意图文件带着上游的 apiKey，平台侧因此把它当密钥文件对待：**以 0600 写入，
 * 且不进备份包**（后端 `RuntimeSpec.secret_files`）。所以恢复一个备份之后这个文件
 * 是不存在的，由平台在解压后重新下发——bridge 这边只管读，读不到就当平台还没配模型。
 *
 * 落地分两类：启动时把默认那条记录**激活**（引擎的 Web UI、定时任务、没带模型的
 * 会话都吃 active provider）；会话选了别的模型时另建一条记录但**不激活**，把它的 id
 * 交给 `runtimeConfig.ts` 走 `set_runtime_config`，这样两条会话各用各的模型互不干扰。
 */

import * as fs from 'node:fs'
import * as path from 'node:path'
import { getConfigDir, type BridgeConfig } from './config.js'

/** 平台写入的模型配置意图文件，相对 `AGENT_CONFIG_DIR`。 */
export const PROVIDER_INTENT_REL = path.join('staffos', 'provider.json')

/**
 * 平台托管 provider 的固定显示名。
 *
 * DataAgent 的 provider id 由服务端生成、外部指定不了（`CreateProviderSchema`
 * 无 id 字段），所以认领已有记录只能靠这个名字——重复同步据此走更新而不是
 * 又建一条，避免每次重启都在列表里堆一份。
 *
 * **跨语言契约**：与后端 `llm_config_service.DATAAGENT_MANAGED_PROVIDER_NAME`
 * 必须一致，改一侧就要改另一侧。
 */
export const MANAGED_PROVIDER_NAME = 'StaffOS 平台模型'

const READY_TIMEOUT_MS = 180_000
const READY_POLL_INTERVAL_MS = 2_000
const REQUEST_TIMEOUT_MS = 30_000

/** DataAgent 支持的 preset（`provider-runtime/providerAvailability.ts`）。 */
const SUPPORTED_PRESET_IDS = new Set(['deepseek', 'zhipuglm', 'kimi', 'minimax', 'custom'])

/** DataAgent 支持的 API 形态（`server/types/provider.ts` 的 ApiFormatSchema）。 */
const SUPPORTED_API_FORMATS = new Set(['messages_compatible', 'openai_chat'])

/** catalog 里的一条：一个模型名对应的上游端点。 */
export type CatalogEntry = {
  model?: string
  provider?: string
  baseUrl?: string
  apiFormat?: string
  presetId?: string
}

/** 平台写下来的 provider 意图。 */
export type ProviderIntent = {
  name?: string
  presetId?: string
  baseUrl?: string
  apiKey?: string
  apiFormat?: string
  models?: { main?: string; fast?: string; balanced?: string; powerful?: string }
  /**
   * 组织级全部可用模型 →「模型名 ⇒ 端点」的全表，供会话级换模型时查。
   *
   * 光有模型名换不出来：不同供应商在 LLM Proxy 上是不同的路由，apiFormat 也可能
   * 不同——这也是为什么会话级换模型必须一模型一条 provider 记录，而不能复用一条改写。
   * 老版本平台写的意图没有这个字段，此时只有 `models.main` 那一个模型可用。
   */
  catalog?: CatalogEntry[]
}

/** 归一化后可直接 POST/PUT 给 DataAgent 的请求体。 */
export type ProviderPayload = {
  presetId: string
  name: string
  apiKey: string
  baseUrl: string
  apiFormat: string
  models: { main: string; fast: string; balanced: string; powerful: string }
}

/**
 * 轮询 `/health/ready` 等引擎就绪。
 *
 * 用 `/health/ready` 而不是 `/api/status`：前者由 `RuntimeHealthController` 在
 * 鉴权中间件之前处理（`src/server/index.ts`），开了产品鉴权也照样免票；
 * `/api/status` 不在 `PUBLIC_AUTH_ROUTES` 里，会 401。
 */
export async function waitForServerReady(
  serverUrl: string,
  timeoutMs = READY_TIMEOUT_MS,
): Promise<boolean> {
  const deadline = Date.now() + timeoutMs
  let lastLog = 0
  while (Date.now() < deadline) {
    try {
      const res = await fetch(`${serverUrl}/health/ready`, {
        signal: AbortSignal.timeout(5_000),
      })
      if (res.ok) return true
    } catch {
      /* 引擎还没起来，继续等 */
    }
    if (Date.now() - lastLog > 15_000) {
      lastLog = Date.now()
      console.log('[provision] 等待 DataAgent 就绪…')
    }
    await sleep(READY_POLL_INTERVAL_MS)
  }
  return false
}

/** 读平台写下的模型配置意图；文件不存在表示平台还没配模型。 */
export function readProviderIntent(
  env: NodeJS.ProcessEnv = process.env,
): ProviderIntent | null {
  const file = path.join(getConfigDir(env), PROVIDER_INTENT_REL)
  let raw: string
  try {
    raw = fs.readFileSync(file, 'utf-8')
  } catch (err) {
    if ((err as NodeJS.ErrnoException)?.code !== 'ENOENT') {
      console.warn('[provision] 读取 %s 失败: %s', file, err)
    }
    return null
  }
  try {
    const parsed = JSON.parse(raw)
    return parsed && typeof parsed === 'object' ? (parsed as ProviderIntent) : null
  } catch (err) {
    console.warn('[provision] %s 无法解析: %s', file, err)
    return null
  }
}

/**
 * 把平台意图归一化成 DataAgent 的请求体；必填项缺失时返回 null。
 *
 * 枚举值一律收敛到引擎认得的取值，否则 zod 会整条 400，同步静默失败。
 */
export function buildProviderPayload(intent: ProviderIntent): ProviderPayload | null {
  const baseUrl = intent.baseUrl?.trim()
  const main = intent.models?.main?.trim()
  if (!baseUrl || !main) return null

  const presetId = intent.presetId?.trim()
  const apiFormat = intent.apiFormat?.trim()
  return {
    presetId: presetId && SUPPORTED_PRESET_IDS.has(presetId) ? presetId : 'custom',
    name: intent.name?.trim() || MANAGED_PROVIDER_NAME,
    apiKey: intent.apiKey ?? '',
    baseUrl,
    apiFormat:
      apiFormat && SUPPORTED_API_FORMATS.has(apiFormat) ? apiFormat : 'openai_chat',
    models: {
      main,
      fast: intent.models?.fast?.trim() || main,
      // balanced 在引擎的 ModelMappingSchema 里是必填且无默认值，漏了整条 400
      // （"expected string, received undefined"），同步会静默失败。
      balanced: intent.models?.balanced?.trim() || main,
      powerful: intent.models?.powerful?.trim() || main,
    },
  }
}

/**
 * 把平台的模型配置落到 DataAgent 并激活。
 *
 * 幂等：按显示名认领已有记录走更新，认不到才新建。
 *
 * 这里手写 fetch 而不用 `adapters/common/http-client.ts` 的 `AdapterHttpClient`
 * ——它确实内置了 `listProviders()` / `activateProvider()`，但**没有** create /
 * update，接进来会变成一半走封装一半手写；而且它是值导入，一旦引用，本模块就跟
 * channel.ts 一样离开容器就 import 不动，纯函数测试全跑不了。手写这套的鉴权头
 * 与它同源（`X-Data-Agent-Adapter-Token` + `DATA_AGENT_ADAPTER_AUTH_TOKEN`）。
 */
export async function syncProviderFromPlatform(config: BridgeConfig): Promise<boolean> {
  const intent = readProviderIntent()
  if (!intent) {
    console.log('[provision] 平台未下发模型配置，沿用引擎自身设置')
    return false
  }
  const payload = buildProviderPayload(intent)
  if (!payload) {
    console.warn('[provision] 模型配置缺少 baseUrl 或主模型，跳过')
    return false
  }

  return applyProviderPayload(config.serverUrl, payload)
}

// ── 会话级换模型 ────────────────────────────────────────────

/**
 * 一条会话本轮要用的运行时配置，直接对应 DataAgent WS 的 `set_runtime_config`。
 *
 * `providerId` 选中一条已保存的 provider 记录（决定 baseUrl / 凭据 / apiFormat），
 * `modelId` 覆盖该记录的主模型。两者都由引擎在启动会话 CLI 时消费
 * （`conversationService` 按 providerId 取运行时配置，再用 `options.model` 换掉
 * `models.main`），**不改引擎的 active provider**——这正是会话之间互不干扰的前提。
 */
export type SessionRuntime = {
  providerId: string
  modelId: string
}

export type SessionRuntimeResult =
  /** `runtime` 为 null 表示平台没指定，沿用引擎自身设置。 */
  | { ok: true; runtime: SessionRuntime | null }
  | { ok: false; reason: string }

/**
 * provider 记录名 → 引擎生成的 id，外加落地时的 payload 指纹。
 *
 * 记录是进程外状态，这份缓存只在 bridge 是唯一写入方时才准；bridge 确实是
 * （平台改配置要重启容器）。指纹用来判断意图变没变：变了就重新落地，没变就
 * 省掉一次 GET + PUT。
 */
const providerRecords = new Map<string, { id: string; signature: string }>()

/** 仅供测试：清掉 provider 记录缓存。 */
export function resetProviderRecords(): void {
  providerRecords.clear()
}

/**
 * 非默认模型各自独占一条 provider 记录的命名。
 *
 * 为什么一模型一条记录，而不是复用一条按需改写：改写是**引擎全局**的，两条会话
 * 各选一个模型时会互相把对方的端点覆盖掉。一模型一条之后，会话级只需要按 id 选中
 * 已有记录，谁也不动谁。记录数上界是组织可用模型数，且只为真正用过的模型建。
 *
 * 模型名在平台下发的 catalog 里是全局去重的（后端 `_build_dataagent_provider_intent`
 * 的 `seen_models`），所以单靠模型名就能唯一命名。这些派生名字只有 bridge 自己认领，
 * 不像 `MANAGED_PROVIDER_NAME` 那样是跨语言契约。
 */
export function sessionProviderName(model: string): string {
  return `${MANAGED_PROVIDER_NAME} · ${model}`
}

/** 在 catalog 里按模型名找端点。 */
export function resolveCatalogEntry(
  intent: ProviderIntent,
  model: string,
): CatalogEntry | null {
  const wanted = model.trim()
  if (!wanted) return null
  for (const entry of intent.catalog ?? []) {
    if (entry?.model?.trim() === wanted) return entry
  }
  return null
}

/**
 * 造出「承载 `model` 的那条 provider 记录」的请求体；该模型不可用时返回 null。
 *
 * 平台下发的主模型直接复用默认那条托管记录（后端把它的四个槽都填成同一个模型，
 * 与这里的口径一致），其余模型各自派生一条。
 *
 * 四个模型槽都填同一个：引擎会按任务复杂度在 main/fast/balanced/powerful 之间自己挑，
 * 只填 main 的话子智能体那类调用仍会落到别的模型上。
 */
export function buildSessionProviderPayload(
  intent: ProviderIntent,
  model: string,
): ProviderPayload | null {
  const wanted = model.trim()
  if (!wanted) return null

  // 默认那条记录的四个槽本来就都是主模型，直接复用，不必再派生一条。
  if (intent.models?.main?.trim() === wanted) return buildProviderPayload(intent)

  const entry = resolveCatalogEntry(intent, wanted)
  if (!entry) return null
  return buildProviderPayload({
    name: sessionProviderName(wanted),
    presetId: entry.presetId,
    baseUrl: entry.baseUrl,
    apiKey: intent.apiKey,
    apiFormat: entry.apiFormat,
    models: { main: wanted, fast: wanted, balanced: wanted, powerful: wanted },
  })
}

/**
 * 解析出本轮会话要用的 `{providerId, modelId}`，必要时先把承载它的 provider 记录落地。
 *
 * 与旧做法（改写唯一一条托管记录再 activate）的两点区别：
 *
 * 1. **不 activate**。active provider 是引擎全局状态，改它会波及别的会话，也波及
 *    引擎自己的 Web UI 与定时任务
 * 2. **改配置真的会生效**。已经在跑的 CLI 会话在启动那一刻就把模型定死了，
 *    `ensureCliSessionStarted` 见到会话还在就直接复用；只有 `set_runtime_config`
 *    会重启 CLI。旧做法在第二轮起换模型是静默无效的
 */
export async function resolveSessionRuntime(
  config: BridgeConfig,
  model: string,
): Promise<SessionRuntimeResult> {
  const wanted = model.trim()
  // 空串 = 平台没指定，沿用引擎当前设置（与 approvalLevel 同语义）。
  if (!wanted) return { ok: true, runtime: null }

  return enqueueSwitch(async () => {
    // 每轮重读：管理员在平台改了可用模型，重启前这里也能看到新表。
    const intent = readProviderIntent()
    if (!intent) {
      console.log('[provision] 平台未下发模型配置，忽略会话模型 %s', wanted)
      return { ok: true, runtime: null }
    }

    const payload = buildSessionProviderPayload(intent, wanted)
    if (!payload) {
      return {
        ok: false,
        reason: `模型 ${wanted} 已不在团队可用清单中，请在输入框重新选择一个模型`,
      }
    }

    const providerId = await ensureProviderRecord(config.serverUrl, payload)
    if (!providerId) {
      return { ok: false, reason: `切换到模型 ${wanted} 失败，请稍后重试` }
    }
    return { ok: true, runtime: { providerId, modelId: wanted } }
  })
}

/** 串行化记录落地：并发的两轮同时认领同一条记录会各建一条。 */
let switchChain: Promise<unknown> = Promise.resolve()

function enqueueSwitch<T>(fn: () => Promise<T>): Promise<T> {
  const next = switchChain.then(fn, fn)
  switchChain = next.catch(() => undefined)
  return next
}

// ── 辅助函数 ────────────────────────────────────────────────

/**
 * 把一份 payload 落到 DataAgent，返回记录 id：认领已有记录走更新，认不到才新建。
 *
 * **不激活**。激活是引擎全局动作，只有启动时那条默认记录需要
 * （见 `applyProviderPayload`）；会话级选模型靠把 id 交给 `set_runtime_config`。
 *
 * payload 没变就直接吃缓存，省掉一次 GET + PUT——同一个模型连着聊很多轮是常态。
 */
async function ensureProviderRecord(
  base: string,
  payload: ProviderPayload,
): Promise<string | null> {
  const signature = JSON.stringify(payload)
  const cached = providerRecords.get(payload.name)
  if (cached && cached.signature === signature) return cached.id

  const existingId = await findManagedProviderId(base, payload.name)

  let providerId = existingId
  if (providerId) {
    const updated = await request(`${base}/api/providers/${encodeURIComponent(providerId)}`, {
      method: 'PUT',
      body: payload,
    })
    if (!updated.ok) {
      console.error('[provision] 更新 provider 失败: %d %s', updated.status, updated.text)
      return null
    }
  } else {
    const created = await request(`${base}/api/providers`, { method: 'POST', body: payload })
    if (!created.ok) {
      console.error('[provision] 创建 provider 失败: %d %s', created.status, created.text)
      return null
    }
    providerId = parseProviderId(created.text)
    if (!providerId) {
      console.error('[provision] 创建成功但响应里没有 provider id: %s', created.text.slice(0, 200))
      return null
    }
  }

  providerRecords.set(payload.name, { id: providerId, signature })
  console.log('[provision] provider 记录已落地: id=%s name=%s', providerId, payload.name)
  return providerId
}

/**
 * 落地并**激活**：只用于启动时那条默认记录。
 *
 * 引擎自身的 Web UI、定时任务、以及没带模型的会话都吃 active provider，所以它必须有。
 */
async function applyProviderPayload(base: string, payload: ProviderPayload): Promise<boolean> {
  const providerId = await ensureProviderRecord(base, payload)
  if (!providerId) return false

  const activated = await request(
    `${base}/api/providers/${encodeURIComponent(providerId)}/activate`,
    { method: 'POST' },
  )
  if (!activated.ok) {
    console.error('[provision] 激活 provider 失败: %d %s', activated.status, activated.text)
    return false
  }

  console.log('[provision] 默认模型已激活: id=%s model=%s', providerId, payload.models.main)
  return true
}

async function findManagedProviderId(base: string, name: string): Promise<string | null> {
  const res = await request(`${base}/api/providers`, { method: 'GET' })
  if (!res.ok) return null
  try {
    const parsed = JSON.parse(res.text) as { providers?: Array<Record<string, unknown>> }
    for (const provider of parsed.providers ?? []) {
      if (provider?.name === name && typeof provider.id === 'string') return provider.id
    }
  } catch {
    /* 列表读不出来就当没有，退化成新建 */
  }
  return null
}

function parseProviderId(body: string): string | null {
  try {
    const parsed = JSON.parse(body) as { provider?: { id?: unknown } }
    const id = parsed.provider?.id
    return typeof id === 'string' && id ? id : null
  } catch {
    return null
  }
}

type RequestResult = { ok: boolean; status: number; text: string }

async function request(
  url: string,
  init: { method: string; body?: unknown },
): Promise<RequestResult> {
  const headers: Record<string, string> = {}
  // adapter token 让 bridge 免过产品鉴权，与 WsBridge / AdapterHttpClient 同一套。
  const adapterToken = process.env.DATA_AGENT_ADAPTER_AUTH_TOKEN?.trim()
  if (adapterToken) headers['X-Data-Agent-Adapter-Token'] = adapterToken
  if (init.body !== undefined) headers['Content-Type'] = 'application/json'

  try {
    const res = await fetch(url, {
      method: init.method,
      headers,
      ...(init.body === undefined ? {} : { body: JSON.stringify(init.body) }),
      signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
    })
    return { ok: res.ok, status: res.status, text: await res.text().catch(() => '') }
  } catch (err) {
    return { ok: false, status: 0, text: err instanceof Error ? err.message : String(err) }
  }
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}
