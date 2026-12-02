// 种子数据：把刚起来的空环境准备到用例可用的状态，可重复执行。
// 1. 管理员：首次启动时后端生成随机初始密码并打印到日志（「密码: xxx」），且要求首登改密。
//    这里从日志读出初始密码登录，改成 E2E_ADMIN_PASSWORD；已经改过则直接用目标密码登录。
// 2. 系统初始化：未初始化时把默认模型指向 mock-llm（容器网络内地址，不带 /v1）。

const MOCK_MODEL = 'e2e-mock'

async function call(backendUrl, method, path, { body, token } = {}) {
  const res = await fetch(`${backendUrl}/api/v1${path}`, {
    method,
    headers: {
      'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const text = await res.text()
  let json
  try {
    json = JSON.parse(text)
  } catch {
    json = undefined
  }
  return { status: res.status, ok: res.ok, json, text }
}

async function login(backendUrl, email, password) {
  const res = await call(backendUrl, 'POST', '/auth/login', { body: { email, password } })
  return res.ok ? res.json.data.access_token : undefined
}

/** 从后端日志里找初始密码；日志里可能有多次启动，取最后一次 */
export function parseInitialPassword(logs) {
  const matches = [...logs.matchAll(/^.*密码:\s*(\S+)\s*$/gm)]
  return matches.length > 0 ? matches[matches.length - 1][1] : undefined
}

export async function seed({ backendUrl, adminEmail, adminPassword, readBackendLogs }) {
  let token = await login(backendUrl, adminEmail, adminPassword)
  if (!token) {
    const initial = parseInitialPassword(await readBackendLogs())
    if (!initial) {
      throw new Error('目标密码登录失败，且后端日志里找不到初始密码（「密码: ...」）')
    }
    const initialToken = await login(backendUrl, adminEmail, initial)
    if (!initialToken) throw new Error('用日志中的初始密码登录失败')
    const changed = await call(backendUrl, 'PUT', '/auth/me/password', {
      token: initialToken,
      body: { old_password: initial, new_password: adminPassword },
    })
    if (!changed.ok) throw new Error(`修改管理员密码失败：${changed.status} ${changed.text}`)
    token = await login(backendUrl, adminEmail, adminPassword)
    if (!token) throw new Error('改密后用目标密码登录失败')
    console.log('[seed] 管理员初始密码已改为 E2E 密码')
  } else {
    console.log('[seed] 管理员已是 E2E 密码')
  }

  const status = await call(backendUrl, 'GET', '/system/init/status')
  if (!status.ok) throw new Error(`读取初始化状态失败：${status.status} ${status.text}`)
  if (status.json.data.initialized) {
    console.log('[seed] 系统已初始化')
    return
  }
  const init = await call(backendUrl, 'POST', '/system/init', {
    body: {
      provider: 'openai',
      api_key: 'e2e-mock-key',
      label: 'E2E Mock',
      base_url: 'http://mock-llm:8090',
      model: MOCK_MODEL,
    },
  })
  if (!init.ok) throw new Error(`系统初始化失败：${init.status} ${init.text}`)
  console.log(`[seed] 系统已初始化，默认模型 ${MOCK_MODEL}`)
}
