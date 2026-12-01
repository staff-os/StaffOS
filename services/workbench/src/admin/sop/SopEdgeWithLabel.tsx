/**
 * SopEdgeWithLabel — custom React Flow edge component for SOP flow editor.
 *
 * Renders a smoothstep path with an optional condition label.
 * Click on the edge triggers the edge property modal.
 */
import { memo } from 'react'
import {
  BaseEdge,
  EdgeLabelRenderer,
  getSmoothStepPath,
  type EdgeProps,
} from '@xyflow/react'
import type { SopFlowEdgeData } from './flowUtils'

function SopEdgeWithLabelImpl({
  id,
  sourceX,
  sourceY,
  targetX,
  targetY,
  sourcePosition,
  targetPosition,
  data,
  selected,
}: EdgeProps) {
  const d = (data ?? {}) as SopFlowEdgeData
  const label = d.condition ?? d.label ?? ''

  const [path, labelX, labelY] = getSmoothStepPath({
    sourceX,
    sourceY,
    targetX,
    targetY,
    sourcePosition,
    targetPosition,
    borderRadius: 12,
  })

  return (
    <>
      <BaseEdge id={id} path={path} />
      {label && (
        <EdgeLabelRenderer>
          <div
            style={{
              position: 'absolute',
              transform: `translate(-50%, -50%) translate(${labelX}px, ${labelY}px)`,
              padding: '2px 8px',
              borderRadius: 5,
              background: 'var(--panel)',
              border: `1px solid ${selected ? 'var(--accent)' : 'var(--border)'}`,
              fontSize: 11,
              fontWeight: 500,
              color: selected ? 'var(--accent-strong)' : 'var(--text-2)',
              cursor: 'pointer',
              pointerEvents: 'all',
            }}
            onClick={(e) => {
              e.stopPropagation()
              const event = new CustomEvent('sop-edge-click', {
                detail: { edgeId: id },
                bubbles: true,
              })
              document.dispatchEvent(event)
            }}
          >
            {label}
          </div>
        </EdgeLabelRenderer>
      )}
    </>
  )
}

export const SopEdgeWithLabel = memo(SopEdgeWithLabelImpl)
