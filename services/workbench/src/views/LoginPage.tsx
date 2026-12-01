import { useState, useEffect, useMemo } from 'react'
import { useTranslation } from 'react-i18next'
import { useAuthStore } from '@/stores/auth'
import { resolveApiErrorMessage } from '@/i18n/error'
import { clearUiState } from '@/agentos/uiState'
import LocaleSelect from '@/components/shared/LocaleSelect'
import { Loader2, Building2, BrainCircuit, Rocket, Target, KeyRound, MessageSquareCode, Eye, EyeOff, Sparkles } from 'lucide-react'
import '@/styles/auth.css'

const THEMES = [
  { icon: Building2, key: 'workspace' },
  { icon: BrainCircuit, key: 'aiEmployee' },
  { icon: Target, key: 'aiOkr' },
  { icon: Rocket, key: 'sharedKnowledge' },
]

function isEmailInput(value: string) {
  return /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(value.trim())
}

export default function LoginPage() {
  const { t } = useTranslation()
  const { accountLogin, sendVerificationCode, verificationCodeLogin } = useAuthStore()

  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [activeTab, setActiveTab] = useState<'account' | 'code'>('account')

  const [accountForm, setAccountForm] = useState({ account: '', password: '' })
  const [showPassword, setShowPassword] = useState(false)

  const [codeForm, setCodeForm] = useState({ account: '', code: '' })
  const [codeSending, setCodeSending] = useState(false)
  const [codeCountdown, setCodeCountdown] = useState(0)

  useEffect(() => {
    if (codeCountdown <= 0) return
    const timer = setInterval(() => setCodeCountdown((c) => c - 1), 1000)
    return () => clearInterval(timer)
  }, [codeCountdown])

  useEffect(() => { setError('') }, [activeTab])

  const canSubmitAccount = useMemo(() =>
    accountForm.account && accountForm.password,
  [accountForm])

  const canSubmitCode = useMemo(() =>
    isEmailInput(codeForm.account) && codeForm.code.length >= 4,
  [codeForm])

  async function handleAccountSubmit(e: React.FormEvent) {
    e.preventDefault()
    if (!canSubmitAccount || loading) return
    setLoading(true)
    try {
      await accountLogin(accountForm.account, accountForm.password)
      clearUiState()
      window.location.href = '/'
    } catch (err: unknown) {
      setError(resolveApiErrorMessage(err, t('auth.loginFailed')))
    } finally {
      setLoading(false)
    }
  }

  async function handleSendCode() {
    if (!codeForm.account || codeSending || codeCountdown > 0) return
    if (!isEmailInput(codeForm.account)) {
      setError(t('auth.codeEmailOnly'))
      return
    }
    setCodeSending(true)
    try {
      await sendVerificationCode(codeForm.account)
      setCodeCountdown(60)
    } catch (err: unknown) {
      setError(resolveApiErrorMessage(err, t('auth.sendFailed')))
    } finally {
      setCodeSending(false)
    }
  }

  async function handleCodeSubmit(e: React.FormEvent) {
    e.preventDefault()
    if (!canSubmitCode || loading) return
    if (!isEmailInput(codeForm.account)) {
      setError(t('auth.codeEmailOnly'))
      return
    }
    setLoading(true)
    try {
      await verificationCodeLogin(codeForm.account, codeForm.code)
      clearUiState()
      window.location.href = '/'
    } catch (err: unknown) {
      setError(resolveApiErrorMessage(err, t('auth.loginFailed')))
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="min-h-screen flex">
      {/* Left brand area */}
      <div className="hidden lg:flex lg:w-[55%] relative overflow-hidden">
        <div className="absolute inset-0 bg-gradient-to-br from-[#006C4D]/5 via-transparent to-[#00BA88]/10" />

        {/* Background decorations */}
        <div className="absolute inset-0">
          <div className="absolute inset-0 brand-grid opacity-[0.03]" />
          <div className="particle p1" /><div className="particle p2" />
          <div className="particle p3" /><div className="particle p4" />
          <div className="particle p5" /><div className="particle p6" />
          <div className="absolute top-[10%] left-[10%] w-[600px] h-[600px] rounded-full bg-gradient-to-br from-[#006C4D]/8 to-[#00BA88]/5 blur-[120px] brand-float" />
          <div className="absolute bottom-[5%] right-[5%] w-[500px] h-[500px] rounded-full bg-gradient-to-br from-[#00BA88]/6 to-[#006C4D]/4 blur-[100px] brand-float-reverse" />
          <div className="absolute top-[15%] right-[25%] w-2 h-2 rounded-full bg-[#00BA88]/60 brand-pulse-dot" />
          <div className="absolute top-[45%] left-[8%] w-1.5 h-1.5 rounded-full bg-[#006C4D]/50 brand-pulse-dot" style={{ animationDelay: '1.5s' }} />
          <div className="absolute bottom-[20%] right-[15%] w-1.5 h-1.5 rounded-full bg-[#00BA88]/50 brand-pulse-dot" style={{ animationDelay: '3s' }} />
          <div className="absolute top-[35%] left-[40%] w-1 h-1 rounded-full bg-[#006C4D]/40 brand-pulse-dot" style={{ animationDelay: '4.5s' }} />
          <div className="absolute inset-0 overflow-hidden">
            <div className="absolute top-0 left-0 w-[200%] h-px bg-gradient-to-r from-transparent via-[#00BA88]/30 to-transparent brand-sweep" />
          </div>
        </div>

        <div className="relative z-10 flex flex-col justify-between px-12 xl:px-20 py-10">
          {/* Logo */}
          <div className="flex items-center gap-3">
            <div className="w-10 h-10 rounded-xl bg-gradient-to-br from-[#006C4D] to-[#00BA88] flex items-center justify-center shadow-lg shadow-[#006C4D]/20">
              <Sparkles className="w-5 h-5 text-white" />
            </div>
            <div>
              <span className="text-xl font-bold tracking-tight text-[#1A202C]">StaffOS</span>
              <span className="ml-2 px-2 py-0.5 text-[10px] font-semibold rounded-md bg-gradient-to-r from-[#006C4D]/15 to-[#00BA88]/15 text-[#006C4D]">Beta</span>
            </div>
          </div>

          {/* Main content */}
          <div>
            <h1 className="text-4xl xl:text-5xl font-bold leading-tight mb-5 text-[#1A202C]">
              {t('auth.landing.headline1')}<br />
              <span className="text-gradient">{t('auth.landing.headline2')}</span>
            </h1>
            <p className="text-base text-[#4A5568] max-w-lg mb-10 leading-relaxed">
              {t('auth.landing.subtitle')}
            </p>
            <div className="space-y-3 max-w-lg">
              {THEMES.map((tm) => (
                <div key={tm.key} className="flex items-start gap-4 p-4 rounded-xl bg-white/60 backdrop-blur-sm border border-[#E2E8F0]/60 transition-all duration-300 hover:border-[#00BA88]/40 hover:bg-white/80 hover:shadow-lg hover:shadow-[#00BA88]/5 group">
                  <div className="shrink-0 w-10 h-10 rounded-xl bg-gradient-to-br from-[#006C4D]/10 to-[#00BA88]/10 flex items-center justify-center group-hover:from-[#006C4D]/20 group-hover:to-[#00BA88]/20 transition-all">
                    <tm.icon className="w-[18px] h-[18px] text-[#006C4D]" strokeWidth={1.5} />
                  </div>
                  <div className="min-w-0">
                    <div className="text-sm font-semibold mb-0.5 text-[#1A202C]">{t(`auth.landing.themes.${tm.key}.title`)}</div>
                    <div className="text-xs text-[#4A5568] leading-relaxed">{t(`auth.landing.themes.${tm.key}.desc`)}</div>
                  </div>
                </div>
              ))}
            </div>
          </div>

          {/* Stats */}
          <div className="flex items-center justify-center max-w-lg bg-white/40 backdrop-blur-sm rounded-2xl p-4 border border-[#E2E8F0]/50">
            <div className="flex-1 text-center">
              <div className="text-2xl font-bold bg-gradient-to-r from-[#006C4D] to-[#00BA88] bg-clip-text text-transparent">{t('auth.landing.stats.alwaysOn')}</div>
              <div className="text-xs text-[#4A5568] mt-1">{t('auth.landing.stats.alwaysOnLabel')}</div>
            </div>
            <div className="w-px h-10 bg-[#E2E8F0]" />
            <div className="flex-1 text-center">
              <div className="text-2xl font-bold bg-gradient-to-r from-[#006C4D] to-[#00BA88] bg-clip-text text-transparent">{t('auth.landing.stats.goals')}</div>
              <div className="text-xs text-[#4A5568] mt-1">{t('auth.landing.stats.goalsLabel')}</div>
            </div>
            <div className="w-px h-10 bg-[#E2E8F0]" />
            <div className="flex-1 text-center">
              <div className="text-2xl font-bold bg-gradient-to-r from-[#006C4D] to-[#00BA88] bg-clip-text text-transparent">{t('auth.landing.stats.efficiency')}</div>
              <div className="text-xs text-[#4A5568] mt-1">{t('auth.landing.stats.efficiencyLabel')}</div>
            </div>
          </div>
        </div>
      </div>

      {/* Right login area */}
      <div className="flex-1 flex items-center justify-center px-6 bg-white">
        <div className="w-full max-w-sm space-y-8 animate-fade-in">
          <div className="flex justify-end">
            <LocaleSelect />
          </div>

          {/* Mobile logo */}
          <div className="flex flex-col items-center gap-3 lg:hidden">
            <div className="flex items-center gap-2">
              <div className="w-8 h-8 rounded-lg bg-gradient-to-br from-[#006C4D] to-[#00BA88] flex items-center justify-center">
                <Sparkles className="w-4 h-4 text-white" />
              </div>
              <span className="text-xl font-bold">StaffOS</span>
              <span className="px-1.5 py-0.5 text-[10px] font-semibold rounded bg-[#006C4D]/10 text-[#006C4D]">Beta</span>
            </div>
          </div>

          {/* Title */}
          <div className="space-y-1 text-center lg:text-left">
            <h2 className="text-2xl font-bold text-[#1A202C]">{t('auth.welcomeBack')}</h2>
            <p className="text-sm text-[#4A5568]">{t('auth.loginSubtitle')}</p>
          </div>

          {/* Tab switch */}
          <div className="flex rounded-lg bg-muted p-1 gap-1">
            <button
              className={`flex-1 flex items-center justify-center gap-1.5 py-2 px-3 rounded-md text-sm font-medium transition-all ${activeTab === 'account' ? 'bg-background text-foreground shadow-sm' : 'text-muted-foreground hover:text-foreground'}`}
              onClick={() => setActiveTab('account')}
            >
              <KeyRound className="w-4 h-4" />
              {t('auth.accountPasswordLogin')}
            </button>
            <button
              className={`flex-1 flex items-center justify-center gap-1.5 py-2 px-3 rounded-md text-sm font-medium transition-all ${activeTab === 'code' ? 'bg-background text-foreground shadow-sm' : 'text-muted-foreground hover:text-foreground'}`}
              onClick={() => setActiveTab('code')}
            >
              <MessageSquareCode className="w-4 h-4" />
              {t('auth.emailCodeLogin')}
            </button>
          </div>

          {/* Account password form */}
          {activeTab === 'account' && (
            <form className="space-y-4" onSubmit={handleAccountSubmit}>
              <div className="space-y-1.5">
                <label className="text-sm font-medium text-foreground">{t('auth.accountLabel')}</label>
                <input
                  type="text"
                  value={accountForm.account}
                  onChange={(e) => setAccountForm({ ...accountForm, account: e.target.value })}
                  placeholder={t('auth.accountLoginPlaceholder')}
                  required
                  className="w-full h-11 px-4 rounded-xl border border-[#E2E8F0] bg-white text-sm placeholder:text-[#A0AEC0] focus:outline-none focus:border-[#00BA88] focus:ring-2 focus:ring-[#00BA88]/20 transition-all"
                />
              </div>
              <div className="space-y-2">
                <label className="text-sm font-medium text-[#1A202C]">{t('auth.passwordLabel')}</label>
                <div className="relative">
                  <input
                    type={showPassword ? 'text' : 'password'}
                    value={accountForm.password}
                    onChange={(e) => setAccountForm({ ...accountForm, password: e.target.value })}
                    placeholder={t('auth.passwordPlaceholder')}
                    required
                    className="w-full h-11 px-4 pr-12 rounded-xl border border-[#E2E8F0] bg-white text-sm placeholder:text-[#A0AEC0] focus:outline-none focus:border-[#00BA88] focus:ring-2 focus:ring-[#00BA88]/20 transition-all"
                  />
                  <button
                    type="button"
                    tabIndex={-1}
                    className="absolute right-3 top-1/2 -translate-y-1/2 text-[#A0AEC0] hover:text-[#4A5568] transition-colors p-1"
                    onClick={() => setShowPassword(!showPassword)}
                  >
                    {showPassword ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                  </button>
                </div>
              </div>
              <button
                type="submit"
                disabled={!canSubmitAccount || loading}
                className="w-full h-11 rounded-xl btn-primary disabled:opacity-50 disabled:cursor-not-allowed disabled:transform-none flex items-center justify-center gap-2"
              >
                {loading && <Loader2 className="w-4 h-4 animate-spin" />}
                {t('auth.login')}
              </button>
            </form>
          )}

          {/* Verification code form */}
          {activeTab === 'code' && (
            <form className="space-y-4" onSubmit={handleCodeSubmit}>
              <div className="space-y-1.5">
                <label className="text-sm font-medium text-foreground">{t('auth.emailLabel')}</label>
                <input
                  type="email"
                  inputMode="email"
                  value={codeForm.account}
                  onChange={(e) => setCodeForm({ ...codeForm, account: e.target.value })}
                  placeholder={t('auth.emailPlaceholder')}
                  required
                  className="w-full h-11 px-4 rounded-xl border border-[#E2E8F0] bg-white text-sm placeholder:text-[#A0AEC0] focus:outline-none focus:border-[#00BA88] focus:ring-2 focus:ring-[#00BA88]/20 transition-all"
                />
                <p className="text-xs text-[#4A5568]">{t('auth.codeLoginHint')}</p>
              </div>
              <div className="space-y-2">
                <label className="text-sm font-medium text-[#1A202C]">{t('auth.codeLabel')}</label>
                <div className="flex gap-2">
                  <input
                    type="text"
                    inputMode="numeric"
                    maxLength={6}
                    value={codeForm.code}
                    onChange={(e) => setCodeForm({ ...codeForm, code: e.target.value })}
                    placeholder={t('auth.codePlaceholder')}
                    required
                    className="flex-1 h-11 px-4 rounded-xl border border-[#E2E8F0] bg-white text-sm placeholder:text-[#A0AEC0] focus:outline-none focus:border-[#00BA88] focus:ring-2 focus:ring-[#00BA88]/20 transition-all"
                  />
                  <button
                    type="button"
                    disabled={!isEmailInput(codeForm.account) || codeSending || codeCountdown > 0}
                    className="shrink-0 h-11 px-5 rounded-xl border border-[#E2E8F0] text-sm font-medium text-[#006C4D] hover:bg-[#F0F4F8] transition-colors disabled:opacity-50 disabled:cursor-not-allowed whitespace-nowrap"
                    onClick={handleSendCode}
                  >
                    {codeSending ? <Loader2 className="w-4 h-4 animate-spin" /> : codeCountdown > 0 ? `${codeCountdown}s` : t('auth.sendCode')}
                  </button>
                </div>
              </div>
              <button
                type="submit"
                disabled={!canSubmitCode || loading}
                className="w-full h-11 rounded-xl btn-primary disabled:opacity-50 disabled:cursor-not-allowed disabled:transform-none flex items-center justify-center gap-2"
              >
                {loading && <Loader2 className="w-4 h-4 animate-spin" />}
                {t('auth.login')}
              </button>
            </form>
          )}

          {/* Error */}
          {error && (
            <p className="text-sm text-red-500 text-center bg-red-50 rounded-xl py-3 px-4 border border-red-100 animate-fade-in">
              {error}
            </p>
          )}

          {/* Footer */}
          <div className="pt-2 text-center">
            <p className="text-[11px] text-[#A0AEC0]">StaffOS © 2026</p>
          </div>
        </div>
      </div>
    </div>
  )
}
