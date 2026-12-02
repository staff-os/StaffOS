// 用例共享的 fixture：
// - api：已登录管理员的后端接口客户端，只用于准备数据、轮询结果和清理，被测动作必须在浏览器里完成
// - cleanup：登记清理回调，用例结束后按后进先出执行；清理失败写进报告，不吞掉
// - loggedInPage：已登录的页面（通过登录接口拿 token 写入本地存储，登录流程本身由 auth.spec.ts 覆盖）

import { test as base, expect, type APIRequestContext, type Page } from '@playwright/test'

import { e2eEnv } from './env'

type Cleanup = (label: string, fn: () => Promise<void>) => void

interface Fixtures {
  api: APIRequestContext
  cleanup: Cleanup
  loggedInPage: Page
}

interface LoginData {
  access_token: string
  refresh_token: string
}

async function login(request: APIRequestContext): Promise<LoginData> {
  const res = await request.post(`${e2eEnv.backendUrl}/api/v1/auth/login`, {
    data: { email: e2eEnv.adminEmail, password: e2eEnv.adminPassword },
  })
  expect(res.ok(), `管理员登录失败：${res.status()} ${await res.text()}`).toBeTruthy()
  return (await res.json()).data as LoginData
}

export const test = base.extend<Fixtures>({
  api: async ({ playwright }, use) => {
    const anonymous = await playwright.request.newContext()
    const { access_token } = await login(anonymous)
    await anonymous.dispose()
    const api = await playwright.request.newContext({
      baseURL: `${e2eEnv.backendUrl}/api/v1/`,
      extraHTTPHeaders: { Authorization: `Bearer ${access_token}` },
    })
    await use(api)
    await api.dispose()
  },

  cleanup: async ({}, use, testInfo) => {
    const steps: { label: string; fn: () => Promise<void> }[] = []
    await use((label, fn) => {
      steps.push({ label, fn })
    })
    const failures: string[] = []
    for (const step of steps.reverse()) {
      try {
        await step.fn()
      } catch (err) {
        failures.push(`${step.label}: ${String(err)}`)
      }
    }
    if (failures.length > 0) {
      testInfo.annotations.push({ type: 'cleanup-failed', description: failures.join('\n') })
      throw new Error(`清理失败：\n${failures.join('\n')}`)
    }
  },

  loggedInPage: async ({ page, request }, use) => {
    const tokens = await login(request)
    // 与工作台 src/lib/auth.ts 使用的本地存储键保持一致
    await page.addInitScript(({ access, refresh }) => {
      window.localStorage.setItem('portal_token', access)
      window.localStorage.setItem('portal_refresh_token', refresh)
    }, { access: tokens.access_token, refresh: tokens.refresh_token })
    await use(page)
  },
})

export { expect }
