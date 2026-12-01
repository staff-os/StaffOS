// SopsPage.tsx — SOP（标准操作流程）管理页面
// 列表 + 图形画布编辑器（React Flow）+ 预览/发布
import { useState, useEffect, useCallback, useRef, type CSSProperties } from 'react'
import {
  ReactFlow,
  ReactFlowProvider,
  Background,
  BackgroundVariant,
  Controls,
  MiniMap,
  addEdge,
  useNodesState,
  useEdgesState,
  type Node,
  type Edge,
  type Connection,
  type OnConnect,
} from '@xyflow/react'
import {
  Workflow,
  Plus,
  Trash2,
  Loader2,
  X,
  ArrowLeft,
  Eye,
  Rocket,
  Save,
  PanelLeftClose,
  PanelLeft,
  LayoutGrid,
} from 'lucide-react'
import { Btn, Modal } from '@/agentos/primitives'
import {
  Input,
  Textarea,
  EmptyState,
  ConfirmDialog,
  Badge,
  toast,
} from '../ui'
import {
  PageHeader,
  PageContainer,
  LoadingState,
  formatDateTime,
} from '../ui/pageUtils'
import {
  sopApi,
  type SopListItem,
  type SopInfo,
  type SopPreview,
} from '../api'
import { SopNodeCard } from '../sop/SopNodeCard'
import { SopEdgeWithLabel } from '../sop/SopEdgeWithLabel'
import { NodePropertyPanel } from '../sop/NodePropertyPanel'
import { EdgePropertyModal } from '../sop/EdgePropertyModal'
import {
  sopToFlowNodes,
  sopToFlowEdges,
  flowToSopNodes,
  flowToSopEdges,
  autoLayout,
  SOP_NODE_TYPE,
  SOP_EDGE_TYPE,
  type SopFlowNodeData,
  type SopFlowEdgeData,
} from '../sop/flowUtils'

// ── Main page ──

export function SopsPage() {
  const [loading, setLoading] = useState(false)
  const [sops, setSops] = useState<SopListItem[]>([])
  const [editingId, setEditingId] = useState<string | null>(null)
  const [showCreate, setShowCreate] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState<SopListItem | null>(null)

  const fetchSops = useCallback(async () => {
    setLoading(true)
    try {
      const res = await sopApi.list()
      setSops(res.data ?? [])
    } catch {
      setSops([])
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    fetchSops()
  }, [fetchSops])

  async function handleDelete() {
    if (!confirmDelete) return
    try {
      await sopApi.delete(confirmDelete.id)
      setSops((prev) => prev.filter((s) => s.id !== confirmDelete.id))
      toast.success('SOP 已删除')
      setConfirmDelete(null)
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '删除失败')
    }
  }

  if (editingId) {
    return (
      <SopEditor
        sopId={editingId}
        onBack={() => {
          setEditingId(null)
          fetchSops()
        }}
      />
    )
  }

  return (
    <PageContainer>
      <PageHeader
        icon={<Workflow size={20} style={{ color: 'var(--ink-600)' }} />}
        title="SOP 流程"
        description="定义标准操作流程，编译为 Skill 下发给智能体执行"
        actions={
          <Btn variant="primary" size="md" onClick={() => setShowCreate(true)}>
            <Plus size={16} /> 新建 SOP
          </Btn>
        }
      />

      {loading ? (
        <LoadingState />
      ) : sops.length === 0 ? (
        <EmptyState
          icon={Workflow}
          title="暂无 SOP"
          description="点击「新建 SOP」创建第一个标准操作流程"
        />
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          {sops.map((sop) => (
            <div
              key={sop.id}
              style={{
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                padding: '12px 16px',
                borderRadius: 10,
                border: '1px solid var(--line-2)',
                background: '#fff',
              }}
            >
              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: 10,
                  minWidth: 0,
                }}
              >
                <span style={{ fontSize: 14, fontWeight: 600 }}>
                  {sop.name}
                </span>
                <Badge tone={sop.status === 'published' ? 'ok' : 'default'}>
                  {sop.status === 'published' ? '已发布' : '草稿'}
                </Badge>
                {sop.description && (
                  <span
                    style={{
                      fontSize: 12,
                      color: 'var(--ink-400)',
                      overflow: 'hidden',
                      textOverflow: 'ellipsis',
                      whiteSpace: 'nowrap',
                      maxWidth: 280,
                    }}
                  >
                    {sop.description}
                  </span>
                )}
              </div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
                <span style={{ fontSize: 12, color: 'var(--ink-400)' }}>
                  {sop.node_count} 节点
                </span>
                <span style={{ fontSize: 12, color: 'var(--ink-400)' }}>
                  {formatDateTime(sop.updated_at)}
                </span>
                <button
                  onClick={() => setEditingId(sop.id)}
                  style={actionBtnStyle}
                  title="编辑"
                >
                  <Eye size={15} />
                </button>
                <button
                  onClick={() => setConfirmDelete(sop)}
                  style={{ ...actionBtnStyle, color: 'var(--danger)' }}
                  title="删除"
                >
                  <Trash2 size={15} />
                </button>
              </div>
            </div>
          ))}
        </div>
      )}

      <CreateSopModal
        open={showCreate}
        onClose={() => setShowCreate(false)}
        onCreated={(id) => {
          setShowCreate(false)
          setEditingId(id)
        }}
      />

      <ConfirmDialog
        open={!!confirmDelete}
        title="删除 SOP"
        danger
        message={
          <>
            确定要删除 SOP <strong>{confirmDelete?.name}</strong> 吗？已发布的
            Skill 也会一并删除。
          </>
        }
        confirmLabel="删除"
        onConfirm={handleDelete}
        onCancel={() => setConfirmDelete(null)}
      />
    </PageContainer>
  )
}

// ── Create SOP modal ──

function CreateSopModal({
  open,
  onClose,
  onCreated,
}: {
  open: boolean
  onClose: () => void
  onCreated: (id: string) => void
}) {
  const [name, setName] = useState('')
  const [slug, setSlug] = useState('')
  const [description, setDescription] = useState('')
  const [creating, setCreating] = useState(false)

  function generateSlug(s: string) {
    return s
      .toLowerCase()
      .replace(/[^a-z0-9\u4e00-\u9fff]+/g, '-')
      .replace(/^-+|-+$/g, '')
      .slice(0, 64)
  }

  async function handleCreate() {
    if (!name.trim() || !slug.trim()) return
    setCreating(true)
    try {
      const res = await sopApi.create({
        name: name.trim(),
        slug: slug.trim(),
        description: description.trim() || null,
        nodes: [],
        edges: [],
      })
      toast.success('SOP 创建成功')
      onCreated(res.data!.id)
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '创建失败')
    } finally {
      setCreating(false)
    }
  }

  return (
    <Modal open={open} onClose={onClose} width={460}>
      <div style={{ padding: 24 }}>
        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            marginBottom: 20,
          }}
        >
          <span style={{ fontSize: 16, fontWeight: 600 }}>新建 SOP</span>
          <button
            onClick={onClose}
            style={{
              border: 'none',
              background: 'transparent',
              cursor: 'pointer',
              color: 'var(--ink-400)',
            }}
          >
            <X size={18} />
          </button>
        </div>

        <div style={{ marginBottom: 16 }}>
          <label style={labelStyle}>名称</label>
          <Input
            value={name}
            onChange={(v) => {
              setName(v)
              setSlug(generateSlug(v))
            }}
            placeholder="如：客户咨询处理流程"
          />
        </div>
        <div style={{ marginBottom: 16 }}>
          <label style={labelStyle}>Slug</label>
          <Input
            value={slug}
            onChange={setSlug}
            placeholder="如：customer-inquiry"
          />
        </div>
        <div style={{ marginBottom: 16 }}>
          <label style={labelStyle}>描述</label>
          <Textarea
            value={description}
            onChange={setDescription}
            rows={2}
            placeholder="可选，描述这个 SOP 的用途"
          />
        </div>

        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
          <Btn variant="ghost" size="md" onClick={onClose}>
            取消
          </Btn>
          <Btn
            variant="primary"
            size="md"
            onClick={handleCreate}
            disabled={!name.trim() || !slug.trim() || creating}
          >
            {creating ? (
              <Loader2
                size={16}
                style={{ animation: 'ncb-spin .9s linear infinite' }}
              />
            ) : null}
            创建
          </Btn>
        </div>
      </div>
    </Modal>
  )
}

// ── SOP Editor (Graph Canvas) ──

function SopEditor({
  sopId,
  onBack,
}: {
  sopId: string
  onBack: () => void
}) {
  return (
    <ReactFlowProvider>
      <SopEditorInner sopId={sopId} onBack={onBack} />
    </ReactFlowProvider>
  )
}

function SopEditorInner({
  sopId,
  onBack,
}: {
  sopId: string
  onBack: () => void
}) {
  const [loading, setLoading] = useState(true)
  const [sop, setSop] = useState<SopInfo | null>(null)
  const [saving, setSaving] = useState(false)
  const [previewOpen, setPreviewOpen] = useState(false)
  const [previewData, setPreviewData] = useState<SopPreview | null>(null)
  const [previewLoading, setPreviewLoading] = useState(false)
  const [publishing, setPublishing] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)

  // React Flow state
  const [nodes, setNodes, onNodesChange] = useNodesState<Node>([])
  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>([])

  // Panel/modal state
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null)
  const [selectedEdgeId, setSelectedEdgeId] = useState<string | null>(null)
  const [showInfoPanel, setShowInfoPanel] = useState(true)

  // Basic info local state
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [triggerIntents, setTriggerIntents] = useState('')
  const [goal, setGoal] = useState('')
  const [requiredInfo, setRequiredInfo] = useState('')
  const [startNodeId, setStartNodeId] = useState('')
  const [terminalNodeIds, setTerminalNodeIds] = useState('')

  // Track if nodes were positioned from saved data
  const positionedRef = useRef(false)

  const fetchSop = useCallback(async () => {
    setLoading(true)
    try {
      const res = await sopApi.get(sopId)
      const data = res.data ?? null
      setSop(data)
      if (data) {
        setName(data.name)
        setDescription(data.description ?? '')
        setTriggerIntents(data.trigger_intents.join('\n'))
        setGoal(data.goal.join('\n'))
        setRequiredInfo(data.required_info.join('\n'))
        setStartNodeId(data.start_node_id ?? '')
        setTerminalNodeIds(data.terminal_node_ids.join(', '))

        const flowNodes = sopToFlowNodes(data)
        const flowEdges = sopToFlowEdges(data)

        // Check if any nodes have saved positions
        const hasPositions = flowNodes.some(
          (n) => n.position.x !== 0 || n.position.y !== 0,
        )
        if (!hasPositions && flowNodes.length > 0) {
          const laidOut = autoLayout(flowNodes, flowEdges)
          setNodes(laidOut)
        } else {
          setNodes(flowNodes)
        }
        setEdges(flowEdges)
        positionedRef.current = hasPositions
      }
    } catch {
      setSop(null)
    } finally {
      setLoading(false)
    }
  }, [sopId, setNodes, setEdges])

  useEffect(() => {
    fetchSop()
  }, [fetchSop])

  // ── Node/edge custom event handlers ──

  useEffect(() => {
    function onNodeDuplicate(e: Event) {
      const detail = (e as CustomEvent).detail as { nodeId: string }
      const src = nodes.find((n) => n.id === detail.nodeId)
      if (!src) return
      const srcData = src.data as unknown as SopFlowNodeData
      const newId = `node_${Date.now()}`
      const newNode: Node = {
        id: newId,
        type: SOP_NODE_TYPE,
        position: {
          x: src.position.x + 40,
          y: src.position.y + 40,
        },
        data: {
          ...srcData,
          node_id: newId,
          name: `${srcData.name} (副本)`,
          expected_user_info: [...srcData.expected_user_info],
          allowed_actions: [...srcData.allowed_actions],
          knowledge_scope: { ...srcData.knowledge_scope },
          retry_policy: { ...srcData.retry_policy },
          extra_metadata: {},
          _index: nodes.length,
        },
      }
      setNodes((prev) => [...prev, newNode])
    }

    function onNodeDelete(e: Event) {
      const detail = (e as CustomEvent).detail as { nodeId: string }
      setNodes((prev) => prev.filter((n) => n.id !== detail.nodeId))
      setEdges((prev) =>
        prev.filter(
          (e) => e.source !== detail.nodeId && e.target !== detail.nodeId,
        ),
      )
      if (selectedNodeId === detail.nodeId) {
        setSelectedNodeId(null)
      }
    }

    function onEdgeClick(e: Event) {
      const detail = (e as CustomEvent).detail as { edgeId: string }
      setSelectedEdgeId(detail.edgeId)
    }

    document.addEventListener('sop-node-duplicate', onNodeDuplicate)
    document.addEventListener('sop-node-delete', onNodeDelete)
    document.addEventListener('sop-edge-click', onEdgeClick)
    return () => {
      document.removeEventListener('sop-node-duplicate', onNodeDuplicate)
      document.removeEventListener('sop-node-delete', onNodeDelete)
      document.removeEventListener('sop-edge-click', onEdgeClick)
    }
  }, [nodes, selectedNodeId, setNodes, setEdges])

  // ── React Flow handlers ──

  const onConnect = useCallback<OnConnect>(
    (connection: Connection) => {
      const newEdge: Edge = {
        ...connection,
        id: `edge-${connection.source}-${connection.target}`,
        type: SOP_EDGE_TYPE,
        label: '',
        data: {
          condition: null,
          priority: 0,
          label: null,
          source_node_id: connection.source,
          next_node_id: connection.target,
        },
      }
      setEdges((eds) => addEdge(newEdge, eds))
    },
    [setEdges],
  )

  const onNodeClick = useCallback(
    (_: unknown, node: Node) => {
      setSelectedNodeId(node.id)
    },
    [],
  )

  const onEdgeClick = useCallback(
    (_: unknown, edge: Edge) => {
      setSelectedEdgeId(edge.id)
    },
    [],
  )

  const onPaneClick = useCallback(() => {
    setSelectedNodeId(null)
    setSelectedEdgeId(null)
  }, [])

  // ── Node/edge manipulation ──

  function addNode() {
    const id = `node_${Date.now()}`
    const newNode: Node = {
      id,
      type: SOP_NODE_TYPE,
      position: {
        x: Math.random() * 200 + 100,
        y: Math.random() * 200 + 100,
      },
      data: {
        node_id: id,
        type: 'collect_info',
        name: '新节点',
        instruction: null,
        optional: false,
        condition: null,
        expected_user_info: [],
        allowed_actions: [],
        knowledge_scope: {},
        retry_policy: {},
        extra_metadata: {},
        _index: nodes.length,
      },
    }
    setNodes((prev) => [...prev, newNode])
  }

  function updateNodeData(nodeId: string, field: string, value: unknown) {
    setNodes((prev) =>
      prev.map((n) => {
        if (n.id !== nodeId) return n
        const data = { ...n.data } as Record<string, unknown>
        data[field] = value
        // If node_id changes, also update the node's id
        if (field === 'node_id' && typeof value === 'string') {
          return { ...n, id: value, data }
        }
        return { ...n, data }
      }),
    )
  }

  function deleteNode(nodeId: string) {
    setNodes((prev) => prev.filter((n) => n.id !== nodeId))
    setEdges((prev) =>
      prev.filter((e) => e.source !== nodeId && e.target !== nodeId),
    )
    setSelectedNodeId(null)
  }

  function updateEdgeData(edgeId: string, field: string, value: unknown) {
    setEdges((prev) =>
      prev.map((e) => {
        if (e.id !== edgeId) return e
        const data = { ...(e.data ?? {}) } as Record<string, unknown>
        data[field] = value
        // Update label for display
        const d = data as SopFlowEdgeData
        const displayLabel = d.condition ?? d.label ?? ''
        return { ...e, data, label: displayLabel, animated: !!d.condition }
      }),
    )
  }

  function deleteEdge(edgeId: string) {
    setEdges((prev) => prev.filter((e) => e.id !== edgeId))
    setSelectedEdgeId(null)
  }

  function handleAutoLayout() {
    setNodes((prev) => autoLayout(prev, edges))
  }

  // ── Save / preview / publish ──

  function parseLines(s: string): string[] {
    return s.split('\n').map((l) => l.trim()).filter(Boolean)
  }

  function parseList(s: string): string[] {
    return s.split(',').map((l) => l.trim()).filter(Boolean)
  }

  function buildUpdatePayload() {
    return {
      name: name.trim() || undefined,
      description: description.trim() || null,
      trigger_intents: parseLines(triggerIntents),
      goal: parseLines(goal),
      required_info: parseLines(requiredInfo),
      start_node_id: startNodeId.trim() || null,
      terminal_node_ids: parseList(terminalNodeIds),
      nodes: flowToSopNodes(nodes),
      edges: flowToSopEdges(edges),
    }
  }

  async function handleSave() {
    if (!sop) return
    setSaving(true)
    try {
      await sopApi.update(sopId, buildUpdatePayload())
      toast.success('保存成功')
      await fetchSop()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '保存失败')
    } finally {
      setSaving(false)
    }
  }

  async function handlePreview() {
    if (!sop) return
    setSaving(true)
    try {
      await sopApi.update(sopId, buildUpdatePayload())
      await fetchSop()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '保存失败，无法预览')
      setSaving(false)
      return
    } finally {
      setSaving(false)
    }

    setPreviewLoading(true)
    setPreviewOpen(true)
    try {
      const res = await sopApi.preview(sopId)
      setPreviewData(res.data ?? null)
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '预览失败')
    } finally {
      setPreviewLoading(false)
    }
  }

  async function handlePublish() {
    if (!sop) return
    setPublishing(true)
    try {
      await sopApi.update(sopId, buildUpdatePayload())
      await sopApi.publish(sopId)
      toast.success('SOP 发布成功，已编译为 Skill')
      await fetchSop()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '发布失败')
    } finally {
      setPublishing(false)
    }
  }

  // ── Render ──

  if (loading) {
    return (
      <PageContainer>
        <LoadingState />
      </PageContainer>
    )
  }

  if (!sop) {
    return (
      <PageContainer>
        <EmptyState
          icon={Workflow}
          title="SOP 不存在"
          description="该 SOP 可能已被删除"
        />
      </PageContainer>
    )
  }

  const selectedNode = nodes.find((n) => n.id === selectedNodeId)
  const selectedEdge = edges.find((e) => e.id === selectedEdgeId)

  const nodeTypes = { [SOP_NODE_TYPE]: SopNodeCard }
  const edgeTypes = { [SOP_EDGE_TYPE]: SopEdgeWithLabel }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', height: '100vh' }}>
      {/* Top bar */}
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          padding: '10px 20px',
          borderBottom: '1px solid var(--border)',
          background: 'var(--panel)',
          flex: 'none',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <button onClick={onBack} style={backBtnStyle}>
            <ArrowLeft size={18} />
          </button>
          <span style={{ fontSize: 18, fontWeight: 600 }}>{sop.name}</span>
          <Badge tone={sop.status === 'published' ? 'ok' : 'default'}>
            {sop.status === 'published' ? '已发布' : '草稿'}
          </Badge>
          <span style={{ fontSize: 12, color: 'var(--text-2)' }}>
            v{sop.version}
          </span>
        </div>
        <div style={{ display: 'flex', gap: 8 }}>
          <Btn variant="ghost" size="md" onClick={handlePreview}>
            <Eye size={15} /> 预览
          </Btn>
          <Btn
            variant="subtle"
            size="md"
            onClick={handleSave}
            disabled={saving || publishing}
          >
            {saving ? (
              <Loader2
                size={15}
                style={{ animation: 'ncb-spin .9s linear infinite' }}
              />
            ) : (
              <Save size={15} />
            )}
            保存
          </Btn>
          <Btn
            variant="primary"
            size="md"
            onClick={handlePublish}
            disabled={saving || publishing || nodes.length === 0}
          >
            {publishing ? (
              <Loader2
                size={15}
                style={{ animation: 'ncb-spin .9s linear infinite' }}
              />
            ) : (
              <Rocket size={15} />
            )}
            发布
          </Btn>
        </div>
      </div>

      {/* Main content: sidebar + canvas */}
      <div style={{ display: 'flex', flex: 1, overflow: 'hidden' }}>
        {/* Left sidebar: basic info */}
        {showInfoPanel && (
          <div
            style={{
              width: 280,
              flex: 'none',
              borderRight: '1px solid var(--border)',
              background: 'var(--panel)',
              overflowY: 'auto',
              padding: 16,
            }}
          >
            <div
              style={{
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'center',
                marginBottom: 14,
              }}
            >
              <span style={{ fontSize: 14, fontWeight: 600 }}>基本信息</span>
              <button
                onClick={() => setShowInfoPanel(false)}
                style={{
                  border: 'none',
                  background: 'transparent',
                  cursor: 'pointer',
                  color: 'var(--text-2)',
                }}
                title="折叠面板"
              >
                <PanelLeftClose size={16} />
              </button>
            </div>

            <div style={{ marginBottom: 12 }}>
              <label style={labelStyle}>名称</label>
              <Input value={name} onChange={setName} placeholder="SOP 名称" />
            </div>
            <div style={{ marginBottom: 12 }}>
              <label style={labelStyle}>Slug</label>
              <Input value={sop.slug} onChange={() => {}} disabled />
            </div>
            <div style={{ marginBottom: 12 }}>
              <label style={labelStyle}>描述</label>
              <Textarea
                value={description}
                onChange={setDescription}
                rows={2}
                placeholder="SOP 的用途描述"
              />
            </div>
            <div style={{ marginBottom: 12 }}>
              <label style={labelStyle}>触发意图（每行一个）</label>
              <Textarea
                value={triggerIntents}
                onChange={setTriggerIntents}
                rows={3}
                placeholder={'如：\n咨询产品\n反馈问题'}
              />
            </div>
            <div style={{ marginBottom: 12 }}>
              <label style={labelStyle}>目标（每行一个）</label>
              <Textarea
                value={goal}
                onChange={setGoal}
                rows={3}
                placeholder={'如：\n收集用户联系方式\n解决用户问题'}
              />
            </div>
            <div style={{ marginBottom: 12 }}>
              <label style={labelStyle}>需要的信息（每行一个）</label>
              <Textarea
                value={requiredInfo}
                onChange={setRequiredInfo}
                rows={2}
                placeholder={'如：\nuser_name\nuser_phone'}
              />
            </div>
            <div style={{ marginBottom: 12 }}>
              <label style={labelStyle}>起始节点 ID</label>
              <Input
                value={startNodeId}
                onChange={setStartNodeId}
                placeholder="如：node_1"
              />
            </div>
            <div style={{ marginBottom: 12 }}>
              <label style={labelStyle}>终止节点 ID（逗号分隔）</label>
              <Input
                value={terminalNodeIds}
                onChange={setTerminalNodeIds}
                placeholder="如：node_3, node_4"
              />
            </div>

            {/* Danger zone */}
            <div
              style={{
                marginTop: 20,
                padding: '10px 12px',
                borderRadius: 8,
                border: '1px solid var(--danger)',
                background: 'var(--panel-2)',
              }}
            >
              <div
                style={{
                  fontSize: 13,
                  fontWeight: 500,
                  color: 'var(--danger)',
                  marginBottom: 4,
                }}
              >
                删除此 SOP
              </div>
              <div style={{ fontSize: 12, color: 'var(--text-2)' }}>
                删除后不可恢复，已编译的 Skill 也会一并删除
              </div>
              <Btn
                variant="ghost"
                size="sm"
                onClick={() => setConfirmDelete(true)}
                style={{
                  color: 'var(--danger)',
                  borderColor: 'var(--danger)',
                  marginTop: 8,
                }}
              >
                <Trash2 size={14} /> 删除
              </Btn>
            </div>
          </div>
        )}

        {/* Canvas area */}
        <div style={{ flex: 1, position: 'relative' }}>
          {/* Canvas toolbar */}
          <div className="sop-canvas-toolbar">
            {!showInfoPanel && (
              <button
                onClick={() => setShowInfoPanel(true)}
                style={{
                  border: 'none',
                  background: 'transparent',
                  cursor: 'pointer',
                  color: 'var(--text-2)',
                  display: 'flex',
                  alignItems: 'center',
                }}
                title="展开基本信息"
              >
                <PanelLeft size={16} />
              </button>
            )}
            <button
              onClick={addNode}
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: 4,
                border: '1px solid var(--border)',
                background: 'var(--panel)',
                borderRadius: 6,
                padding: '4px 10px',
                fontSize: 12,
                fontWeight: 500,
                color: 'var(--text-1)',
                cursor: 'pointer',
              }}
            >
              <Plus size={13} /> 添加节点
            </button>
            <button
              onClick={handleAutoLayout}
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: 4,
                border: '1px solid var(--border)',
                background: 'var(--panel)',
                borderRadius: 6,
                padding: '4px 10px',
                fontSize: 12,
                fontWeight: 500,
                color: 'var(--text-1)',
                cursor: 'pointer',
              }}
            >
              <LayoutGrid size={13} /> 自动布局
            </button>
            <span
              style={{
                fontSize: 11,
                color: 'var(--text-3)',
                marginLeft: 4,
              }}
            >
              {nodes.length} 节点 / {edges.length} 边
            </span>
          </div>

          {/* React Flow canvas */}
          <ReactFlow
            nodes={nodes}
            edges={edges}
            onNodesChange={onNodesChange}
            onEdgesChange={onEdgesChange}
            onConnect={onConnect}
            onNodeClick={onNodeClick}
            onEdgeClick={onEdgeClick}
            onPaneClick={onPaneClick}
            nodeTypes={nodeTypes}
            edgeTypes={edgeTypes}
            fitView
            fitViewOptions={{ padding: 0.2 }}
            minZoom={0.2}
            maxZoom={2}
            defaultEdgeOptions={{
              type: SOP_EDGE_TYPE,
            }}
          >
            <Background
              variant={BackgroundVariant.Dots}
              gap={16}
              size={1}
              color="var(--border)"
            />
            <Controls showInteractive={false} />
            <MiniMap
              nodeColor={() => 'var(--accent)'}
              maskColor="rgba(0, 0, 0, 0.08)"
              style={{ width: 140, height: 100 }}
              pannable
              zoomable
            />
          </ReactFlow>
        </div>
      </div>

      {/* Node property panel */}
      {selectedNode && (
        <NodePropertyPanel
          nodeId={selectedNode.id}
          data={selectedNode.data as unknown as SopFlowNodeData}
          onUpdate={(field, value) =>
            updateNodeData(selectedNode.id, field, value)
          }
          onDelete={() => deleteNode(selectedNode.id)}
          onClose={() => setSelectedNodeId(null)}
        />
      )}

      {/* Edge property modal */}
      <EdgePropertyModal
        open={!!selectedEdge}
        edgeData={selectedEdge?.data as SopFlowEdgeData | null}
        onUpdate={(field, value) =>
          selectedEdge && updateEdgeData(selectedEdge.id, field, value)
        }
        onDelete={() => selectedEdge && deleteEdge(selectedEdge.id)}
        onClose={() => setSelectedEdgeId(null)}
      />

      {/* Preview modal */}
      <Modal
        open={previewOpen}
        onClose={() => setPreviewOpen(false)}
        width={720}
      >
        <div style={{ padding: 24 }}>
          <div
            style={{
              display: 'flex',
              justifyContent: 'space-between',
              alignItems: 'center',
              marginBottom: 16,
            }}
          >
            <span style={{ fontSize: 16, fontWeight: 600 }}>
              编译预览 (SKILL.md)
            </span>
            <button
              onClick={() => setPreviewOpen(false)}
              style={{
                border: 'none',
                background: 'transparent',
                cursor: 'pointer',
                color: 'var(--ink-400)',
              }}
            >
              <X size={18} />
            </button>
          </div>
          {previewLoading ? (
            <div style={{ padding: 40, textAlign: 'center' }}>
              <Loader2
                size={20}
                style={{
                  animation: 'ncb-spin .9s linear infinite',
                  color: 'var(--ink-400)',
                }}
              />
            </div>
          ) : previewData ? (
            <>
              <div
                style={{
                  fontSize: 12,
                  color: 'var(--ink-400)',
                  marginBottom: 8,
                }}
              >
                {previewData.short_description}
              </div>
              <pre
                style={{
                  fontSize: 12,
                  fontFamily: 'var(--font-mono)',
                  whiteSpace: 'pre-wrap',
                  wordBreak: 'break-word',
                  maxHeight: '60vh',
                  overflowY: 'auto',
                  padding: 16,
                  borderRadius: 10,
                  border: '1px solid var(--line-2)',
                  background: 'var(--rail)',
                  margin: 0,
                }}
              >
                {previewData.skill_md}
              </pre>
            </>
          ) : (
            <div style={{ padding: 40, textAlign: 'center', color: 'var(--ink-400)' }}>
              预览不可用
            </div>
          )}
        </div>
      </Modal>

      {/* Delete confirm */}
      <ConfirmDialog
        open={confirmDelete}
        title="删除 SOP"
        danger
        message={
          <>
            确定要删除 SOP <strong>{sop.name}</strong> 吗？已发布的 Skill 也会一并删除。
          </>
        }
        confirmLabel="删除"
        onConfirm={async () => {
          try {
            await sopApi.delete(sopId)
            toast.success('SOP 已删除')
            setConfirmDelete(false)
            onBack()
          } catch (e) {
            toast.error(e instanceof Error ? e.message : '删除失败')
          }
        }}
        onCancel={() => setConfirmDelete(false)}
      />
    </div>
  )
}

// ── Styles ──

const labelStyle: CSSProperties = {
  fontSize: 12,
  fontWeight: 500,
  color: 'var(--text-2)',
  marginBottom: 4,
  display: 'block',
}

const actionBtnStyle: CSSProperties = {
  width: 30,
  height: 30,
  borderRadius: 7,
  border: '1px solid var(--line-2)',
  background: 'transparent',
  cursor: 'pointer',
  display: 'flex',
  alignItems: 'center',
  justifyContent: 'center',
  color: 'var(--ink-500)',
  flex: 'none',
}

const backBtnStyle: CSSProperties = {
  border: '1px solid var(--line-2)',
  background: 'transparent',
  cursor: 'pointer',
  borderRadius: 8,
  width: 32,
  height: 32,
  display: 'flex',
  alignItems: 'center',
  justifyContent: 'center',
  color: 'var(--text-1)',
  flex: 'none',
}
