// JSON fetch wrapper with JWT injection, token refresh, and i18n headers.
import { clearAuth, getRefreshToken, getToken, redirectToLogin, setTokens } from '@/lib/auth'
import { getCurrentLocale } from '@/i18n'
import { getCurrentProjectId, setCurrentProjectId } from '@/lib/projectScope'

const BASE = '/api/v1'

/** 项目作用域失效（被删除 / 被移出成员）时后端返回的 message_key。 */
const PROJECT_INACCESSIBLE = 'errors.project.not_accessible'

export class ApiError extends Error {
  status: number
  messageKey: string
  errorCode?: number
  constructor(status: number, message: string, messageKey = '', errorCode?: number) {
    super(message)
    this.status = status
    this.messageKey = messageKey
    this.errorCode = errorCode
  }
}

// ── Token refresh queue (parallel 401 dedup) ──────────────────────────────

let isRefreshing = false
let pendingQueue: Array<{
  resolve: (token: string) => void
  reject: (err: unknown) => void
}> = []

function clearTokensAndRedirect() {
  clearAuth()
  redirectToLogin()
}

async function handleTokenRefresh(): Promise<string> {
  const refreshToken = getRefreshToken()
  if (!refreshToken) {
    clearTokensAndRedirect()
    return Promise.reject(new Error('no refresh token'))
  }

  if (isRefreshing) {
    return new Promise<string>((resolve, reject) => {
      pendingQueue.push({ resolve, reject })
    })
  }

  isRefreshing = true
  try {
    const res = await fetch(`${BASE}/auth/refresh`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ refresh_token: refreshToken }),
    })
    if (!res.ok) throw new Error('refresh failed')
    const body = await res.json()
    const { access_token, refresh_token: newRefresh } = body.data

    setTokens(access_token, newRefresh)
    pendingQueue.forEach((p) => p.resolve(access_token))
    pendingQueue = []
    return access_token
  } catch (err) {
    pendingQueue.forEach((p) => p.reject(err))
    pendingQueue = []
    clearTokensAndRedirect()
    return Promise.reject(err)
  } finally {
    isRefreshing = false
  }
}

// ── Core request function ─────────────────────────────────────────────────

async function request<T>(
  method: string,
  path: string,
  body?: unknown,
  init?: RequestInit,
): Promise<T> {
  const headers = new Headers(init?.headers)
  const token = getToken()
  if (token) headers.set('Authorization', `Bearer ${token}`)
  headers.set('Accept-Language', getCurrentLocale())
  const projectId = getCurrentProjectId()
  if (projectId) headers.set('X-Project-Id', projectId)

  const isForm = body instanceof FormData
  if (body !== undefined && !isForm) headers.set('Content-Type', 'application/json')

  const doFetch = (authToken?: string): Promise<Response> => {
    if (authToken) headers.set('Authorization', `Bearer ${authToken}`)
    return fetch(`${BASE}${path}`, {
      method,
      headers,
      body: body === undefined ? undefined : isForm ? body : JSON.stringify(body),
      ...init,
    })
  }

  let res = await doFetch()

  // 401 with Authorization → try token refresh once
  if (res.status === 401 && token) {
    try {
      const newToken = await handleTokenRefresh()
      res = await doFetch(newToken)
    } catch {
      throw new ApiError(401, 'Unauthorized')
    }
  }

  // 403 with error_code 40350 → force change password
  if (res.status === 403) {
    let detail403 = ''
    let messageKey403 = ''
    let errorCode403: number | undefined
    try {
      const body403 = await res.clone().json()
      detail403 = body403?.message || ''
      messageKey403 = body403?.message_key || ''
      errorCode403 = body403?.error_code
    } catch { /* not JSON */ }
    if (errorCode403 === 40350 && window.location.pathname !== '/force-change-password') {
      window.location.href = '/force-change-password'
      throw new ApiError(403, detail403 || 'Password change required', messageKey403, errorCode403)
    }
    if (messageKey403 === PROJECT_INACCESSIBLE) setCurrentProjectId(null)
  }

  if (res.status === 401) {
    clearTokensAndRedirect()
    throw new ApiError(401, 'Unauthorized')
  }

  if (!res.ok) {
    let detail = ''
    let messageKey = ''
    let errorCode: number | undefined
    try {
      const body = await res.json()
      detail = body?.message || ''
      messageKey = body?.message_key || ''
      errorCode = body?.error_code
    } catch { /* non-JSON response */ }
    if (res.status === 403 && messageKey === PROJECT_INACCESSIBLE) setCurrentProjectId(null)
    throw new ApiError(res.status, detail || `HTTP ${res.status}`, messageKey, errorCode)
  }

  if (res.status === 204) return undefined as T
  const respBody = await res.json() as Record<string, unknown> | null
  // Backend sometimes returns HTTP 200 with error_code in the body for error
  // cases (e.g. session not found). Treat any non-null error_code as failure.
  if (respBody && typeof respBody === 'object' && respBody.error_code != null) {
    const msg = typeof respBody.message === 'string' ? respBody.message : `HTTP ${res.status}`
    const msgKey = typeof respBody.message_key === 'string' ? respBody.message_key : ''
    const errCode = typeof respBody.error_code === 'number' ? respBody.error_code : undefined
    throw new ApiError(res.status, msg, msgKey, errCode)
  }
  return respBody as T
}

// Backend envelope: { code, message, data }
export interface Envelope<T> {
  data: T
}

export const api = {
  get: <T>(path: string) => request<Envelope<T>>('GET', path),
  post: <T>(path: string, body?: unknown) => request<Envelope<T>>('POST', path, body),
  put: <T>(path: string, body?: unknown) => request<Envelope<T>>('PUT', path, body),
  patch: <T>(path: string, body?: unknown) => request<Envelope<T>>('PATCH', path, body),
  delete: <T>(path: string) => request<Envelope<T>>('DELETE', path),
  /** multipart upload (FormData body, no JSON content-type). */
  upload: <T>(path: string, form: FormData) => request<Envelope<T>>('POST', path, form),
}

/** Download a binary response (e.g. an export bundle), honoring auth + filename. */
export async function downloadFile(path: string): Promise<{ blob: Blob; filename: string }> {
  const headers = new Headers()
  const token = getToken()
  if (token) headers.set('Authorization', `Bearer ${token}`)
  headers.set('Accept-Language', getCurrentLocale())
  const projectId = getCurrentProjectId()
  if (projectId) headers.set('X-Project-Id', projectId)
  const res = await fetch(`${BASE}${path}`, { headers })
  if (res.status === 401) {
    clearTokensAndRedirect()
    throw new ApiError(401, 'Unauthorized')
  }
  if (!res.ok) throw new ApiError(res.status, `HTTP ${res.status}`)
  const cd = res.headers.get('Content-Disposition') || ''
  const m = /filename\*=UTF-8''([^;]+)/.exec(cd)
  const filename = m ? decodeURIComponent(m[1]) : 'agent.dca'
  return { blob: await res.blob(), filename }
}
