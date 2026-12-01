// Step1Identity.tsx — 第 1 步 · 基础信息：名称 / 头像(URL) / 描述 / 风格 + 右侧预览。
// 创建期无实例，头像仅支持粘贴 URL；上传在创建后的编辑面板提供。
import type { CSSProperties } from 'react'
import { Avatar } from '../primitives'
import { STYLE_OPTIONS } from '../agentEdit/IdentityTab'
import type { Agent } from '../data'
import type { WizardData } from './types'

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

export function Step1Identity({
  data,
  onChange,
}: {
  data: WizardData
  onChange: (patch: Partial<WizardData>) => void
}) {
  const preview: Agent = {
    id: 'preview',
    name: data.name || '新智能体',
    tagline: '',
    icon: 'Agent',
    bg: 'var(--hover)',
    fg: 'var(--ink-600)',
    avatarUrl: data.avatarUrl || undefined,
    desc: data.description,
    style: data.style,
    builtin: [],
    tasks: [],
  }

  return (
    <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0,1fr) 280px', gap: 26 }}>
      {/* 左：表单 */}
      <div style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
        <Field label="名称" required>
          <input value={data.name} onChange={(e) => onChange({ name: e.target.value })} style={inputStyle} placeholder="给你的 AI 员工起个名字" />
        </Field>

        <Field label="智能体头像">
          <div style={{ display: 'flex', alignItems: 'center', gap: 14 }}>
            <Avatar agent={preview} size={52} radius={14} />
            <input
              value={data.avatarUrl}
              onChange={(e) => onChange({ avatarUrl: e.target.value })}
              style={{ ...inputStyle, flex: 1 }}
              placeholder="粘贴图片地址（URL）；创建后可在编辑面板上传"
            />
          </div>
        </Field>

        <Field label="描述">
          <textarea
            value={data.description}
            onChange={(e) => onChange({ description: e.target.value })}
            rows={4}
            style={{ ...inputStyle, height: 'auto', minHeight: 90, resize: 'vertical', lineHeight: 1.6, padding: '10px 13px' }}
            placeholder="描述这个智能体的功能…"
          />
        </Field>

        <Field label="风格">
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
            {STYLE_OPTIONS.map((s) => {
              const on = data.style === s
              return (
                <button
                  key={s}
                  onClick={() => onChange({ style: on ? '' : s })}
                  style={{
                    height: 34, padding: '0 15px', borderRadius: 9, border: '1px solid',
                    borderColor: on ? 'var(--ink-900)' : 'var(--line-2)',
                    background: on ? 'var(--ink-900)' : '#fff',
                    color: on ? '#fff' : 'var(--ink-600)',
                    fontSize: 13, fontWeight: 500, cursor: 'pointer', transition: 'all .14s',
                  }}
                >
                  {s}
                </button>
              )
            })}
          </div>
        </Field>
      </div>

      {/* 右：预览 */}
      <div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 7, fontSize: 12.5, fontWeight: 600, color: 'var(--ink-500)', marginBottom: 10 }}>
          <span style={{ width: 6, height: 6, borderRadius: '50%', background: 'var(--accent)' }} />
          智能体预览
        </div>
        <div style={{ border: '1px solid var(--line-2)', borderRadius: 16, padding: '26px 20px', background: 'var(--rail)', display: 'flex', flexDirection: 'column', alignItems: 'center', textAlign: 'center', gap: 10 }}>
          <Avatar agent={preview} size={64} radius={17} />
          <div style={{ fontSize: 16, fontWeight: 700, color: 'var(--ink-900)' }}>{preview.name}</div>
          <div style={{ fontSize: 12.5, color: 'var(--ink-500)', lineHeight: 1.6, fontStyle: data.description ? 'normal' : 'italic' }}>
            {data.description || '“描述这个智能体的功能…”'}
          </div>
          {data.style && (
            <div style={{ marginTop: 6, paddingTop: 12, borderTop: '1px solid var(--line-2)', width: '100%' }}>
              <div style={{ fontSize: 11, color: 'var(--ink-400)', marginBottom: 3 }}>风格</div>
              <div style={{ fontSize: 13, fontWeight: 600, color: 'var(--ink-800)' }}>{data.style}</div>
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
