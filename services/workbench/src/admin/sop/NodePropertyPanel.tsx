/**
 * NodePropertyPanel — right-side drawer for editing SOP node properties.
 *
 * Slides in from the right when a node is clicked.
 * All fields update the React Flow node data via callbacks.
 */
import { X, Trash2 } from 'lucide-react'
import { Input, Textarea } from '../ui'

const NODE_TYPES: { value: string; label: string }[] = [
  { value: 'collect_info', label: '收集信息' },
  { value: 'execute_action', label: '执行操作' },
  { value: 'decision', label: '条件判断' },
  { value: 'terminal', label: '终止节点' },
]

const labelStyle: React.CSSProperties = {
  fontSize: 12,
  fontWeight: 500,
  color: 'var(--text-2)',
  marginBottom: 4,
  display: 'block',
}

export interface NodePropertyPanelProps {
  nodeId: string
  data: {
    node_id: string
    type: string
    name: string
    instruction: string | null
    optional: boolean
    condition: string | null
    expected_user_info: string[]
    allowed_actions: string[]
  }
  onUpdate: (field: string, value: unknown) => void
  onDelete: () => void
  onClose: () => void
}

export function NodePropertyPanel({
  data,
  onUpdate,
  onDelete,
  onClose,
}: NodePropertyPanelProps) {
  return (
    <>
      {/* Overlay */}
      <div
        className="sop-drawer-overlay"
        onClick={onClose}
      />
      {/* Drawer */}
      <div className="sop-drawer">
        {/* Header */}
        <div className="sop-drawer-header">
          <span className="sop-drawer-title">节点属性</span>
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

        {/* Body */}
        <div className="sop-drawer-body">
          {/* Node ID */}
          <div style={{ marginBottom: 14 }}>
            <label style={labelStyle}>节点 ID</label>
            <Input
              value={data.node_id}
              onChange={(v) => onUpdate('node_id', v)}
              placeholder="如：node_1"
            />
          </div>

          {/* Name */}
          <div style={{ marginBottom: 14 }}>
            <label style={labelStyle}>名称</label>
            <Input
              value={data.name}
              onChange={(v) => onUpdate('name', v)}
              placeholder="节点名称"
            />
          </div>

          {/* Type */}
          <div style={{ marginBottom: 14 }}>
            <label style={labelStyle}>类型</label>
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
              {NODE_TYPES.map((t) => (
                <button
                  key={t.value}
                  onClick={() => onUpdate('type', t.value)}
                  style={{
                    padding: '5px 12px',
                    borderRadius: 7,
                    border: `1px solid ${
                      data.type === t.value
                        ? 'var(--accent)'
                        : 'var(--border)'
                    }`,
                    background:
                      data.type === t.value ? 'var(--accent)' : 'transparent',
                    color:
                      data.type === t.value ? '#fff' : 'var(--text-1)',
                    fontSize: 12,
                    cursor: 'pointer',
                  }}
                >
                  {t.label}
                </button>
              ))}
            </div>
          </div>

          {/* Instruction */}
          <div style={{ marginBottom: 14 }}>
            <label style={labelStyle}>指令</label>
            <Textarea
              value={data.instruction ?? ''}
              onChange={(v) => onUpdate('instruction', v || null)}
              rows={3}
              placeholder="指导智能体在此节点做什么"
            />
          </div>

          {/* Condition */}
          <div style={{ marginBottom: 14 }}>
            <label style={labelStyle}>条件表达式</label>
            <Input
              value={data.condition ?? ''}
              onChange={(v) => onUpdate('condition', v || null)}
              placeholder="如：user_intent == 'refund'"
            />
          </div>

          {/* Expected user info */}
          <div style={{ marginBottom: 14 }}>
            <label style={labelStyle}>期望用户信息（逗号分隔）</label>
            <Input
              value={data.expected_user_info.join(', ')}
              onChange={(v) =>
                onUpdate(
                  'expected_user_info',
                  v.split(',').map((s) => s.trim()).filter(Boolean),
                )
              }
              placeholder="如：user_name, user_phone"
            />
          </div>

          {/* Allowed actions */}
          <div style={{ marginBottom: 14 }}>
            <label style={labelStyle}>允许的操作（逗号分隔）</label>
            <Input
              value={data.allowed_actions.join(', ')}
              onChange={(v) =>
                onUpdate(
                  'allowed_actions',
                  v.split(',').map((s) => s.trim()).filter(Boolean),
                )
              }
              placeholder="如：search_kb, create_ticket"
            />
          </div>

          {/* Optional */}
          <div style={{ marginBottom: 14 }}>
            <label
              style={{
                display: 'flex',
                alignItems: 'center',
                gap: 6,
                cursor: 'pointer',
                fontSize: 13,
                color: 'var(--text-1)',
              }}
            >
              <input
                type="checkbox"
                checked={data.optional}
                onChange={(e) => onUpdate('optional', e.target.checked)}
                style={{ cursor: 'pointer' }}
              />
              可选节点（跳过不报错）
            </label>
          </div>
        </div>

        {/* Footer */}
        <div
          className="sop-drawer-footer"
          style={{ display: 'flex', justifyContent: 'flex-end' }}
        >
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
            <Trash2 size={14} /> 删除节点
          </button>
        </div>
      </div>
    </>
  )
}
