// PreflightList.tsx — 模板就绪检查清单。
// 接 POST /instance-templates/{id}/preflight，把后端 PrecheckItem 逐条摊开。
// 语义与后端一致：fail 会阻断创建，warning 只是降级提示，创建照常继续。
import { useEffect, useState } from 'react'
import { Icon } from '../icons'
import { api } from '@/lib/api'
import type { PreflightItem } from './types'

interface PreflightResult {
  passed: boolean
  items: PreflightItem[]
}

const TONE: Record<PreflightItem['status'], { color: string; label: string }> = {
  pass: { color: 'var(--ok)', label: '就绪' },
  warning: { color: 'var(--warn, #c98a2b)', label: '降级' },
  fail: { color: 'var(--danger)', label: '缺失' },
}

export function PreflightList({
  templateId,
  runtime,
  specKey,
  onResult,
}: {
  templateId: string
  runtime?: string
  specKey?: string
  onResult?: (passed: boolean) => void
}) {
  const [items, setItems] = useState<PreflightItem[]>([])
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    let alive = true
    setLoading(true)
    api
      .post<PreflightResult>(`/instance-templates/${templateId}/preflight`, {
        runtime: runtime || null,
        spec_key: specKey || null,
      })
      .then(({ data }) => {
        if (!alive) return
        setItems(data?.items || [])
        onResult?.(data?.passed !== false)
        setLoading(false)
      })
      .catch(() => {
        if (!alive) return
        // 预检失败不该拦住创建：后端部署时还会再走一遍完整校验
        setItems([])
        onResult?.(true)
        setLoading(false)
      })
    return () => {
      alive = false
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [templateId, runtime, specKey])

  if (loading) {
    return <div style={{ fontSize: 12.5, color: 'var(--ink-400)', padding: '8px 0' }}>正在检查模板依赖…</div>
  }
  if (items.length === 0) return null

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
      <div style={{ fontSize: 12.5, fontWeight: 600, color: 'var(--ink-700)' }}>就绪检查</div>
      {items.map((item, idx) => {
        const tone = TONE[item.status] || TONE.warning
        return (
          <div key={`${item.name}-${idx}`} style={{ display: 'flex', gap: 8, alignItems: 'flex-start', fontSize: 12.5 }}>
            <span style={{ color: tone.color, flex: 'none', marginTop: 1 }}>
              {item.status === 'pass' ? <Icon.Check size={13} /> : <Icon.Close size={13} />}
            </span>
            <span style={{ color: 'var(--ink-700)', flex: 'none' }}>{item.name}</span>
            <span style={{ color: tone.color, flex: 'none', fontSize: 11.5 }}>{tone.label}</span>
            <span style={{ color: 'var(--ink-400)', minWidth: 0 }}>{item.message}</span>
          </div>
        )
      })}
    </div>
  )
}
