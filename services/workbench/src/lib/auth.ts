// Auth helpers. The workbench shares localStorage token keys with the legacy
// portal, so existing sessions survive the migration transparently.

const TOKEN_KEY = 'portal_token'
const REFRESH_KEY = 'portal_refresh_token'

export function getToken(): string | null {
  return localStorage.getItem(TOKEN_KEY)
}

export function getRefreshToken(): string | null {
  return localStorage.getItem(REFRESH_KEY)
}

export function setTokens(access: string, refresh: string): void {
  localStorage.setItem(TOKEN_KEY, access)
  localStorage.setItem(REFRESH_KEY, refresh)
}

export function clearAuth(): void {
  localStorage.removeItem(TOKEN_KEY)
  localStorage.removeItem(REFRESH_KEY)
}

/** Send the user to the login page. */
export function redirectToLogin(): void {
  if (window.location.pathname !== '/login') {
    window.location.href = '/login'
  }
}

/**
 * Dev-only convenience: cross-port localStorage is origin-scoped, so when the
 * React dev server (:4519) runs separately from the backend it cannot read a
 * shared token. Passing `?token=<jwt>` (optionally `&refresh=<jwt>`) seeds it
 * once, then the param is stripped from the URL. No-op in production builds.
 */
export function bootstrapDevToken(): void {
  if (!import.meta.env.DEV) return
  const params = new URLSearchParams(window.location.search)
  const token = params.get('token')
  if (!token) return
  localStorage.setItem(TOKEN_KEY, token)
  const refresh = params.get('refresh')
  if (refresh) localStorage.setItem(REFRESH_KEY, refresh)
  params.delete('token')
  params.delete('refresh')
  const qs = params.toString()
  const clean = window.location.pathname + (qs ? `?${qs}` : '') + window.location.hash
  window.history.replaceState({}, '', clean)
}
