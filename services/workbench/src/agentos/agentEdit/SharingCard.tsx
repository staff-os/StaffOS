// SharingCard.tsx — 智能体详情里的「全站共享」开关，与 portal 成员管理页同源
// （PATCH /instances/{id}/visibility，editor 及以上可操作）。开关即时生效，不走底部「保存」。
import { useState } from 'react'
import { Icon } from '../icons'
import { api } from '@/lib/api'
import { useWorkbenchStore } from '@/store/workbench'
import { Toggle } from './Toggle'
import type { Agent } from '../data'

/** 能改共享设置的角色；guest / viewer 只能看到当前状态。 */
export const CAN_SHARE_ROLES = new Set(['admin', 'editor'])

export function SharingCard({ agent }: { agent: Agent }) {
  const shared = agent.shared === true
  const canShare = CAN_SHARE_ROLES.has(agent.role || '')
  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState('')

  const toggle = async () => {
    if (!canShare || saving) return
    setSaving(true)
    setErr('')
    try {
      await api.patch(`/instances/${agent.id}/visibility`, { visibility: shared ? 'private' : 'global' })
      // 共享态来自实例列表（my_role / shared），刷新后本组件随 store 更新。
      await useWorkbenchStore.getState().fetchAvailableInstances()
    } catch (e) {
      setErr(e instanceof Error ? e.message : '修改共享设置失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <div style={{ border: '1px solid var(--line-2)', borderRadius: 12, padding: '14px 16px' }}>
      <div style={{ display: 'flex', alignItems: 'flex-start', gap: 14 }}>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 7 }}>
            <Icon.Globe size={15} style={{ color: 'var(--ink-500)', flex: 'none' }} />
            <span style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-800)' }}>全站共享</span>
          </div>
          <div style={{ fontSize: 12, lineHeight: 1.6, color: 'var(--ink-500)', marginTop: 6 }}>
            开启后，站内所有成员都能在员工列表和工作台里选中它并对话；他们只有只读权限，不能修改配置。各人的会话与产物相互隔离。
          </div>
        </div>
        <Toggle on={shared} disabled={!canShare || saving} onToggle={toggle} label="全站共享" />
      </div>

      {shared && (
        <div style={{ fontSize: 11.5, lineHeight: 1.6, color: 'var(--warn, #d8861f)', marginTop: 10 }}>
          注意：该员工的共享文件、关联知识库与自身记忆是实例级的，会被所有使用者共同看到。
        </div>
      )}
      {!canShare && (
        <div style={{ fontSize: 11.5, color: 'var(--ink-400)', marginTop: 10 }}>
          需要该员工的编辑者及以上权限才能更改共享设置。
        </div>
      )}
      {err && <div style={{ fontSize: 12, color: 'var(--danger)', marginTop: 10 }}>{err}</div>}
    </div>
  )
}
