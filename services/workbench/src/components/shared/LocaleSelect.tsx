import { useState, useRef, useEffect } from 'react'
import { useTranslation } from 'react-i18next'
import { Globe, ChevronDown } from 'lucide-react'
import { getCurrentLocale, setCurrentLocale, type AppLocale } from '@/i18n'

const LOCALES: { value: AppLocale; labelKey: string }[] = [
  { value: 'zh-CN', labelKey: 'common.localeZhCN' },
  { value: 'en-US', labelKey: 'common.localeEnUS' },
]

export default function LocaleSelect() {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const [current, setCurrent] = useState(getCurrentLocale())
  const ref = useRef<HTMLDivElement>(null)

  useEffect(() => {
    function handleClick(e: MouseEvent) {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false)
    }
    document.addEventListener('mousedown', handleClick)
    return () => document.removeEventListener('mousedown', handleClick)
  }, [])

  function select(value: string) {
    const resolved = setCurrentLocale(value)
    setCurrent(resolved)
    setOpen(false)
  }

  const currentLabel = LOCALES.find((l) => l.value === current)?.labelKey ?? 'common.localeEnUS'

  return (
    <div ref={ref} className="relative">
      <button
        type="button"
        onClick={() => setOpen(!open)}
        className="flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-sm text-[#4A5568] hover:bg-[#F0F4F8] transition-colors"
      >
        <Globe className="w-3.5 h-3.5" />
        {t(currentLabel)}
        <ChevronDown className={`w-3.5 h-3.5 transition-transform ${open ? 'rotate-180' : ''}`} />
      </button>
      {open && (
        <div className="absolute right-0 top-full mt-1 w-32 rounded-lg border border-[#E2E8F0] bg-white shadow-lg z-50 overflow-hidden">
          {LOCALES.map((l) => (
            <button
              key={l.value}
              type="button"
              onClick={() => select(l.value)}
              className={`w-full text-left px-3 py-2 text-sm hover:bg-[#F0F4F8] transition-colors ${
                l.value === current ? 'text-[#006C4D] font-medium' : 'text-[#4A5568]'
              }`}
            >
              {t(l.labelKey)}
            </button>
          ))}
        </div>
      )}
    </div>
  )
}
