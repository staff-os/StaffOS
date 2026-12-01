/**
 * Data conversion utilities between SOP backend models and React Flow nodes/edges.
 *
 * SOP Node  <--->  React Flow Node
 * SOP Edge  <--->  React Flow Edge
 *
 * Node positions are persisted via the `extra_metadata.position` field on the backend.
 */
import type { Edge, Node } from '@xyflow/react'
import type { SopEdgeData, SopInfo, SopNodeData } from '../api'

// ── Types ──

export interface SopFlowNodeData {
  node_id: string
  type: string
  name: string
  instruction: string | null
  optional: boolean
  condition: string | null
  expected_user_info: string[]
  allowed_actions: string[]
  knowledge_scope: Record<string, unknown>
  retry_policy: Record<string, unknown>
  extra_metadata: Record<string, unknown>
  [key: string]: unknown
}

export interface SopFlowEdgeData {
  condition: string | null
  priority: number
  label: string | null
  source_node_id: string
  next_node_id: string
  [key: string]: unknown
}

export const SOP_NODE_TYPE = 'sopNode' as const
export const SOP_EDGE_TYPE = 'sopEdge' as const

// ── SOP -> React Flow ──

export function sopToFlowNodes(sop: SopInfo): Node<SopFlowNodeData>[] {
  return sop.nodes.map((n, idx) => {
    const position = getNestedPosition(n.extra_metadata)
    return {
      id: n.node_id,
      type: SOP_NODE_TYPE,
      position,
      data: {
        node_id: n.node_id,
        type: n.type,
        name: n.name,
        instruction: n.instruction,
        optional: n.optional,
        condition: n.condition,
        expected_user_info: [...n.expected_user_info],
        allowed_actions: [...n.allowed_actions],
        knowledge_scope: { ...n.knowledge_scope },
        retry_policy: { ...n.retry_policy },
        extra_metadata: { ...n.extra_metadata },
        _index: idx,
      },
    }
  })
}

export function sopToFlowEdges(sop: SopInfo): Edge<SopFlowEdgeData>[] {
  return sop.edges.map((e) => ({
    id: `edge-${e.source_node_id}-${e.next_node_id}`,
    type: SOP_EDGE_TYPE,
    source: e.source_node_id,
    target: e.next_node_id,
    label: e.condition ?? e.label ?? '',
    animated: !!e.condition,
    data: {
      condition: e.condition,
      priority: e.priority,
      label: e.label,
      source_node_id: e.source_node_id,
      next_node_id: e.next_node_id,
    },
  }))
}

// ── React Flow -> SOP ──

export function flowToSopNodes(nodes: Node[]): SopNodeData[] {
  return nodes.map((n) => {
    const d = n.data as unknown as SopFlowNodeData
    const meta = { ...d.extra_metadata }
    // Persist position in extra_metadata
    meta.position = { x: n.position.x, y: n.position.y }
    return {
      node_id: d.node_id,
      type: d.type,
      name: d.name,
      instruction: d.instruction,
      optional: d.optional,
      condition: d.condition,
      expected_user_info: [...d.expected_user_info],
      allowed_actions: [...d.allowed_actions],
      knowledge_scope: { ...d.knowledge_scope },
      retry_policy: { ...d.retry_policy },
      extra_metadata: meta,
    }
  })
}

export function flowToSopEdges(edges: Edge[]): SopEdgeData[] {
  return edges.map((e) => {
    const d = (e.data ?? {}) as SopFlowEdgeData
    return {
      source_node_id: d.source_node_id ?? e.source,
      next_node_id: d.next_node_id ?? e.target,
      condition: d.condition ?? null,
      priority: d.priority ?? 0,
      label: d.label ?? null,
    }
  })
}

// ── Auto Layout ──

/**
 * Simple layered layout: group nodes by depth (distance from roots),
 * then arrange left-to-right with vertical centering per layer.
 */
export function autoLayout(
  nodes: Node[],
  edges: Edge[],
): Node[] {
  if (nodes.length === 0) return nodes

  const nodeIds = new Set(nodes.map((n) => n.id))

  // Build adjacency (source -> targets)
  const outgoing = new Map<string, string[]>()
  const incoming = new Map<string, string[]>()
  for (const n of nodes) {
    outgoing.set(n.id, [])
    incoming.set(n.id, [])
  }
  for (const e of edges) {
    if (nodeIds.has(e.source) && nodeIds.has(e.target)) {
      outgoing.get(e.source)!.push(e.target)
      incoming.get(e.target)!.push(e.source)
    }
  }

  // Find roots (nodes with no incoming edges)
  const roots = nodes.filter((n) => incoming.get(n.id)!.length === 0)
  const startNodes = roots.length > 0 ? roots : [nodes[0]]

  // BFS to assign depth levels
  const depth = new Map<string, number>()
  const queue: string[] = startNodes.map((n) => n.id)
  for (const id of queue) depth.set(id, 0)

  while (queue.length > 0) {
    const id = queue.shift()!
    const d = depth.get(id) ?? 0
    for (const target of outgoing.get(id) ?? []) {
      const existing = depth.get(target)
      if (existing === undefined || existing < d + 1) {
        depth.set(target, d + 1)
        queue.push(target)
      }
    }
  }

  // Nodes not reached by BFS get max depth + 1
  const maxDepth = Math.max(0, ...Array.from(depth.values()))
  for (const n of nodes) {
    if (!depth.has(n.id)) depth.set(n.id, maxDepth + 1)
  }

  // Group by depth level
  const layers = new Map<number, Node[]>()
  for (const n of nodes) {
    const d = depth.get(n.id) ?? 0
    if (!layers.has(d)) layers.set(d, [])
    layers.get(d)!.push(n)
  }

  // Position: left to right, vertically centered per layer
  const LAYER_WIDTH = 260
  const NODE_HEIGHT = 80
  const LAYER_GAP = 40

  const result = nodes.map((n) => {
    const d = depth.get(n.id) ?? 0
    const layer = layers.get(d) ?? []
    const idx = layer.findIndex((ln) => ln.id === n.id)
    const totalHeight = layer.length * (NODE_HEIGHT + LAYER_GAP)
    const startY = -totalHeight / 2
    return {
      ...n,
      position: {
        x: d * LAYER_WIDTH,
        y: startY + idx * (NODE_HEIGHT + LAYER_GAP) + NODE_HEIGHT / 2,
      },
    }
  })

  return result
}

// ── Helpers ──

function getNestedPosition(
  meta: Record<string, unknown>,
): { x: number; y: number } {
  const pos = meta?.position as { x: number; y: number } | undefined
  if (pos && typeof pos.x === 'number' && typeof pos.y === 'number') {
    return { x: pos.x, y: pos.y }
  }
  // Default position — will be auto-laid-out by the editor
  return { x: 0, y: 0 }
}
