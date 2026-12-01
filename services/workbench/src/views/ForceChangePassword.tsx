import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useAuthStore } from '@/stores/auth'
import { api } from '@/lib/api'
import { resolveApiErrorMessage } from '@/i18n/error'
import { clearUiState } from '@/agentos/uiState'
import { Lock } from 'lucide-react'

export default function ForceChangePassword() {
  const { t } = useTranslation()
  const { fetchUser } = useAuthStore()

  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState('')

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault()
    setError('')

    if (newPassword.length < 6) {
      setError(t('forceChangePassword.passwordTooShort'))
      return
    }
    if (newPassword !== confirmPassword) {
      setError(t('forceChangePassword.passwordMismatch'))
      return
    }

    setSubmitting(true)
    try {
      await api.put('/auth/me/password', {
        old_password: null,
        new_password: newPassword,
      })
      await fetchUser()
      clearUiState()
      window.location.href = '/'
    } catch (err: unknown) {
      setError(resolveApiErrorMessage(err, t('forceChangePassword.failed')))
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div className="min-h-screen flex items-center justify-center bg-zinc-950 px-4">
      <div className="w-full max-w-sm space-y-6">
        <div className="text-center space-y-2">
          <div className="mx-auto w-12 h-12 rounded-full bg-zinc-800 flex items-center justify-center">
            <Lock className="w-6 h-6 text-zinc-400" />
          </div>
          <h1 className="text-xl font-semibold text-white">{t('forceChangePassword.title')}</h1>
          <p className="text-sm text-zinc-400">{t('forceChangePassword.description')}</p>
        </div>

        <form className="space-y-4" onSubmit={handleSubmit}>
          <div className="space-y-1.5">
            <label className="block text-sm text-zinc-300">{t('forceChangePassword.newPassword')}</label>
            <input
              type="password"
              value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
              placeholder={t('forceChangePassword.newPasswordPlaceholder')}
              autoComplete="new-password"
              className="w-full rounded-lg bg-zinc-900 border border-zinc-800 px-3 py-2 text-white placeholder-zinc-500 focus:outline-none focus:ring-1 focus:ring-zinc-600"
            />
          </div>

          <div className="space-y-1.5">
            <label className="block text-sm text-zinc-300">{t('forceChangePassword.confirmPassword')}</label>
            <input
              type="password"
              value={confirmPassword}
              onChange={(e) => setConfirmPassword(e.target.value)}
              placeholder={t('forceChangePassword.confirmPasswordPlaceholder')}
              autoComplete="new-password"
              className="w-full rounded-lg bg-zinc-900 border border-zinc-800 px-3 py-2 text-white placeholder-zinc-500 focus:outline-none focus:ring-1 focus:ring-zinc-600"
            />
          </div>

          {error && <p className="text-sm text-red-400">{error}</p>}

          <button
            type="submit"
            disabled={submitting}
            className="w-full rounded-lg bg-white text-black py-2 text-sm font-medium hover:bg-zinc-200 disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
          >
            {submitting ? t('forceChangePassword.submitting') : t('forceChangePassword.submit')}
          </button>
        </form>
      </div>
    </div>
  )
}
