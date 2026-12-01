// AutoDispatchCard.tsx — 智能体详情里的「参与自动路由」开关
// （PATCH /instances/{id}/auto-dispatch，editor 及以上可操作）。与 SharingCard 同样
// 即时生效、不走底部「保存」。
//
// 默认关闭：统一工作入口会按目标把活自动派出去，派给不合适的员工比不派更糟，
// 接活得是显式意愿。关闭时用户仍可在工作台里手动选中它对话。
import { useState } from 'react'
import { Icon } from '../icons'
import { api } from '@/lib/api'
import { useWorkbenchStore } from '@/store/workbench'
import { CAN_SHARE_ROLES } from './SharingCard'
import { Toggle } from './Toggle'
import type { Agent } from '../data'

export function AutoDispatchCard({ agent }: { agent: Agent }) {
  const on = agent.autoDispatch === true
  const canEdit = CAN_SHARE_ROLES.has(agent.role || '')
  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState('')

  const toggle = async () => {
    if (!canEdit || saving) return
    setSaving(true)
    setErr('')
    try {
      await api.patch(`/instances/${agent.id}/auto-dispatch`, { enabled: !on })
      // 开关态来自实例列表（auto_dispatch_enabled），刷新后本组件随 store 更新。
      await useWorkbenchStore.getState().fetchAvailableInstances()
    } catch (e) {
      setErr(e instanceof Error ? e.message : '修改自动路由设置失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <div style={{ border: '1px solid var(--line-2)', borderRadius: 12, padding: '14px 16px' }}>
      <div style={{ display: 'flex', alignItems: 'flex-start', gap: 14 }}>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 7 }}>
            <Icon.Sparkle size={15} style={{ color: 'var(--ink-500)', flex: 'none' }} />
            <span style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-800)' }}>参与自动路由</span>
          </div>
          <div style={{ fontSize: 12, lineHeight: 1.6, color: 'var(--ink-500)', marginTop: 6 }}>
            开启后，用户在「新任务」里直接描述目标时，平台可以把这件事自动派给它。关闭时它不进候选池，但仍可被手动选中对话。默认关闭。
          </div>
        </div>
        <Toggle on={on} disabled={!canEdit || saving} onToggle={toggle} label="参与自动路由" />
      </div>

      {!canEdit && (
        <div style={{ fontSize: 11.5, color: 'var(--ink-400)', marginTop: 10 }}>
          需要该员工的编辑者及以上权限才能更改自动路由设置。
        </div>
      )}
      {err && <div style={{ fontSize: 12, color: 'var(--danger)', marginTop: 10 }}>{err}</div>}
    </div>
  )
}
