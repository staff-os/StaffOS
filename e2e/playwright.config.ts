import { defineConfig, devices } from '@playwright/test'

import { e2eEnv } from './tests/support/env'

// 服务的起停、种子数据由 scripts/run.mjs 独占，这里不配置 webServer。
// 默认排除需要外部依赖的用例和隔离中的用例；E2E_INCLUDE_TAGS 可显式选入（见 AGENTS.md）。
const excluded = ['@external-model', '@k8s', '@sso', '@quarantine'].filter(
  (tag) => !(process.env.E2E_INCLUDE_TAGS ?? '').split(',').includes(tag),
)

export default defineConfig({
  testDir: './tests',
  fullyParallel: false,
  workers: 1,
  forbidOnly: Boolean(process.env.CI),
  // CI 失败自动重试 1 次，重试后通过的记为 flaky 并写进 summary
  retries: process.env.CI ? 1 : 0,
  timeout: 60_000,
  expect: { timeout: 15_000 },
  grepInvert: excluded.length > 0 ? new RegExp(excluded.join('|')) : undefined,
  reporter: [
    ['list'],
    ['html', { open: 'never', outputFolder: 'playwright-report' }],
    ['json', { outputFile: 'test-results/results.json' }],
  ],
  use: {
    baseURL: e2eEnv.baseUrl,
    locale: 'zh-CN',
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
})
