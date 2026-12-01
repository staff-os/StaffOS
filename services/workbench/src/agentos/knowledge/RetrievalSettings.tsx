// RetrievalSettings.tsx — 检索方式与参数配置，新建弹窗与设置页共用。
// 与 portal 的 components/knowledge/RetrievalSettings.vue 同源：三选一的检索方式，
// 展开项按方式差异显示（向量权重仅混合、rerank 不适用全文检索）。
import { Icon } from '../icons'
import type { IconName } from '../icons'
import { Select, Slider, Toggle } from './controls'
import type { AvailableRerankModel, RetrievalConfig, SearchMethod } from './types'

const METHODS: { key: SearchMethod; label: string; desc: string; icon: IconName; recommended?: boolean }[] = [
  { key: 'vector', label: '向量检索', desc: '按语义相似度召回，适合口语化提问', icon: 'Model' },
  { key: 'full_text', label: '全文检索', desc: '按关键词匹配召回，适合专有名词、编号', icon: 'Doc' },
  { key: 'hybrid', label: '混合检索', desc: '同时使用语义与关键词，综合排序', icon: 'Sparkle', recommended: true },
]

export function RetrievalSettings({
  value,
  onChange,
  rerankModels,
  disabled,
}: {
  value: RetrievalConfig
  onChange: (v: RetrievalConfig) => void
  rerankModels: AvailableRerankModel[]
  disabled?: boolean
}) {
  const patch = (p: Partial<RetrievalConfig>) => {
    if (disabled) return
    onChange({ ...value, ...p })
  }
  const keywordWeight = Math.round((1 - value.vector_weight) * 100) / 100

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      {METHODS.map((m) => {
        const on = value.search_method === m.key
        const G = Icon[m.icon]
        return (
          <div
            key={m.key}
            style={{
              borderRadius: 11,
              border: `1px solid ${on ? 'var(--accent)' : 'var(--line-2)'}`,
              background: on ? 'rgba(47,93,80,.04)' : 'transparent',
              transition: 'border-color .12s, background .12s',
            }}
          >
            <button
              type="button"
              onClick={() => patch({ search_method: m.key })}
              style={{
                width: '100%',
                display: 'flex',
                alignItems: 'flex-start',
                gap: 11,
                padding: '10px 12px',
                border: 'none',
                background: 'transparent',
                cursor: disabled ? 'default' : 'pointer',
                textAlign: 'left',
              }}
            >
              <span
                style={{
                  width: 28,
                  height: 28,
                  borderRadius: 9,
                  flex: 'none',
                  display: 'inline-flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  background: on ? 'rgba(47,93,80,.12)' : 'var(--hover)',
                  color: on ? 'var(--accent)' : 'var(--ink-500)',
                }}
              >
                <G size={15} />
              </span>
              <span style={{ flex: 1, minWidth: 0 }}>
                <span style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                  <span style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-900)' }}>{m.label}</span>
                  {m.recommended && (
                    <span
                      className="mono"
                      style={{ fontSize: 10, color: 'var(--accent)', background: 'rgba(47,93,80,.12)', borderRadius: 5, padding: '1px 5px' }}
                    >
                      推荐
                    </span>
                  )}
                </span>
                <span style={{ display: 'block', fontSize: 11.5, color: 'var(--ink-400)', marginTop: 2, lineHeight: 1.55 }}>
                  {m.desc}
                </span>
              </span>
            </button>

            {on && (
              <div style={{ padding: '4px 12px 12px', borderTop: '1px solid var(--line)', display: 'flex', flexDirection: 'column', gap: 12 }}>
                {m.key === 'hybrid' && (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 5, marginTop: 8 }}>
                    <Row
                      label="向量 / 关键词权重"
                      value={`语义 ${value.vector_weight.toFixed(2)} · 关键词 ${keywordWeight.toFixed(2)}`}
                    />
                    <Slider
                      value={value.vector_weight}
                      min={0}
                      max={1}
                      step={0.05}
                      disabled={disabled}
                      onChange={(v) => patch({ vector_weight: v })}
                    />
                  </div>
                )}

                {m.key !== 'full_text' && (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 6, marginTop: m.key === 'hybrid' ? 0 : 8 }}>
                    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                      <span style={{ fontSize: 12.5, color: 'var(--ink-700)' }}>Rerank 重排序</span>
                      <Toggle
                        on={value.rerank_enabled}
                        disabled={disabled}
                        onClick={() => patch({ rerank_enabled: !value.rerank_enabled })}
                      />
                    </div>
                    {value.rerank_enabled && (
                      <Select
                        value={value.rerank_model ?? ''}
                        disabled={disabled}
                        onChange={(v) => patch({ rerank_model: v || null })}
                        options={[
                          { value: '', label: rerankModels.length ? '选择 Rerank 模型' : '组织未配置 Rerank 模型' },
                          ...rerankModels.map((rm) => ({ value: rm.name, label: rm.name })),
                        ]}
                      />
                    )}
                  </div>
                )}

                <div style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
                  <Row label="召回数量 Top K" value={String(value.top_k)} />
                  <Slider
                    value={value.top_k}
                    min={1}
                    max={50}
                    step={1}
                    disabled={disabled}
                    onChange={(v) => patch({ top_k: v })}
                  />
                </div>

                <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                    <span style={{ fontSize: 12.5, color: 'var(--ink-700)' }}>
                      相似度阈值
                      {value.score_threshold_enabled && (
                        <span className="mono" style={{ color: 'var(--accent)', marginLeft: 6 }}>
                          {value.score_threshold.toFixed(2)}
                        </span>
                      )}
                    </span>
                    <Toggle
                      on={value.score_threshold_enabled}
                      disabled={disabled}
                      onClick={() => patch({ score_threshold_enabled: !value.score_threshold_enabled })}
                    />
                  </div>
                  {value.score_threshold_enabled && (
                    <Slider
                      value={value.score_threshold}
                      min={0}
                      max={1}
                      step={0.01}
                      disabled={disabled}
                      onChange={(v) => patch({ score_threshold: v })}
                    />
                  )}
                  <span style={{ fontSize: 11.5, color: 'var(--ink-400)', lineHeight: 1.55 }}>
                    低于该分数的片段不会被召回；阈值过高可能导致检索结果为空。
                  </span>
                </div>
              </div>
            )}
          </div>
        )
      })}
    </div>
  )
}

/** 外部知识库只有 Top K 与阈值生效，其余参数由上游决定。 */
export function ExternalRetrievalSettings({
  value,
  onChange,
  disabled,
}: {
  value: RetrievalConfig
  onChange: (v: RetrievalConfig) => void
  disabled?: boolean
}) {
  const patch = (p: Partial<RetrievalConfig>) => {
    if (disabled) return
    onChange({ ...value, ...p })
  }
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
        <Row label="召回数量 Top K" value={String(value.top_k)} />
        <Slider value={value.top_k} min={1} max={50} step={1} disabled={disabled} onChange={(v) => patch({ top_k: v })} />
      </div>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
          <span style={{ fontSize: 12.5, color: 'var(--ink-700)' }}>
            相似度阈值
            {value.score_threshold_enabled && (
              <span className="mono" style={{ color: 'var(--accent)', marginLeft: 6 }}>
                {value.score_threshold.toFixed(2)}
              </span>
            )}
          </span>
          <Toggle
            on={value.score_threshold_enabled}
            disabled={disabled}
            onClick={() => patch({ score_threshold_enabled: !value.score_threshold_enabled })}
          />
        </div>
        {value.score_threshold_enabled && (
          <Slider
            value={value.score_threshold}
            min={0}
            max={1}
            step={0.01}
            disabled={disabled}
            onChange={(v) => patch({ score_threshold: v })}
          />
        )}
      </div>
      <span style={{ fontSize: 11.5, color: 'var(--ink-400)', lineHeight: 1.55 }}>
        外部知识库的检索方式、权重与重排序由上游服务决定，此处仅能设置召回数量与阈值。
      </span>
    </div>
  )
}

function Row({ label, value }: { label: string; value: string }) {
  return (
    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', fontSize: 12.5 }}>
      <span style={{ color: 'var(--ink-700)' }}>{label}</span>
      <span className="mono" style={{ color: 'var(--accent)', fontWeight: 500 }}>{value}</span>
    </div>
  )
}
