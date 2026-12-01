// ChunkConfig.tsx — 分段（切片）配置：解析方式 + 分段长度 + 重叠长度。
// 新建知识库、知识库设置、上传向导、文档重新分段共用同一套控件与约束
// （约束对齐后端 app/schemas/knowledge.py 的 CHUNK_SIZE_MIN/MAX）。
import { Field, Select, TextInput } from './controls'
import type { DocumentParseConfig, ParseType } from './types'

export const CHUNK_SIZE_DEFAULT = 500
export const CHUNK_SIZE_MIN = 50
export const CHUNK_SIZE_MAX = 4000

const PARSE_OPTIONS: { value: ParseType; label: string }[] = [
  { value: 'general', label: '通用（按段落与标题切分）' },
  { value: 'naive', label: '朴素（按固定长度切分）' },
  { value: 'qa', label: '问答（按问答对切分）' },
]

export function defaultParseConfig(): DocumentParseConfig {
  return { parse_type: 'general', chunk_size: CHUNK_SIZE_DEFAULT, chunk_overlap: 0 }
}

/** 把输入框里的字符串收敛到合法区间；空串按默认值处理。 */
function clampInt(raw: string, min: number, max: number, fallback: number): number {
  const n = Number(raw)
  if (!raw.trim() || Number.isNaN(n)) return fallback
  return Math.min(max, Math.max(min, Math.round(n)))
}

export function ChunkConfig({
  value,
  onChange,
  disabled,
}: {
  value: DocumentParseConfig
  onChange: (v: DocumentParseConfig) => void
  disabled?: boolean
}) {
  const patch = (p: Partial<DocumentParseConfig>) => {
    if (disabled) return
    onChange({ ...value, ...p })
  }
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <Field label="解析方式">
        <Select
          value={value.parse_type}
          disabled={disabled}
          onChange={(v) => patch({ parse_type: v as ParseType })}
          options={PARSE_OPTIONS}
        />
      </Field>
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
        <Field label="分段长度" hint={`${CHUNK_SIZE_MIN} – ${CHUNK_SIZE_MAX} 字符`}>
          <TextInput
            type="number"
            value={String(value.chunk_size)}
            disabled={disabled}
            onChange={(v) => patch({
              chunk_size: clampInt(v, CHUNK_SIZE_MIN, CHUNK_SIZE_MAX, CHUNK_SIZE_DEFAULT),
            })}
          />
        </Field>
        <Field label="重叠长度" hint="相邻分段重复的字符数，0 表示不重叠">
          <TextInput
            type="number"
            value={String(value.chunk_overlap)}
            disabled={disabled}
            onChange={(v) => patch({
              chunk_overlap: clampInt(v, 0, Math.floor(CHUNK_SIZE_MAX / 2), 0),
            })}
          />
        </Field>
      </div>
    </div>
  )
}
