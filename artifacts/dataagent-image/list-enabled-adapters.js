#!/usr/bin/env node
/**
 * 列出该拉起哪些 IM adapter，一行一个 id，给 entrypoint 的 for 循环用。
 *
 * DataAgent 的飞书/钉钉 adapter 是各自独立的进程（`bun run feishu/index.ts`），
 * 引擎本身只写配置、不负责拉起它们。托管环境里没有桌面端替用户点「启动」，
 * 所以由 entrypoint 在起引擎之后照着 `adapters.json` 把它们拉起来。
 *
 * **`enabled` 是平台自己的约定字段**：上游的 `adapters/common/config.ts` 压根
 * 不读它，adapter 一旦被拉起就按配置连上去。所以「关掉一个渠道」的语义只能是
 * 「下次启动不再拉起它」——这个判断必须在这里做完。
 *
 * 凭证不全的渠道**不拉起**：adapter 自己会 `console.error` 然后 `process.exit(1)`
 * （见各 index.ts 开头的 Missing xxx 检查），拉起来只是在日志里刷一条失败。
 * 宁可安静地不起，也别让用户以为「起了但连不上」。
 *
 * 微信那个 adapter 连的是「微信对话开放平台」，与平台渠道注册表里的 wecom
 * （企业微信）不是一回事，暂不接（见后端 DataAgentConfigAdapter）。
 */

const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')

/** 渠道 id → 缺了就起不来的字段。照抄各 adapter index.ts 开头的检查。 */
const REQUIRED_FIELDS = {
  feishu: ['appId', 'appSecret'],
  dingtalk: ['clientId', 'clientSecret'],
}

function readConfig() {
  const configDir =
    process.env.AGENT_CONFIG_DIR || path.join(os.homedir(), '.data-agent')
  try {
    const parsed = JSON.parse(
      fs.readFileSync(path.join(configDir, 'adapters.json'), 'utf-8'),
    )
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : {}
  } catch {
    // 读不到就是没配渠道。这里不报错：绝大多数实例本来就不接 IM。
    return {}
  }
}

function main() {
  const config = readConfig()
  for (const [id, required] of Object.entries(REQUIRED_FIELDS)) {
    const section = config[id]
    if (!section || typeof section !== 'object') continue
    if (section.enabled !== true) continue

    const missing = required.filter((k) => !String(section[k] ?? '').trim())
    if (missing.length > 0) {
      console.error(`[adapters] ${id} 已启用但缺少 ${missing.join(' / ')}，不拉起`)
      continue
    }
    console.log(id)
  }
}

main()
