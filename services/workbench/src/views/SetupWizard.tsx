import { useState, useMemo, useEffect } from 'react'
import { useTranslation } from 'react-i18next'
import { useSystemInitStore } from '@/stores/systemInit'
import { api } from '@/lib/api'
import { resolveApiErrorMessage } from '@/i18n/error'
import { PROVIDERS, PROVIDER_LABELS, PROVIDER_DEFAULT_URLS } from '@/utils/llmProviders'
import { Loader2, Sparkles, KeyRound, CheckCircle2, AlertTriangle, ChevronDown } from 'lucide-react'
import '@/styles/auth.css'

interface ModelOption { id: string; name?: string }
interface SystemInitResult { warnings: string[] }

const PROVIDER_OPTIONS = PROVIDERS.filter((p) => p !== 'codex')

export default function SetupWizard() {
  const { t } = useTranslation()
  const { markInitialized } = useSystemInitStore()

  const [provider, setProvider] = useState('openai')
  const [apiKey, setApiKey] = useState('')
  const [baseUrl, setBaseUrl] = useState(PROVIDER_DEFAULT_URLS['openai'] ?? '')
  const [apiType, setApiType] = useState('')
  const [models, setModels] = useState<ModelOption[]>([])
  const [model, setModel] = useState('')
  const [loadingModels, setLoadingModels] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState('')
  const [result, setResult] = useState<SystemInitResult | null>(null)
  const [providerOpen, setProviderOpen] = useState(false)
  const [modelOpen, setModelOpen] = useState(false)

  useEffect(() => {
    setBaseUrl(PROVIDER_DEFAULT_URLS[provider] ?? '')
    setModels([])
    setModel('')
  }, [provider])

  useEffect(() => {
    setModels([])
    setModel('')
  }, [apiKey])

  const canFetchModels = useMemo(() => !!provider.trim() && !!apiKey.trim(), [provider, apiKey])
  const canSubmit = useMemo(() => !!provider.trim() && !!apiKey.trim(), [provider, apiKey])

  async function onFetchModels() {
    if (!canFetchModels || loadingModels) return
    setLoadingModels(true)
    setError('')
    try {
      const res = await api.post<ModelOption[]>('/system/init/models', {
        provider: provider.trim(),
        api_key: apiKey.trim(),
        base_url: baseUrl.trim() || undefined,
        api_type: apiType.trim() || undefined,
      })
      setModels(res.data)
      if (res.data.length && !model) setModel(res.data[0].id)
    } catch (err: unknown) {
      setError(resolveApiErrorMessage(err, t('setup.fetchModelsFailed')))
    } finally {
      setLoadingModels(false)
    }
  }

  async function onSubmit(e: React.FormEvent) {
    e.preventDefault()
    if (!canSubmit || submitting) return
    setSubmitting(true)
    setError('')
    try {
      const res = await api.post<SystemInitResult>('/system/init', {
        provider: provider.trim(),
        api_key: apiKey.trim(),
        base_url: baseUrl.trim() || undefined,
        api_type: apiType.trim() || undefined,
        model: model || undefined,
      })
      setResult(res.data)
      markInitialized()
    } catch (err: unknown) {
      setError(resolveApiErrorMessage(err, t('setup.failed')))
    } finally {
      setSubmitting(false)
    }
  }

  function goLogin() {
    window.location.href = '/login'
  }

  if (result) {
    return (
      <div className="min-h-screen flex items-center justify-center px-6 bg-white">
        <div className="w-full max-w-md space-y-8 animate-fade-in">
          <div className="flex flex-col items-center gap-3">
            <div className="flex items-center gap-2">
              <div className="w-9 h-9 rounded-lg bg-gradient-to-br from-[#006C4D] to-[#00BA88] flex items-center justify-center">
                <Sparkles className="w-5 h-5 text-white" />
              </div>
              <span className="text-xl font-bold text-[#1A202C]">StaffOS</span>
            </div>
          </div>
          <div className="space-y-3 text-center">
            <div className="flex justify-center">
              <CheckCircle2 className="w-12 h-12 text-[#00BA88]" strokeWidth={1.5} />
            </div>
            <h2 className="text-2xl font-bold text-[#1A202C]">{t('setup.successTitle')}</h2>
            <p className="text-sm text-[#4A5568]">{t('setup.successDesc')}</p>
          </div>
          {result.warnings.length > 0 && (
            <div className="rounded-xl bg-amber-50 border border-amber-100 p-4 space-y-2">
              <div className="flex items-center gap-2 text-sm font-medium text-amber-700">
                <AlertTriangle className="w-4 h-4" />
                {t('setup.warningsTitle')}
              </div>
              <ul className="list-disc pl-5 space-y-1 text-xs text-amber-700">
                {result.warnings.map((w, i) => <li key={i}>{w}</li>)}
              </ul>
            </div>
          )}
          <button className="w-full h-11 rounded-xl btn-primary flex items-center justify-center gap-2" onClick={goLogin}>
            {t('setup.goLogin')}
          </button>
          <div className="pt-2 text-center">
            <p className="text-[11px] text-[#A0AEC0]">StaffOS © 2026</p>
          </div>
        </div>
      </div>
    )
  }

  return (
    <div className="min-h-screen flex items-center justify-center px-6 bg-white">
      <div className="w-full max-w-md space-y-8 animate-fade-in">
        <div className="flex flex-col items-center gap-3">
          <div className="flex items-center gap-2">
            <div className="w-9 h-9 rounded-lg bg-gradient-to-br from-[#006C4D] to-[#00BA88] flex items-center justify-center">
              <Sparkles className="w-5 h-5 text-white" />
            </div>
            <span className="text-xl font-bold text-[#1A202C]">StaffOS</span>
          </div>
        </div>

        <div className="space-y-1 text-center">
          <h2 className="text-2xl font-bold text-[#1A202C]">{t('setup.title')}</h2>
          <p className="text-sm text-[#4A5568]">{t('setup.subtitle')}</p>
        </div>

        <form className="space-y-4" onSubmit={onSubmit}>
          {/* Provider dropdown */}
          <div className="space-y-1.5 relative">
            <label className="text-sm font-medium text-foreground">{t('setup.provider')}</label>
            <button
              type="button"
              onClick={() => setProviderOpen(!providerOpen)}
              className="w-full h-11 px-4 rounded-xl border border-[#E2E8F0] bg-white text-sm text-[#1A202C] flex items-center justify-between focus:outline-none focus:border-[#00BA88] focus:ring-2 focus:ring-[#00BA88]/20 transition-all"
            >
              <span>{PROVIDER_LABELS[provider] || provider}</span>
              <ChevronDown className={`w-4 h-4 transition-transform ${providerOpen ? 'rotate-180' : ''}`} />
            </button>
            {providerOpen && (
              <div className="absolute top-full mt-1 w-full rounded-xl border border-[#E2E8F0] bg-white shadow-lg z-50 overflow-hidden max-h-60 overflow-y-auto">
                {PROVIDER_OPTIONS.map((p) => (
                  <button
                    key={p}
                    type="button"
                    className={`w-full text-left px-4 py-2.5 text-sm hover:bg-[#F0F4F8] transition-colors ${p === provider ? 'text-[#006C4D] font-medium' : 'text-[#1A202C]'}`}
                    onClick={() => { setProvider(p); setProviderOpen(false) }}
                  >
                    {PROVIDER_LABELS[p] || p}
                  </button>
                ))}
              </div>
            )}
          </div>

          <div className="space-y-1.5">
            <label className="text-sm font-medium text-foreground">{t('setup.apiKey')}</label>
            <input
              type="password"
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              placeholder={t('setup.apiKeyPlaceholder')}
              required
              className="w-full h-11 px-4 rounded-xl border border-[#E2E8F0] bg-white text-sm placeholder:text-[#A0AEC0] focus:outline-none focus:border-[#00BA88] focus:ring-2 focus:ring-[#00BA88]/20 transition-all"
            />
          </div>
          <div className="space-y-1.5">
            <label className="text-sm font-medium text-foreground">{t('setup.baseUrl')}</label>
            <input
              type="text"
              value={baseUrl}
              onChange={(e) => setBaseUrl(e.target.value)}
              placeholder={t('setup.baseUrlPlaceholder')}
              className="w-full h-11 px-4 rounded-xl border border-[#E2E8F0] bg-white text-sm placeholder:text-[#A0AEC0] focus:outline-none focus:border-[#00BA88] focus:ring-2 focus:ring-[#00BA88]/20 transition-all"
            />
          </div>
          <div className="space-y-1.5">
            <label className="text-sm font-medium text-foreground">{t('setup.apiType')}</label>
            <input
              type="text"
              value={apiType}
              onChange={(e) => setApiType(e.target.value)}
              placeholder={t('setup.apiTypePlaceholder')}
              className="w-full h-11 px-4 rounded-xl border border-[#E2E8F0] bg-white text-sm placeholder:text-[#A0AEC0] focus:outline-none focus:border-[#00BA88] focus:ring-2 focus:ring-[#00BA88]/20 transition-all"
            />
          </div>

          {/* Model dropdown + fetch button */}
          <div className="space-y-1.5">
            <label className="text-sm font-medium text-foreground">{t('setup.model')}</label>
            <div className="flex gap-2">
              <div className="flex-1 relative">
                <button
                  type="button"
                  disabled={!models.length}
                  onClick={() => setModelOpen(!modelOpen)}
                  className="w-full h-11 px-4 rounded-xl border border-[#E2E8F0] bg-white text-sm text-[#1A202C] disabled:bg-[#F7FAFC] disabled:text-[#A0AEC0] flex items-center justify-between focus:outline-none focus:border-[#00BA88] focus:ring-2 focus:ring-[#00BA88]/20 transition-all"
                >
                  <span>{model ? (models.find((m) => m.id === model)?.name || model) : t('setup.modelEmpty')}</span>
                  {models.length > 0 && <ChevronDown className={`w-4 h-4 transition-transform ${modelOpen ? 'rotate-180' : ''}`} />}
                </button>
                {modelOpen && models.length > 0 && (
                  <div className="absolute top-full mt-1 w-full rounded-xl border border-[#E2E8F0] bg-white shadow-lg z-50 overflow-hidden max-h-60 overflow-y-auto">
                    {models.map((m) => (
                      <button
                        key={m.id}
                        type="button"
                        className={`w-full text-left px-4 py-2.5 text-sm hover:bg-[#F0F4F8] transition-colors ${m.id === model ? 'text-[#006C4D] font-medium' : 'text-[#1A202C]'}`}
                        onClick={() => { setModel(m.id); setModelOpen(false) }}
                      >
                        {m.name || m.id}
                      </button>
                    ))}
                  </div>
                )}
              </div>
              <button
                type="button"
                disabled={!canFetchModels || loadingModels}
                className="shrink-0 h-11 px-5 rounded-xl border border-[#E2E8F0] text-sm font-medium text-[#006C4D] hover:bg-[#F0F4F8] transition-colors disabled:opacity-50 disabled:cursor-not-allowed whitespace-nowrap flex items-center gap-1.5"
                onClick={onFetchModels}
              >
                {loadingModels && <Loader2 className="w-4 h-4 animate-spin" />}
                {t('setup.fetchModels')}
              </button>
            </div>
            <p className="text-xs text-[#4A5568]">{t('setup.modelHint')}</p>
          </div>

          <button
            type="submit"
            disabled={!canSubmit || submitting}
            className="w-full h-11 rounded-xl btn-primary disabled:opacity-50 disabled:cursor-not-allowed disabled:transform-none flex items-center justify-center gap-2"
          >
            {submitting ? <Loader2 className="w-4 h-4 animate-spin" /> : <KeyRound className="w-4 h-4" />}
            {submitting ? t('setup.submitting') : t('setup.submit')}
          </button>

          {error && (
            <p className="text-sm text-red-500 text-center bg-red-50 rounded-xl py-3 px-4 border border-red-100">
              {error}
            </p>
          )}
        </form>

        <div className="pt-2 text-center">
          <p className="text-[11px] text-[#A0AEC0]">StaffOS © 2026</p>
        </div>
      </div>
    </div>
  )
}
