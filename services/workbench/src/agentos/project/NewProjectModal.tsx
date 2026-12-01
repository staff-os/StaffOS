// NewProjectModal.tsx — 新建项目弹窗
import { useState, type CSSProperties } from 'react'
import { Btn, Modal } from '../primitives'
import { projectApi } from '@/lib/projectApi'

const inputStyle: CSSProperties = {
  width: '100%',
  boxSizing: 'border-box',
  height: 34,
  border: '1px solid var(--ink-300)',
  borderRadius: 7,
  padding: '0 10px',
  fontSize: 13,
  color: 'var(--ink-900)',
  background: '#fff',
  fontFamily: 'var(--font-sans)',
  outline: 'none',
}

export function NewProjectModal({
  open,
  onClose,
  onCreated,
}: {
  open: boolean
  onClose: () => void
  onCreated: (id: string) => void
}) {
  const [title, setTitle] = useState('')
  const [description, setDescription] = useState('')
  const [objective, setObjective] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  const submit = async () => {
    const t = title.trim()
    if (!t) {
      setError('请填写项目名称')
      return
    }
    setSaving(true)
    setError('')
    try {
      const res = await projectApi.create({
        title: t,
        description: description.trim(),
        objective: objective.trim(),
      })
      onCreated(res.data.id)
      setTitle('')
      setDescription('')
      setObjective('')
    } catch (e) {
      setError(e instanceof Error ? e.message : '创建失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal open={open} onClose={onClose} width={460}>
      <div style={{ padding: '24px 24px 8px' }}>
        <div style={{ fontSize: 15, fontWeight: 600, color: 'var(--ink-900)', marginBottom: 16 }}>
          新建项目
        </div>
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          <div>
            <div style={{ fontSize: 12.5, color: 'var(--ink-500)', marginBottom: 5 }}>项目名称 *</div>
            <input
              autoFocus
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              onKeyDown={(e) => { if (e.key === 'Enter') void submit() }}
              placeholder="例如：Q3 安全审计"
              style={inputStyle}
            />
          </div>
          <div>
            <div style={{ fontSize: 12.5, color: 'var(--ink-500)', marginBottom: 5 }}>项目描述（选填）</div>
            <textarea
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              rows={2}
              placeholder="一句话说明项目背景"
              style={{ ...inputStyle, height: 'auto', padding: '8px 10px', resize: 'vertical' }}
            />
          </div>
          <div>
            <div style={{ fontSize: 12.5, color: 'var(--ink-500)', marginBottom: 5 }}>项目目标（选填）</div>
            <textarea
              value={objective}
              onChange={(e) => setObjective(e.target.value)}
              rows={3}
              placeholder="项目要达成的目标"
              style={{ ...inputStyle, height: 'auto', padding: '8px 10px', resize: 'vertical' }}
            />
          </div>
          {error && <div style={{ fontSize: 12.5, color: 'var(--danger)' }}>{error}</div>}
        </div>
      </div>
      <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, padding: '14px 24px 22px' }}>
        <Btn variant="ghost" size="sm" onClick={onClose}>取消</Btn>
        <Btn variant="primary" size="sm" disabled={saving} onClick={() => void submit()}>
          {saving ? '创建中…' : '创建'}
        </Btn>
      </div>
    </Modal>
  )
}
