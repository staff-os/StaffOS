/**
 * EdgePropertyModal — small modal for editing SOP edge properties.
 *
 * Opens when an edge is clicked in the canvas.
 * Fields: condition, priority, label.
 */
import { X, Trash2 } from 'lucide-react'
import { Modal } from '@/agentos/primitives'
import { Input } from '../ui'

const labelStyle: React.CSSProperties = {
  fontSize: 12,
  fontWeight: 500,
  color: 'var(--text-2)',
  marginBottom: 4,
  display: 'block',
}

export interface EdgePropertyModalProps {
  open: boolean
  edgeData: {
    condition: string | null
    priority: number
    label: string | null
    source_node_id: string
    next_node_id: string
  } | null
  onUpdate: (field: string, value: unknown) => void
  onDelete: () => void
  onClose: () => void
}

export function EdgePropertyModal({
  open,
  edgeData,
  onUpdate,
  onDelete,
  onClose,
}: EdgePropertyModalProps) {
  if (!edgeData) return null

  return (
    <Modal open={open} onClose={onClose} width={400}>
      <div style={{ padding: 20 }}>
        {/* Header */}
        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            marginBottom: 16,
          }}
        >
          <span style={{ fontSize: 15, fontWeight: 600 }}>编辑边</span>
          <button
            onClick={onClose}
            style={{
              border: 'none',
              background: 'transparent',
              cursor: 'pointer',
              color: 'var(--text-2)',
            }}
          >
            <X size={18} />
          </button>
        </div>

        {/* Source -> Target indicator */}
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            gap: 8,
            padding: '8px 12px',
            borderRadius: 8,
            border: '1px solid var(--border)',
            background: 'var(--panel-2)',
            marginBottom: 16,
            fontSize: 12,
            fontFamily: 'var(--font-mono)',
            color: 'var(--text-2)',
          }}
        >
          <span>{edgeData.source_node_id}</span>
          <span style={{ color: 'var(--accent)' }}>{'-->'}</span>
          <span>{edgeData.next_node_id}</span>
        </div>

        {/* Condition */}
        <div style={{ marginBottom: 14 }}>
          <label style={labelStyle}>条件表达式</label>
          <Input
            value={edgeData.condition ?? ''}
            onChange={(v) => onUpdate('condition', v || null)}
            placeholder="如：user_intent == 'refund'"
          />
        </div>

        {/* Label */}
        <div style={{ marginBottom: 14 }}>
          <label style={labelStyle}>标签</label>
          <Input
            value={edgeData.label ?? ''}
            onChange={(v) => onUpdate('label', v || null)}
            placeholder="边的显示标签"
          />
        </div>

        {/* Priority */}
        <div style={{ marginBottom: 20 }}>
          <label style={labelStyle}>优先级（数字越小越先匹配）</label>
          <input
            type="number"
            value={edgeData.priority}
            onChange={(e) =>
              onUpdate('priority', parseInt(e.target.value) || 0)
            }
            style={{
              width: '100%',
              height: 36,
              padding: '0 12px',
              fontSize: 13.5,
              color: 'var(--text-0)',
              background: '#fff',
              border: '1px solid var(--border)',
              borderRadius: 9,
              outline: 'none',
            }}
          />
        </div>

        {/* Actions */}
        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
          <button
            onClick={onDelete}
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: 6,
              padding: '0 14px',
              height: 36,
              borderRadius: 9,
              border: '1px solid var(--danger)',
              background: 'transparent',
              color: 'var(--danger)',
              fontSize: 13.5,
              fontWeight: 500,
              cursor: 'pointer',
            }}
          >
            <Trash2 size={14} /> 删除边
          </button>
        </div>
      </div>
    </Modal>
  )
}
