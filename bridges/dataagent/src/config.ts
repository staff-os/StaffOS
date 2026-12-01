/**
 * bridge 配置解析。
 *
 * 优先级与 qwenpaw / hermes bridge 一致：**adapters.json 里的 staffos 节优先，
 * 环境变量兜底**。DataAgent 走一实例一容器，环境变量本来就可靠，但保留这个顺序
 * 是为了让控制台改的配置能立刻生效（entrypoint 注入脚本写的就是 adapters.json）。
 */

import * as fs from 'node:fs'
import * as os from 'node:os'
import * as path from 'node:path'
import { deriveTunnelUrl } from './tunnelClient.js'

export type BridgeConfig = {
  /** tunnel WebSocket 地址，缺省由 apiUrl 推导。 */
  tunnelUrl: string
  /** 平台 REST 地址，如 `http://backend:4510/api/v1`。 */
  apiUrl: string
  instanceId: string
  token: string
  workspaceId: string
  /** DataAgent 本地服务地址，bridge 通过它建会话与收事件。 */
  serverUrl: string
  /** 新建会话的默认工作目录。 */
  defaultWorkDir: string
}

const STAFFOS_SECTION = 'staffos'

export function getConfigDir(env: NodeJS.ProcessEnv = process.env): string {
  return env.AGENT_CONFIG_DIR || path.join(os.homedir(), '.data-agent')
}

export function getAdaptersConfigPath(env: NodeJS.ProcessEnv = process.env): string {
  return path.join(getConfigDir(env), 'adapters.json')
}

/** 读 adapters.json 的 staffos 节；文件缺失或损坏时按空配置处理。 */
export function readAdapterSection(
  env: NodeJS.ProcessEnv = process.env,
): Record<string, unknown> {
  const file = getAdaptersConfigPath(env)
  let raw: string
  try {
    raw = fs.readFileSync(file, 'utf-8')
  } catch (err) {
    if ((err as NodeJS.ErrnoException)?.code !== 'ENOENT') {
      console.warn('[config] 读取 %s 失败: %s', file, err)
    }
    return {}
  }
  try {
    const parsed = JSON.parse(raw)
    const section = parsed?.[STAFFOS_SECTION]
    return section && typeof section === 'object' ? (section as Record<string, unknown>) : {}
  } catch (err) {
    console.warn('[config] %s 无法解析，按空配置处理: %s', file, err)
    return {}
  }
}

/**
 * 合成最终配置。
 *
 * 平台环境变量统一使用 STAFFOS_ 前缀。
 */
export function resolveConfig(
  env: NodeJS.ProcessEnv = process.env,
  section: Record<string, unknown> = readAdapterSection(env),
): BridgeConfig {
  const apiUrl = pick(section.apiUrl, env.STAFFOS_API_URL)
  const tunnelUrl =
    pick(section.tunnelUrl, env.STAFFOS_TUNNEL_URL) ||
    (apiUrl ? deriveTunnelUrl(apiUrl) : '')

  const serverUrl =
    pick(section.serverUrl, env.ADAPTER_SERVER_URL) ||
    `http://127.0.0.1:${env.SERVER_PORT || '3456'}`

  return {
    apiUrl: apiUrl.replace(/\/+$/, ''),
    tunnelUrl,
    instanceId: pick(section.instanceId, env.STAFFOS_INSTANCE_ID),
    token: pick(section.token, env.STAFFOS_TOKEN),
    workspaceId: pick(
      section.workspaceId,
      env.STAFFOS_WORKSPACE_ID,
    ),
    serverUrl: serverUrl.replace(/\/+$/, ''),
    defaultWorkDir:
      pick(section.defaultWorkDir, env.DATA_AGENT_DEFAULT_WORKSPACE) ||
      path.join(getConfigDir(env), 'workspace'),
  }
}

function pick(...candidates: Array<unknown>): string {
  for (const candidate of candidates) {
    if (typeof candidate === 'string' && candidate.trim()) return candidate.trim()
  }
  return ''
}
