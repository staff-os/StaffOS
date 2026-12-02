// E2E 的连接与账号配置。默认值与 e2e/e2e.env 一致，由 scripts/run.mjs 注入环境变量。
// 账号只用于本地与 CI 的一次性环境，邮箱一律 @example.com。

export const e2eEnv = {
  baseUrl: process.env.E2E_BASE_URL ?? 'http://localhost:4580',
  backendUrl: process.env.E2E_BACKEND_URL ?? 'http://localhost:4581',
  mockLlmUrl: process.env.E2E_MOCK_LLM_URL ?? 'http://localhost:4584',
  adminEmail: process.env.E2E_ADMIN_EMAIL ?? 'admin@example.com',
  adminPassword: process.env.E2E_ADMIN_PASSWORD ?? 'e2e-admin-password',
  runId: process.env.E2E_RUN_ID ?? 'local',
}

/** 用例自建资源的名称：E2E- 前缀加运行编号，清理和排查时能一眼认出 */
export function resourceName(label: string): string {
  return `E2E-${e2eEnv.runId}-${label}`
}
