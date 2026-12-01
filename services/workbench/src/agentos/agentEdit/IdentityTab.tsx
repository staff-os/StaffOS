// IdentityTab.tsx — 基本设置（身份）：名称 / 头像 / 描述 / 风格 + 右侧实时预览
import { useRef, useState, type CSSProperties } from 'react'
import { Icon } from '../icons'
import { Avatar, Btn } from '../primitives'
import { api } from '@/lib/api'
import { AutoDispatchCard } from './AutoDispatchCard'
import type { Agent } from '../data'

export const STYLE_OPTIONS = ['专业', '友好', '创意', '简洁', '随意', '专家']

const inputStyle: CSSProperties = {
  width: '100%',
  height: 40,
  border: '1px solid var(--line-2)',
  borderRadius: 10,
  padding: '0 13px',
  fontSize: 14,
  color: 'var(--ink-900)',
  outline: 'none',
  background: '#fff',
  fontFamily: 'var(--font-sans)',
}

export interface IdentityDraft {
  name: string
  description: string
  style: string
  avatarUrl: string
}

export function IdentityTab({
  agent,
  draft,
  onChange,
  readOnly = false,
}: {
  agent: Agent
  draft: IdentityDraft
  onChange: (patch: Partial<IdentityDraft>) => void
  readOnly?: boolean
}) {
  const fileRef = useRef<HTMLInputElement>(null)
  const [uploading, setUploading] = useState(false)
  const [uploadErr, setUploadErr] = useState('')

  const onPick = async (f: File | undefined) => {
    if (!f) return
    setUploading(true)
    setUploadErr('')
    try {
      const form = new FormData()
      form.append('file', f)
      // 头像即时持久化（独立于底部「保存」），后端落对象存储 key，返回签名 URL 供预览。
      const { data } = await api.upload<{ avatar_url: string }>(`/instances/${agent.id}/avatar`, form)
      onChange({ avatarUrl: data.avatar_url })
    } catch (e) {
      setUploadErr(e instanceof Error ? e.message : '上传失败')
    } finally {
      setUploading(false)
    }
  }

  // 预览用的临时 Agent：实时反映草稿。
  const preview: Agent = {
    ...agent,
    name: draft.name || agent.name,
    avatarUrl: draft.avatarUrl || undefined,
    desc: draft.description,
    style: draft.style,
  }

  return (
    <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0,1fr) 300px', gap: 28 }}>
      {/* ── 左：表单 ── */}
      <div style={{ display: 'flex', flexDirection: 'column', gap: 22 }}>
        <Field label="智能体名称" required>
          <input value={draft.name} onChange={(e) => onChange({ name: e.target.value })} style={inputStyle} placeholder="给你的 AI 员工起个名字" readOnly={readOnly} disabled={readOnly} />
        </Field>

        <Field label="头像">
          <div style={{ display: 'flex', alignItems: 'flex-start', gap: 14 }}>
            <Avatar agent={preview} size={56} radius={15} />
            <div style={{ flex: 1, minWidth: 0 }}>
              <input
                ref={fileRef}
                type="file"
                accept="image/png,image/jpeg,image/webp"
                style={{ display: 'none' }}
                onChange={(e) => {
                  void onPick(e.target.files?.[0])
                  e.target.value = ''
                }}
              />
              {!readOnly && (
                <>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                    <Btn variant="ghost" size="sm" onClick={() => fileRef.current?.click()}>
                      <Icon.Upload size={14} />
                      {uploading ? '上传中…' : '上传自定义图片'}
                    </Btn>
                    {uploadErr && <span style={{ fontSize: 12, color: 'var(--danger)' }}>{uploadErr}</span>}
                  </div>
                  <div style={{ fontSize: 11.5, color: 'var(--ink-400)', margin: '6px 0 8px' }}>
                    支持 PNG / JPG / WebP，≤ 4MB。上传后立即生效。
                  </div>
                </>
              )}
              <input
                value={draft.avatarUrl}
                onChange={(e) => onChange({ avatarUrl: e.target.value })}
                style={{ ...inputStyle, height: 34, fontSize: 12.5 }}
                placeholder="或粘贴图片地址（URL）"
                readOnly={readOnly}
                disabled={readOnly}
              />
            </div>
          </div>
        </Field>

        <Field label="这个智能体是做什么的？">
          <textarea
            value={draft.description}
            onChange={(e) => onChange({ description: e.target.value })}
            rows={4}
            style={{ ...inputStyle, height: 'auto', minHeight: 92, resize: 'vertical', lineHeight: 1.6, padding: '10px 13px' }}
            placeholder="描述这个智能体的功能…"
            readOnly={readOnly}
            disabled={readOnly}
          />
        </Field>

        <Field label="风格">
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
            {STYLE_OPTIONS.map((s) => {
              const on = draft.style === s
              return (
                <button
                  key={s}
                  onClick={() => onChange({ style: on ? '' : s })}
                  disabled={readOnly}
                  style={{
                    height: 34,
                    padding: '0 15px',
                    borderRadius: 9,
                    border: '1px solid',
                    borderColor: on ? 'var(--ink-900)' : 'var(--line-2)',
                    background: on ? 'var(--ink-900)' : '#fff',
                    color: on ? '#fff' : 'var(--ink-600)',
                    fontSize: 13,
                    fontWeight: 500,
                    cursor: readOnly ? 'default' : 'pointer',
                    transition: 'all .14s',
                  }}
                >
                  {s}
                </button>
              )
            })}
          </div>
        </Field>

        {/* AutoDispatchCard: 即时生效的独立设置，不参与底部保存 */}
        {!readOnly && <AutoDispatchCard agent={agent} />}
      </div>

      {/* ── 右：实时预览 ── */}
      <div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 7, fontSize: 12.5, fontWeight: 600, color: 'var(--ink-500)', marginBottom: 10 }}>
          <span style={{ width: 6, height: 6, borderRadius: '50%', background: 'var(--accent)' }} />
          智能体预览
        </div>
        <div
          style={{
            border: '1px solid var(--line-2)',
            borderRadius: 16,
            padding: '26px 20px',
            background: 'var(--rail)',
            display: 'flex',
            flexDirection: 'column',
            alignItems: 'center',
            textAlign: 'center',
            gap: 10,
          }}
        >
          <Avatar agent={preview} size={68} radius={18} />
          <div style={{ fontSize: 16, fontWeight: 700, color: 'var(--ink-900)' }}>{preview.name}</div>
          <span
            style={{
              fontSize: 11,
              fontWeight: 500,
              color: 'var(--ok)',
              background: 'var(--ok-bg)',
              borderRadius: 6,
              padding: '2px 8px',
            }}
          >
            身份已验证
          </span>
          <div style={{ fontSize: 12.5, color: 'var(--ink-500)', lineHeight: 1.6, fontStyle: draft.description ? 'normal' : 'italic' }}>
            {draft.description || '“描述这个智能体的功能…”'}
          </div>
          {draft.style && (
            <div style={{ marginTop: 8, paddingTop: 12, borderTop: '1px solid var(--line-2)', width: '100%' }}>
              <div style={{ fontSize: 11, color: 'var(--ink-400)', marginBottom: 3 }}>风格</div>
              <div style={{ fontSize: 13, fontWeight: 600, color: 'var(--ink-800)' }}>{draft.style}</div>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}

function Field({ label, required, children }: { label: string; required?: boolean; children: React.ReactNode }) {
  return (
    <label style={{ display: 'block' }}>
      <span style={{ display: 'block', fontSize: 13, fontWeight: 600, color: 'var(--ink-700)', marginBottom: 8 }}>
        {label}
        {required && <span style={{ color: 'var(--accent)', marginLeft: 3 }}>*</span>}
      </span>
      {children}
    </label>
  )
}
