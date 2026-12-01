// modals.tsx — 创建团队 / 编辑智能体 / 新建智能体 三个弹窗及其辅助组件
// 忠实移植自 handoff views.jsx 的 modal 部分。
import { useEffect, useState, type CSSProperties, type ReactNode } from 'react'
import { Icon } from './icons'
import type { IconName } from './icons'
import { Avatar, Btn, Modal } from './primitives'
import { useAgents } from './useAgentos'

/* ── modal helpers ── */
const inputStyle: CSSProperties = {
  width: '100%',
  height: 38,
  border: '1px solid var(--line-2)',
  borderRadius: 9,
  padding: '0 12px',
  fontSize: 13.5,
  color: 'var(--ink-900)',
  outline: 'none',
  background: '#fff',
  fontFamily: 'var(--font-sans)',
}
const iconBtnStyle: CSSProperties = {
  border: 'none',
  background: 'transparent',
  color: 'var(--ink-400)',
  padding: 6,
  borderRadius: 8,
  display: 'flex',
  cursor: 'pointer',
  flex: 'none',
}

function ModalHead({ icon, title, sub, onClose }: { icon: IconName; title: string; sub?: string; onClose: () => void }) {
  const G = Icon[icon]
  return (
    <div
      style={{
        padding: '18px 20px 14px',
        borderBottom: '1px solid var(--line)',
        display: 'flex',
        alignItems: 'center',
        gap: 12,
      }}
    >
      <span
        style={{
          width: 38,
          height: 38,
          borderRadius: 11,
          background: 'var(--accent)',
          color: '#fff',
          display: 'inline-flex',
          alignItems: 'center',
          justifyContent: 'center',
          flex: 'none',
        }}
      >
        <G size={19} />
      </span>
      <div style={{ flex: 1 }}>
        <div style={{ fontSize: 16, fontWeight: 600 }}>{title}</div>
        {sub && <div style={{ fontSize: 12.5, color: 'var(--ink-400)', marginTop: 2 }}>{sub}</div>}
      </div>
      <button onClick={onClose} style={iconBtnStyle}>
        <Icon.Close size={18} />
      </button>
    </div>
  )
}

function ModalFoot({ children }: { children: ReactNode }) {
  return (
    <div
      style={{
        display: 'flex',
        justifyContent: 'flex-end',
        gap: 9,
        padding: '14px 20px 18px',
        borderTop: '1px solid var(--line)',
        marginTop: 8,
      }}
    >
      {children}
    </div>
  )
}

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <label style={{ display: 'block' }}>
      <span style={{ display: 'block', fontSize: 12.5, fontWeight: 600, color: 'var(--ink-500)', marginBottom: 6 }}>
        {label}
      </span>
      {children}
    </label>
  )
}

/* ── 创建团队（添加成员） ── */
export function AddMemberModal({
  open,
  onClose,
  baseAgent,
  onCreate,
}: {
  open: boolean
  onClose: () => void
  baseAgent: string | null
  onCreate: (name: string, memberIds: string[]) => Promise<void>
}) {
  const agents = useAgents()
  const [picked, setPicked] = useState<string[]>([])
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  useEffect(() => {
    if (open) {
      setPicked(baseAgent ? [baseAgent] : [])
      setName('')
      setErr('')
      setBusy(false)
    }
  }, [open, baseAgent])
  const toggle = (id: string) => setPicked((p) => (p.includes(id) ? p.filter((x) => x !== id) : [...p, id]))
  const canCreate = picked.length >= 1 && !!name.trim() && !busy
  const submit = async () => {
    if (!canCreate) return
    setBusy(true)
    setErr('')
    try {
      await onCreate(name.trim(), picked)
      onClose()
    } catch (e) {
      setErr(e instanceof Error ? e.message : '创建失败，请稍后重试')
      setBusy(false)
    }
  }
  return (
    <Modal open={open} onClose={onClose} width={460}>
      {/* 只让成员列表滚动：名称、标题、错误与底部按钮固定 */}
      <div style={{ display: 'flex', flexDirection: 'column', maxHeight: 'min(620px, 84vh)' }}>
        <div style={{ flex: 'none' }}>
          <ModalHead icon="UserPlus" title="创建群组" sub="添加成员，组建一个多智能体群组" onClose={onClose} />
        </div>
        <div style={{ flex: 'none', padding: '4px 20px 0' }}>
          <Field label="群组名称">
            <input value={name} onChange={(e) => setName(e.target.value)} placeholder="如：安全应急小组" style={inputStyle} />
          </Field>
          <div style={{ fontSize: 12.5, fontWeight: 600, color: 'var(--ink-500)', margin: '16px 0 9px' }}>
            选择成员（AI 员工）
          </div>
        </div>
        <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', padding: '0 20px 8px' }}>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 7 }}>
            {agents.map((a) => {
              const on = picked.includes(a.id)
              return (
                <button
                  key={a.id}
                  onClick={() => toggle(a.id)}
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    gap: 11,
                    padding: '9px 11px',
                    border: '1px solid',
                    borderColor: on ? 'var(--ink-300)' : 'var(--line-2)',
                    borderRadius: 11,
                    background: on ? 'var(--hover)' : '#fff',
                    cursor: 'pointer',
                    textAlign: 'left',
                  }}
                >
                  <Avatar agent={a} size={32} radius={9} />
                  <span style={{ flex: 1, minWidth: 0 }}>
                    <div style={{ fontSize: 13.5, fontWeight: 600 }}>{a.name}</div>
                    <div style={{ fontSize: 11.5, color: 'var(--ink-400)' }}>{a.tagline}</div>
                  </span>
                  <span
                    style={{
                      width: 20,
                      height: 20,
                      borderRadius: 6,
                      border: on ? 'none' : '1.5px solid var(--line-2)',
                      background: on ? 'var(--accent)' : 'transparent',
                      display: 'inline-flex',
                      alignItems: 'center',
                      justifyContent: 'center',
                    }}
                  >
                    {on && <Icon.Check size={13} style={{ color: '#fff' }} />}
                  </span>
                </button>
              )
            })}
          </div>
        </div>
        {err && <div style={{ flex: 'none', padding: '0 20px', fontSize: 12.5, color: 'var(--danger)' }}>{err}</div>}
        <div style={{ flex: 'none' }}>
          <ModalFoot>
            <Btn variant="ghost" onClick={onClose}>
              取消
            </Btn>
            <Btn variant="primary" onClick={submit} style={{ opacity: canCreate ? 1 : 0.5 }}>
              <Icon.Team size={15} />
              {busy ? '创建中…' : `创建群组（${picked.length}）`}
            </Btn>
          </ModalFoot>
        </div>
      </div>
    </Modal>
  )
}
