// ManageGroupModal.tsx — 管理群聊：编辑名称 + 成员，并指定一名 TL（团队负责人）。
// 保存：PUT /workspaces/{id}{name,coordinator_instance_id} + 增/删 agents；至少 1 名成员，TL 必属成员。
import { useEffect, useMemo, useState } from 'react'
import { Icon } from '../icons'
import { Avatar, Btn, Modal } from '../primitives'
import { api } from '@/lib/api'
import { useAgents } from '../useAgentos'
import { useTeamsStore } from '../teamsStore'
import type { TeamVm } from '../adapters'

const inputStyle = {
  width: '100%', height: 38, border: '1px solid var(--line-2)', borderRadius: 9,
  padding: '0 12px', fontSize: 13.5, color: 'var(--ink-900)', outline: 'none', background: '#fff',
  fontFamily: 'var(--font-sans)',
} as const

export function ManageGroupModal({
  open,
  team,
  onClose,
  onSaved,
}: {
  open: boolean
  team: TeamVm | null
  onClose: () => void
  onSaved: () => void
}) {
  const agents = useAgents()
  const byId = useMemo(() => new Map(agents.map((a) => [a.id, a])), [agents])
  const [name, setName] = useState('')
  const [selected, setSelected] = useState<string[]>([])
  const [tl, setTl] = useState<string | null>(null)
  const [search, setSearch] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')

  useEffect(() => {
    if (open && team) {
      setName(team.name)
      setSelected(team.members.map((m) => m.id))
      setTl(team.coordinatorId || team.members[0]?.id || null)
      setSearch('')
      setErr('')
      setBusy(false)
    }
  }, [open, team])

  if (!team) return null

  const selectedSet = new Set(selected)
  const filtered = agents.filter((a) =>
    !search.trim() || a.name.toLowerCase().includes(search.trim().toLowerCase()),
  )

  const toggle = (id: string) => {
    setSelected((prev) => {
      if (prev.includes(id)) {
        const next = prev.filter((x) => x !== id)
        if (tl === id) setTl(next[0] || null)
        return next
      }
      return [...prev, id]
    })
  }

  const save = async () => {
    if (busy) return
    if (!name.trim()) { setErr('请填写群组名称'); return }
    if (selected.length === 0) { setErr('至少保留一名成员'); return }
    const tlId = tl && selected.includes(tl) ? tl : selected[0]
    setBusy(true)
    setErr('')
    try {
      await api.put(`/workspaces/${team.id}`, { name: name.trim(), coordinator_instance_id: tlId })
      const current = new Set(team.members.map((m) => m.id))
      const added = selected.filter((id) => !current.has(id))
      const removed = [...current].filter((id) => !selectedSet.has(id))
      for (const id of added) await api.post(`/workspaces/${team.id}/agents`, { instance_id: id }).catch(() => {})
      for (const id of removed) await api.delete(`/workspaces/${team.id}/agents/${id}`).catch(() => {})
      await useTeamsStore.getState().fetchTeams()
      onSaved()
      onClose()
    } catch (e) {
      setErr(e instanceof Error ? e.message : '保存失败，请稍后重试')
      setBusy(false)
    }
  }

  return (
    <Modal open={open} onClose={onClose} width={960}>
      <div style={{ display: 'flex', flexDirection: 'column', height: 'min(640px, 84vh)' }}>
        {/* header */}
        <div style={{ flex: 'none', padding: '20px 24px 14px', display: 'flex', alignItems: 'flex-start', gap: 12 }}>
          <div style={{ flex: 1 }}>
            <div style={{ fontSize: 19, fontWeight: 700, color: 'var(--ink-900)' }}>管理</div>
            <div style={{ fontSize: 13, color: 'var(--ink-500)', marginTop: 4 }}>编辑群组名称和成员。至少保留一名 TL（团队负责人）。</div>
          </div>
          <button onClick={onClose} style={{ border: 'none', background: 'transparent', color: 'var(--ink-400)', cursor: 'pointer', display: 'flex', padding: 6 }}>
            <Icon.Close size={18} />
          </button>
        </div>

        {/* body: two columns */}
        <div style={{ flex: 1, minHeight: 0, display: 'flex', gap: 16, padding: '0 24px' }}>
          {/* left: all agents */}
          <div style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column', border: '1px solid var(--line-2)', borderRadius: 13, overflow: 'hidden' }}>
            <div style={{ padding: 12, borderBottom: '1px solid var(--line)' }}>
              <div style={{ position: 'relative' }}>
                <Icon.Search size={15} style={{ position: 'absolute', left: 11, top: 11, color: 'var(--ink-400)' }} />
                <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="搜索" style={{ ...inputStyle, paddingLeft: 33 }} />
              </div>
            </div>
            <div style={{ padding: '8px 10px 4px', fontSize: 11.5, color: 'var(--ink-400)' }}>所有智能体（{agents.length}）</div>
            <div style={{ flex: 1, overflowY: 'auto', padding: '0 8px 10px' }}>
              {filtered.map((a) => {
                const on = selectedSet.has(a.id)
                return (
                  <div key={a.id} onClick={() => toggle(a.id)} style={{ display: 'flex', alignItems: 'center', gap: 11, padding: '9px 10px', borderRadius: 10, cursor: 'pointer', background: on ? 'var(--active)' : 'transparent' }}>
                    <Avatar agent={a} size={34} radius={10} />
                    <span style={{ flex: 1, minWidth: 0 }}>
                      <div style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-900)' }}>{a.name}</div>
                      <div style={{ fontSize: 11.5, color: 'var(--ink-400)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{a.tagline}</div>
                    </span>
                    <span style={{ width: 20, height: 20, borderRadius: 6, border: on ? 'none' : '1.5px solid var(--line-2)', background: on ? 'var(--accent)' : 'transparent', display: 'inline-flex', alignItems: 'center', justifyContent: 'center', flex: 'none' }}>
                      {on && <Icon.Check size={13} style={{ color: '#fff' }} />}
                    </span>
                  </div>
                )
              })}
            </div>
          </div>

          {/* right: selected + TL + name */}
          <div style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column', gap: 12 }}>
            <div style={{ fontSize: 12.5, color: 'var(--ink-500)' }}>已选成员（{selected.length} / 10）</div>
            <div style={{ display: 'flex', gap: 8, padding: '10px 12px', borderRadius: 10, background: 'var(--ok-bg)', border: '1px solid transparent', fontSize: 12, color: 'var(--ink-600)', lineHeight: 1.6 }}>
              <span><b style={{ color: 'var(--ink-800)' }}>请谨慎选择 TL</b> — 群组中未 @ 任何成员时，由 TL 负责回复。点击成员右侧「设为 TL」切换。</span>
            </div>
            <div style={{ flex: 1, overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 8 }}>
              {selected.length === 0 ? (
                <div style={{ padding: '30px 8px', textAlign: 'center', fontSize: 12.5, color: 'var(--ink-400)' }}>从左侧选择成员</div>
              ) : (
                selected.map((id) => {
                  const a = byId.get(id)
                  const isTl = tl === id
                  return (
                    <div key={id} style={{ display: 'flex', alignItems: 'center', gap: 11, padding: '10px 12px', border: '1px solid var(--line-2)', borderRadius: 11, background: '#fff' }}>
                      {a ? <Avatar agent={a} size={36} radius={10} /> : <span style={{ width: 36, height: 36, borderRadius: 10, background: 'var(--hover)' }} />}
                      <span style={{ flex: 1, minWidth: 0 }}>
                        <div style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-900)' }}>{a?.name || id}</div>
                        <div style={{ fontSize: 11.5, color: 'var(--ink-400)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{a?.tagline || ''}</div>
                      </span>
                      <button
                        onClick={() => setTl(id)}
                        style={{ flex: 'none', padding: '4px 9px', borderRadius: 7, border: '1px solid', borderColor: isTl ? 'var(--accent)' : 'var(--line-2)', background: isTl ? 'var(--ok-bg)' : '#fff', color: isTl ? 'var(--accent)' : 'var(--ink-500)', fontSize: 11.5, fontWeight: 600, cursor: 'pointer' }}
                      >
                        {isTl ? 'TL' : '设为 TL'}
                      </button>
                      <button onClick={() => toggle(id)} style={{ flex: 'none', border: 'none', background: 'transparent', color: 'var(--ink-400)', cursor: 'pointer', display: 'flex', padding: 3 }}>
                        <Icon.Close size={15} />
                      </button>
                    </div>
                  )
                })
              )}
            </div>
            <label style={{ display: 'block' }}>
              <span style={{ display: 'block', fontSize: 12.5, fontWeight: 600, color: 'var(--ink-600)', marginBottom: 6 }}>群组名称 <span style={{ color: 'var(--accent)' }}>*</span></span>
              <input value={name} onChange={(e) => setName(e.target.value)} style={inputStyle} placeholder="群组名称" />
            </label>
          </div>
        </div>

        {/* footer */}
        <div style={{ flex: 'none', display: 'flex', alignItems: 'center', justifyContent: 'flex-end', gap: 10, padding: '14px 24px' }}>
          {err && <span style={{ flex: 1, fontSize: 12.5, color: 'var(--danger)' }}>{err}</span>}
          <Btn variant="ghost" onClick={onClose}>取消</Btn>
          <Btn variant="primary" onClick={save} style={{ opacity: busy ? 0.6 : 1 }}>{busy ? '保存中…' : '确认'}</Btn>
        </div>
      </div>
    </Modal>
  )
}
