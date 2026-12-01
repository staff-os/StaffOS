import { create } from 'zustand'
import { api } from '@/lib/api'

export interface OAuthConnectionInfo {
  provider: string
  provider_user_id: string
}

export interface PortalUser {
  id: string
  name: string
  email: string | null
  phone: string | null
  username: string | null
  avatar_url: string | null
  is_super_admin: boolean
  has_password: boolean
  must_change_password: boolean
    current_org_id: string | null
  portal_org_role: string | null
  oauth_connections: OAuthConnectionInfo[]
}

export interface FeatureInfo {
  id: string
  name: string
  description?: string
  enabled: boolean
}

export interface SystemInfo {
  edition: 'ce' | 'ee'
  version: string
  features: FeatureInfo[]
}

const TOKEN_KEY = 'portal_token'
const REFRESH_KEY = 'portal_refresh_token'

interface AuthState {
  token: string | null
  refreshToken: string | null
  user: PortalUser | null
  systemInfo: SystemInfo | null
  setTokens: (access: string, refresh: string) => void
  setUser: (user: PortalUser | null) => void
  clearAuth: () => void
  fetchSystemInfo: () => Promise<void>
  fetchUser: () => Promise<void>
  logout: () => Promise<void>
  emailLogin: (email: string, password: string) => Promise<unknown>
  accountLogin: (account: string, password: string) => Promise<unknown>
  sendVerificationCode: (account: string) => Promise<unknown>
  verificationCodeLogin: (account: string, code: string) => Promise<unknown>
}

export const useAuthStore = create<AuthState>((set, get) => ({
  token: localStorage.getItem(TOKEN_KEY),
  refreshToken: localStorage.getItem(REFRESH_KEY),
  user: null,
  systemInfo: null,

  setTokens: (access: string, refresh: string) => {
    localStorage.setItem(TOKEN_KEY, access)
    localStorage.setItem(REFRESH_KEY, refresh)
    set({ token: access, refreshToken: refresh })
  },

  setUser: (user: PortalUser | null) => set({ user }),

  clearAuth: () => {
    localStorage.removeItem(TOKEN_KEY)
    localStorage.removeItem(REFRESH_KEY)
    set({ token: null, refreshToken: null, user: null })
  },

  fetchSystemInfo: async () => {
    try {
      const res = await api.get<SystemInfo>('/system/info')
      set({ systemInfo: res.data })
    } catch {
      set({ systemInfo: { edition: 'ce', version: '0.0.0', features: [] } })
    }
  },

  fetchUser: async () => {
    try {
      const res = await api.get<PortalUser>('/auth/me')
      set({ user: res.data })
    } catch {
      get().clearAuth()
    }
  },

  logout: async () => {
    try {
      await api.post('/auth/logout')
    } finally {
      get().clearAuth()
    }
  },

  emailLogin: async (email: string, password: string) => {
    const res = await api.post<{ access_token: string; refresh_token: string; user: PortalUser }>('/auth/login', { email, password })
    const data = res.data
    get().setTokens(data.access_token, data.refresh_token)
    set({ user: data.user })
    return data
  },

  accountLogin: async (account: string, password: string) => {
    const res = await api.post<{ access_token: string; refresh_token: string; user: PortalUser }>('/auth/account-login', { account, password })
    const data = res.data
    get().setTokens(data.access_token, data.refresh_token)
    set({ user: data.user })
    return data
  },

  sendVerificationCode: async (account: string) => {
    const res = await api.post('/auth/verification-code/send', { account })
    return res.data
  },

  verificationCodeLogin: async (account: string, code: string) => {
    const res = await api.post<{ access_token: string; refresh_token: string; user: PortalUser }>('/auth/verification-code/login', { account, code })
    const data = res.data
    get().setTokens(data.access_token, data.refresh_token)
    set({ user: data.user })
    return data
  },
}))
