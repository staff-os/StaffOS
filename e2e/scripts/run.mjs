// E2E 的唯一入口：起环境 -> 等就绪 -> 种子数据 -> 跑 Playwright -> 收日志 -> 销毁环境。
//
//   npm run e2e                 全部用例（默认排除的标签见 playwright.config.ts）
//   npm run e2e:smoke           只跑 @smoke
//   npm run e2e -- --keep       跑完保留环境，便于排查（下次运行前先 down）
//   npm run e2e -- --no-build   不重新构建镜像
//   其余参数原样传给 playwright test，例如 -- tests/auth.spec.ts --headed
//
// 环境变量：E2E_WITH_ENGINE=1 同时启动共享宿主引擎；E2E_* 见 tests/support/env.ts。

import { spawnSync } from 'node:child_process'
import { appendFileSync, existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

import { seed } from './seed.mjs'

const e2eDir = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const repoRoot = resolve(e2eDir, '..')
const resultsDir = join(e2eDir, 'test-results')
const isWindows = process.platform === 'win32'

const argv = process.argv.slice(2)
const keep = argv.includes('--keep')
const noBuild = argv.includes('--no-build')
const playwrightArgs = argv.filter((a) => a !== '--keep' && a !== '--no-build')

const env = {
  ...process.env,
  E2E_BASE_URL: process.env.E2E_BASE_URL ?? 'http://localhost:4580',
  E2E_BACKEND_URL: process.env.E2E_BACKEND_URL ?? 'http://localhost:4581',
  E2E_MOCK_LLM_URL: process.env.E2E_MOCK_LLM_URL ?? 'http://localhost:4584',
  E2E_ADMIN_EMAIL: process.env.E2E_ADMIN_EMAIL ?? 'admin@example.com',
  E2E_ADMIN_PASSWORD: process.env.E2E_ADMIN_PASSWORD ?? 'e2e-admin-password',
  E2E_RUN_ID: process.env.E2E_RUN_ID ?? process.env.GITHUB_RUN_ID ?? `local${Date.now()}`,
}

const composeArgs = [
  'compose',
  '-p', 'staffos-e2e',
  '--env-file', 'e2e/e2e.env',
  '-f', 'docker-compose.yml',
  '-f', 'e2e/compose.e2e.yml',
  ...(process.env.E2E_WITH_ENGINE === '1' ? ['--profile', 'engine'] : []),
]

function compose(args, { capture = false } = {}) {
  const res = spawnSync('docker', [...composeArgs, ...args], {
    cwd: repoRoot,
    env,
    encoding: 'utf8',
    stdio: capture ? ['ignore', 'pipe', 'pipe'] : 'inherit',
    maxBuffer: 256 * 1024 * 1024,
  })
  if (res.error) throw res.error
  return res
}

async function waitFor(label, url, timeoutMs = 240_000) {
  const deadline = Date.now() + timeoutMs
  let last = ''
  while (Date.now() < deadline) {
    try {
      const res = await fetch(url)
      if (res.ok) {
        console.log(`[run] ${label} 已就绪`)
        return
      }
      last = `HTTP ${res.status}`
    } catch (err) {
      last = String(err.cause?.code ?? err)
    }
    await new Promise((r) => setTimeout(r, 2_000))
  }
  throw new Error(`${label} 在 ${timeoutMs / 1000}s 内未就绪（${url}，最后一次：${last}）`)
}

function collectLogs() {
  mkdirSync(resultsDir, { recursive: true })
  const res = compose(['logs', '--no-color', '--timestamps'], { capture: true })
  writeFileSync(join(resultsDir, 'compose.log'), `${res.stdout ?? ''}${res.stderr ?? ''}`)
  console.log(`[run] compose 日志已写入 ${join('e2e', 'test-results', 'compose.log')}`)
}

function writeSummary(exitCode) {
  const reportFile = join(resultsDir, 'results.json')
  let line = `E2E 退出码 ${exitCode}，没有生成 Playwright 报告（环境未就绪或用例未执行）`
  if (existsSync(reportFile)) {
    const { stats } = JSON.parse(readFileSync(reportFile, 'utf8'))
    line =
      `| 通过 | 失败 | 不稳定（重试后通过） | 跳过 | 耗时 |\n|---|---|---|---|---|\n` +
      `| ${stats.expected} | ${stats.unexpected} | ${stats.flaky} | ${stats.skipped} | ${Math.round(stats.duration / 1000)}s |`
  }
  console.log(line)
  if (process.env.GITHUB_STEP_SUMMARY) {
    appendFileSync(process.env.GITHUB_STEP_SUMMARY, `## E2E\n\n${line}\n`)
  }
}

let exitCode = 1
try {
  const up = compose(['up', '-d', ...(noBuild ? [] : ['--build'])])
  if (up.status !== 0) throw new Error(`docker compose up 失败（退出码 ${up.status}）`)

  await waitFor('mock-llm', `${env.E2E_MOCK_LLM_URL}/health`)
  await waitFor('后端', `${env.E2E_BACKEND_URL}/api/v1/health`)
  await waitFor('工作台', `${env.E2E_BASE_URL}/login`)

  await seed({
    backendUrl: env.E2E_BACKEND_URL,
    adminEmail: env.E2E_ADMIN_EMAIL,
    adminPassword: env.E2E_ADMIN_PASSWORD,
    readBackendLogs: async () => compose(['logs', '--no-color', 'staffos-backend'], { capture: true }).stdout ?? '',
  })

  const pw = spawnSync('npx', ['playwright', 'test', ...playwrightArgs], {
    cwd: e2eDir,
    env,
    stdio: 'inherit',
    shell: isWindows,
  })
  exitCode = pw.status ?? 1
} catch (err) {
  console.error(`[run] ${err.message ?? err}`)
  exitCode = 1
} finally {
  try {
    collectLogs()
  } catch (err) {
    console.error(`[run] 收集日志失败：${err.message ?? err}`)
  }
  writeSummary(exitCode)
  if (keep) {
    console.log('[run] --keep：环境保留，排查完用下面的命令销毁')
    console.log(`  docker ${composeArgs.join(' ')} down -v --remove-orphans`)
  } else {
    compose(['down', '-v', '--remove-orphans'])
  }
}

process.exit(exitCode)
