// 旅程 1：管理员登录，看到工作台首页，刷新后仍保持登录。

import { expect, test } from './support/fixtures'
import { e2eEnv } from './support/env'

test('管理员用账号密码登录后进入工作台，刷新仍保持登录', { tag: '@smoke' }, async ({ page }) => {
  await page.goto('/login')

  await page.getByPlaceholder('邮箱、手机号或用户名').fill(e2eEnv.adminEmail)
  await page.getByPlaceholder('输入密码').fill(e2eEnv.adminPassword)
  await page.getByRole('button', { name: '登录', exact: true }).click()

  // 登录后跳到首页；种子已改过初始密码，不应进入强制改密页
  await expect(page).toHaveURL((url) => url.pathname === '/')
  await expect(page.getByRole('navigation').first()).toBeVisible()

  await page.reload()
  await expect(page).toHaveURL((url) => url.pathname === '/')
  await expect(page.getByRole('navigation').first()).toBeVisible()
})

test('密码错误时不登录，停留在登录页', { tag: '@smoke' }, async ({ page }) => {
  await page.goto('/login')

  await page.getByPlaceholder('邮箱、手机号或用户名').fill(e2eEnv.adminEmail)
  await page.getByPlaceholder('输入密码').fill(`${e2eEnv.adminPassword}-wrong`)
  await page.getByRole('button', { name: '登录', exact: true }).click()

  await expect(page).toHaveURL(/\/login$/)
  await expect(page.getByPlaceholder('输入密码')).toBeVisible()
})
