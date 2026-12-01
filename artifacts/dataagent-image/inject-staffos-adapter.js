#!/usr/bin/env node
/**
 * 把平台下发的实例身份写进 `$AGENT_CONFIG_DIR/adapters.json` 的 `staffos` 节。
 *
 * bridge 读配置时该节优先于环境变量（见 `bridges/dataagent/src/config.ts`），
 * 这样控制台改过的配置能覆盖启动时的环境变量，与 qwenpaw 镜像里
 * `inject-staffos-channel.py` 的作用相同。
 *
 * 幂等：只覆盖 `staffos` 这一节，其它 adapter（飞书/微信/钉钉）原样保留；
 * 环境变量为空时不写空串，免得把控制台里已有的值清掉。
 */

const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')

const configDir =
  process.env.AGENT_CONFIG_DIR || path.join(os.homedir(), '.data-agent')
const configPath = path.join(configDir, 'adapters.json')

/** 环境变量 → adapters.json 字段。 */
const FIELDS = [
  ['apiUrl', 'STAFFOS_API_URL'],
  ['tunnelUrl', 'STAFFOS_TUNNEL_URL'],
  ['instanceId', 'STAFFOS_INSTANCE_ID'],
  ['token', 'STAFFOS_TOKEN'],
  ['workspaceId', 'STAFFOS_WORKSPACE_ID'],
]

function readConfig() {
  try {
    const parsed = JSON.parse(fs.readFileSync(configPath, 'utf-8'))
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : {}
  } catch (err) {
    if (err && err.code !== 'ENOENT') {
      // 损坏的配置不静默丢弃：备份一份再重建，否则用户在控制台配的飞书/微信
      // 凭证会无声消失。
      const backup = `${configPath}.corrupt.${Date.now()}`
      try {
        fs.copyFileSync(configPath, backup)
        console.warn(`[inject] adapters.json 无法解析，已备份到 ${backup}`)
      } catch {
        console.warn('[inject] adapters.json 无法解析且备份失败，将重建')
      }
    }
    return {}
  }
}

function main() {
  const config = readConfig()
  const section =
    config.staffos && typeof config.staffos === 'object' ? config.staffos : {}

  let changed = false
  for (const [key, envName] of FIELDS) {
    const value = process.env[envName]?.trim()
    if (!value) continue
    const trimmed = value.trim()
    if (section[key] === trimmed) continue
    section[key] = trimmed
    changed = true
  }

  if (section.enabled !== true) {
    section.enabled = true
    changed = true
  }

  if (!changed) {
    console.log('[inject] staffos 配置无变化')
    return
  }

  config.staffos = section
  fs.mkdirSync(configDir, { recursive: true })
  const tmp = `${configPath}.tmp.${process.pid}`
  fs.writeFileSync(tmp, `${JSON.stringify(config, null, 2)}\n`, 'utf-8')
  fs.renameSync(tmp, configPath)
  console.log(
    `[inject] staffos 配置已写入 ${configPath}（instanceId=${section.instanceId || '<未设置>'}）`,
  )
}

main()
