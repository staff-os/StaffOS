/**
 * SopNodeCard — custom React Flow node component for SOP flow editor.
 *
 * Displays node name, type badge, and index number.
 * Left/right handles for incoming/outgoing connections.
 * Hover reveals copy/delete action buttons.
 */
import { memo } from 'react'
import { Handle, Position, type NodeProps } from '@xyflow/react'
import { Copy, Trash2 } from 'lucide-react'
import type { SopFlowNodeData } from './flowUtils'

const NODE_TYPE_LABELS: Record<string, string> = {
  collect_info: '收集信息',
  execute_action: '执行操作',
  decision: '条件判断',
  terminal: '终止',
}

function SopNodeCardImpl({ id, data, selected }: NodeProps) {
  const d = data as unknown as SopFlowNodeData
  const typeLabel = NODE_TYPE_LABELS[d.type] ?? d.type

  return (
    <div
      className={`sop-node-card${selected ? ' selected' : ''}`}
      data-node-type={d.type}
    >
      {/* Left handle (incoming) */}
      <Handle
        type="target"
        position={Position.Left}
        id="in"
      />

      {/* Title */}
      <div className="sop-node-card-title">{d.name || d.node_id}</div>

      {/* Meta */}
      <div className="sop-node-card-meta">
        <span className="sop-node-card-badge">{typeLabel}</span>
        {d.optional && (
          <span className="sop-node-card-badge">可选</span>
        )}
        <span className="sop-node-card-num">#{(d._index as number) ?? 0}</span>
      </div>

      {/* Hover toolbar */}
      <div className="sop-node-toolbar">
        <button
          className="sop-node-toolbar-btn"
          title="复制节点"
          onClick={(e) => {
            e.stopPropagation()
            // Dispatch custom event for the parent to handle
            const event = new CustomEvent('sop-node-duplicate', {
              detail: { nodeId: id },
              bubbles: true,
            })
            document.dispatchEvent(event)
          }}
        >
          <Copy size={13} />
        </button>
        <button
          className="sop-node-toolbar-btn danger"
          title="删除节点"
          onClick={(e) => {
            e.stopPropagation()
            const event = new CustomEvent('sop-node-delete', {
              detail: { nodeId: id },
              bubbles: true,
            })
            document.dispatchEvent(event)
          }}
        >
          <Trash2 size={13} />
        </button>
      </div>

      {/* Right handle (outgoing) */}
      <Handle
        type="source"
        position={Position.Right}
        id="out"
      />
    </div>
  )
}

export const SopNodeCard = memo(SopNodeCardImpl)
