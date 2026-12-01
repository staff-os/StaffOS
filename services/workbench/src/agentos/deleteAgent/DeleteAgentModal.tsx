// src/agentos/deleteAgent/DeleteAgentModal.tsx
// 删除智能体确认弹窗：展示该智能体关联的会话数与群聊数，确认后调用
// DELETE /instances/{id}（后端软删除 + 关停 K8s 实例 + 级联清理成员），
// 成功后刷新实例列表与群聊列表。
import { useEffect, useState } from 'react'
import { Icon } from '../icons'
import { Avatar, Btn, Modal } from '../primitives'
import { api } from '@/lib/api'
import { useWorkbenchStore } from '@/store/workbench'
import { useTeamsStore } from '../teamsStore'
import type { Agent } from '../data'

export function DeleteAgentModal({ agent, onClose }: { agent: Agent | null; onClose: () => void }) {
  const sessions = useWorkbenchStore((s) => s.sessions)
  const teams = useTeamsStore((s) => s.teams)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (agent) { setBusy(false); setError('') }
  }, [agent])

  const sessionCount = agent ? sessions.filter((s) => s.instance_id === agent.id).length : 0
  const groupCount = agent ? teams.filter((t) => t.agents.some((m) => m.instance_id === agent.id)).length : 0

  const confirm = async () => {
    if (!agent) return
    setBusy(true); setError('')
    try {
      await api.delete(`/instances/${agent.id}`)
      await Promise.all([
        useWorkbenchStore.getState().fetchAvailableInstances().catch(() => {}),
        useTeamsStore.getState().fetchTeams().catch(() => {}),
      ])
      onClose()
    } catch (e) {
      setError(e instanceof Error ? e.message : '删除失败，请稍后重试')
      setBusy(false)
    }
  }

  return (
    <Modal open={!!agent} onClose={() => !busy && onClose()} width={480}>
      <div style={{ padding: '22px 24px' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 14 }}>
          <span style={{ width: 38, height: 38, borderRadius: 11, background: 'rgba(220,80,80,.1)', color: 'var(--danger)', display: 'inline-flex', alignItems: 'center', justifyContent: 'center', flex: 'none' }}>
            <Icon.Trash size={19} />
          </span>
          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ fontSize: 16, fontWeight: 700, color: 'var(--ink-900)' }}>删除智能体</div>
            <div style={{ fontSize: 12.5, color: 'var(--ink-400)', marginTop: 1 }}>此操作不可撤销</div>
          </div>
        </div>

        {agent && (
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '10px 12px', border: '1px solid var(--line-2)', borderRadius: 12, marginBottom: 14 }}>
            <Avatar agent={agent} size={36} radius={11} />
            <div style={{ minWidth: 0 }}>
              <div style={{ fontSize: 14, fontWeight: 600, color: 'var(--ink-900)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{agent.name}</div>
              <div style={{ fontSize: 12, color: 'var(--ink-400)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{agent.tagline}</div>
            </div>
          </div>
        )}

        <div style={{ fontSize: 13, lineHeight: 1.65, color: 'var(--ink-600)', marginBottom: 12 }}>
          将永久删除该智能体及其运行实例。该智能体当前关联：
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10, marginBottom: 16 }}>
          <CountStat icon={<Icon.NewMsg size={15} />} label="任务" value={sessionCount} />
          <CountStat icon={<Icon.Team size={15} />} label="群组" value={groupCount} />
        </div>

        {error && (
          <div style={{ fontSize: 12.5, color: 'var(--danger)', marginBottom: 12 }}>{error}</div>
        )}

        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10 }}>
          <Btn variant="quiet" onClick={() => !busy && onClose()}>取消</Btn>
          <button
            onClick={() => !busy && confirm()}
            disabled={busy}
            style={{
              display: 'inline-flex', alignItems: 'center', gap: 6,
              padding: '8px 16px', fontSize: 13.5, fontWeight: 600,
              borderRadius: 10, border: '1px solid var(--danger)',
              background: 'var(--danger)', color: '#fff',
              cursor: busy ? 'default' : 'pointer', opacity: busy ? 0.6 : 1,
            }}
          >
            <Icon.Trash size={15} />
            {busy ? '删除中…' : '删除智能体'}
          </button>
        </div>
      </div>
    </Modal>
  )
}

function CountStat({ icon, label, value }: { icon: React.ReactNode; label: string; value: number }) {
  return (
    <div style={{ border: '1px solid var(--line-2)', borderRadius: 10, padding: '10px 12px' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 11.5, color: 'var(--ink-400)' }}>
        {icon}
        {label}
      </div>
      <div style={{ fontSize: 18, fontWeight: 700, color: 'var(--ink-900)', marginTop: 3 }}>{value}</div>
    </div>
  )
}
