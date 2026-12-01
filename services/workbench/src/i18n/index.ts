import i18n from 'i18next'
import { initReactI18next } from 'react-i18next'
import zhCN from './locales/zh-CN'
import enUS from './locales/en-US'

export type AppLocale = 'zh-CN' | 'en-US'

const LOCALE_STORAGE_KEY = 'portal_locale'
const FALLBACK_LOCALE: AppLocale = 'en-US'
const SUPPORTED_LOCALES: AppLocale[] = ['zh-CN', 'en-US']

function normalizeLocale(input: string | null | undefined): AppLocale {
  if (!input) return FALLBACK_LOCALE
  const lower = input.toLowerCase()
  if (lower.startsWith('zh')) return 'zh-CN'
  if (lower.startsWith('en')) return 'en-US'
  return FALLBACK_LOCALE
}

function detectInitialLocale(): AppLocale {
  if (typeof window === 'undefined') return FALLBACK_LOCALE
  const fromStorage = window.localStorage.getItem(LOCALE_STORAGE_KEY)
  if (fromStorage && SUPPORTED_LOCALES.includes(fromStorage as AppLocale)) {
    return fromStorage as AppLocale
  }
  if (Array.isArray(window.navigator.languages) && window.navigator.languages.length > 0) {
    return normalizeLocale(window.navigator.languages[0])
  }
  return normalizeLocale(window.navigator.language)
}

export function initI18n() {
  i18n.use(initReactI18next).init({
    resources: {
      'zh-CN': { translation: zhCN },
      'en-US': { translation: enUS },
    },
    lng: detectInitialLocale(),
    fallbackLng: FALLBACK_LOCALE,
    interpolation: {
      escapeValue: false,
    },
  })
  if (typeof window !== 'undefined') {
    document.documentElement.lang = getCurrentLocale()
  }
}

export function getCurrentLocale(): AppLocale {
  return normalizeLocale(i18n.language)
}

export function setCurrentLocale(locale: string): AppLocale {
  const resolved = normalizeLocale(locale)
  i18n.changeLanguage(resolved)
  if (typeof window !== 'undefined') {
    window.localStorage.setItem(LOCALE_STORAGE_KEY, resolved)
    document.documentElement.lang = resolved
    document.title = i18n.t('common.appTitle')
  }
  return resolved
}

export default i18n
