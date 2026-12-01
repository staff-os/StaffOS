import { useState, useEffect, type ReactNode } from 'react'
import AgentOSApp from '@/agentos/AgentOSApp'
import LoginPage from '@/views/LoginPage'
import SetupWizard from '@/views/SetupWizard'
import ForceChangePassword from '@/views/ForceChangePassword'
import { useAuthStore } from '@/stores/auth'
import { useSystemInitStore } from '@/stores/systemInit'
import { getToken } from '@/lib/auth'
import { Loader2 } from 'lucide-react'

export default function App() {
  const path = window.location.pathname

  // Backward compat: /agentos → /
  if (path === '/agentos' || path.startsWith('/agentos/')) {
    window.location.replace('/')
    return null
  }

  // Auth routes — rendered directly without guard
  if (path === '/login') return <LoginPage />
  if (path === '/setup') return <SetupWizard />
  if (path === '/force-change-password') return <ForceChangePassword />

  // All other paths go through auth guard
  return (
    <AuthGuard>
      <AgentOSApp />
    </AuthGuard>
  )
}

function AuthGuard({ children }: { children: ReactNode }) {
  const [state, setState] = useState<'loading' | 'ready' | 'redirecting'>('loading')
  const { ensureStatus } = useSystemInitStore()
  const { fetchUser } = useAuthStore()

  useEffect(() => {
    async function check() {
      // 1. Check system init
      try {
        const status = await ensureStatus()
        if (!status.initialized) {
          window.location.href = '/setup'
          setState('redirecting')
          return
        }
      } catch {
        // If status check fails, assume initialized and let AgentOSApp handle errors
      }

      // 2. Check token
      const token = getToken()
      if (!token) {
        window.location.href = '/login'
        setState('redirecting')
        return
      }

      // 3. Fetch user info
      let user = useAuthStore.getState().user
      if (!user) {
        await fetchUser()
        user = useAuthStore.getState().user
        if (!user) {
          window.location.href = '/login'
          setState('redirecting')
          return
        }
      }

      // 4. Check must_change_password
      if (user.must_change_password) {
        window.location.href = '/force-change-password'
        setState('redirecting')
        return
      }

      setState('ready')
    }
    check()
  }, [ensureStatus, fetchUser])

  if (state !== 'ready') {
    return (
      <div className="min-h-screen flex items-center justify-center">
        <Loader2 className="w-8 h-8 animate-spin text-muted-foreground" />
      </div>
    )
  }

  return <>{children}</>
}
