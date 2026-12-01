import { create } from 'zustand'
import { api } from '@/lib/api'

export interface SystemInitStatus {
  initialized: boolean
  docker_available: boolean
}

interface SystemInitState {
  status: SystemInitStatus | null
  initialized: boolean
  ensureStatus: (force?: boolean) => Promise<SystemInitStatus>
  markInitialized: () => void
}

export const useSystemInitStore = create<SystemInitState>((set, get) => ({
  status: null,
  initialized: false,

  ensureStatus: async (force = false) => {
    if (get().status && !force) return get().status!
    try {
      const res = await api.get<SystemInitStatus>('/system/init/status')
      set({ status: res.data, initialized: res.data.initialized })
      return res.data
    } catch {
      const fallback: SystemInitStatus = { initialized: true, docker_available: false }
      set({ status: fallback, initialized: true })
      return fallback
    }
  },

  markInitialized: () => {
    set({ initialized: true })
    if (get().status) {
      set({ status: { ...get().status!, initialized: true } })
    }
  },
}))
