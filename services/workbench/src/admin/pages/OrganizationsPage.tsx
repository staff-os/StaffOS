// OrganizationsPage.tsx — 管理端「机构管理」页
// 机构是组织架构（单位/部门层级 + 人员归属），不是租户：业务资源仍走各自的成员制。
// 左侧机构树 + 右侧详情，支持新建、改名、移动父级、删除。
// source 非 local 的机构由外部权威源（ebp）同步维护，名称/编码/层级在本地只读。
import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Building2, Plus, Pencil, Trash2, X, Loader2, ChevronRight, ChevronDown, Users,
} from 'lucide-react'
import { Btn, Modal } from '@/agentos/primitives'
import { Input, Textarea, Select, EmptyState, ConfirmDialog, Badge, toast } from '../ui'
import { PageHeader, PageContainer, LoadingState, InfoRow, formatDateTime } from '../ui/pageUtils'
import {
  organizationApi,
  type Organization,
  type OrganizationNode,
  type OrganizationPayload,
} from '../api'
import { collectOrgIds, findOrgNode, flattenOrgOptions, toSelectOptions } from '../orgTreeUtils'

interface EditState {
  mode: 'create' | 'edit'
  org?: Organization
  parentId: string | null
}

export function OrganizationsPage() {
  const [loading, setLoading] = useState(true)
  const [tree, setTree] = useState<OrganizationNode[]>([])
  const [expanded, setExpanded] = useState<Set<string>>(new Set())
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [editing, setEditing] = useState<EditState | null>(null)
  const [confirmRemove, setConfirmRemove] = useState<Organization | null>(null)
  const [removing, setRemoving] = useState(false)

  const load = useCallback(async (keepSelection = true) => {
    setLoading(true)
    try {
      const res = await organizationApi.getTree()
      const next = res.data
      setTree(next)
      // 首次加载默认展开全部，之后保留用户的展开状态
      setExpanded((prev) => (prev.size === 0 ? new Set(collectOrgIds(next)) : prev))
      if (!keepSelection || !next.length) setSelectedId(next[0]?.id ?? null)
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '加载机构失败')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void load(false) }, [load])

  const selected = useMemo(
    () => (selectedId ? findOrgNode(tree, selectedId) : null),
    [tree, selectedId],
  )

  function toggle(id: string) {
    setExpanded((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  async function handleRemove() {
    if (!confirmRemove) return
    setRemoving(true)
    try {
      await organizationApi.remove(confirmRemove.id)
      toast.success('机构已删除')
      setConfirmRemove(null)
      if (selectedId === confirmRemove.id) setSelectedId(null)
      await load()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '删除机构失败')
    } finally {
      setRemoving(false)
    }
  }

  return (
    <PageContainer>
      <PageHeader
        icon={<Building2 size={20} style={{ color: 'var(--ink-600)' }} />}
        title="机构管理"
        description="维护单位与部门的层级结构，人员归属以此为准"
        actions={
          <Btn variant="primary" size="md" onClick={() => setEditing({ mode: 'create', parentId: null })}>
            <Plus size={16} /> 新建机构
          </Btn>
        }
      />

      {loading ? (
        <LoadingState />
      ) : tree.length === 0 ? (
        <EmptyState
          icon={Building2}
          title="暂无机构"
          description="先建一个顶级机构，再往下拆分部门"
          action={
            <Btn variant="primary" size="md" onClick={() => setEditing({ mode: 'create', parentId: null })}>
              <Plus size={16} /> 新建机构
            </Btn>
          }
        />
      ) : (
        <div style={{ display: 'flex', gap: 16, alignItems: 'flex-start' }}>
          {/* 左：机构树 */}
          <div
            style={{
              width: 320, flex: 'none', border: '1px solid var(--line-2)',
              borderRadius: 10, background: '#fff', padding: 8, maxHeight: '70vh',
              overflowY: 'auto',
            }}
          >
            {tree.map((node) => (
              <OrgTreeNode
                key={node.id}
                node={node}
                depth={0}
                expanded={expanded}
                selectedId={selectedId}
                onToggle={toggle}
                onSelect={setSelectedId}
              />
            ))}
          </div>

          {/* 右：详情 */}
          <div
            style={{
              flex: 1, minWidth: 0, border: '1px solid var(--line-2)',
              borderRadius: 10, background: '#fff', padding: 20,
            }}
          >
            {selected ? (
              <OrgDetail
                org={selected}
                onAddChild={() => setEditing({ mode: 'create', parentId: selected.id })}
                onEdit={() => setEditing({ mode: 'edit', org: selected, parentId: selected.parent_id })}
                onRemove={() => setConfirmRemove(selected)}
              />
            ) : (
              <div style={{ color: 'var(--ink-400)', fontSize: 14, padding: '40px 0', textAlign: 'center' }}>
                从左侧选择一个机构查看详情
              </div>
            )}
          </div>
        </div>
      )}

      {editing && (
        <OrgEditModal
          state={editing}
          tree={tree}
          onClose={() => setEditing(null)}
          onSaved={async (org) => {
            setEditing(null)
            setSelectedId(org.id)
            setExpanded((prev) => new Set([...prev, org.id]))
            await load()
          }}
        />
      )}

      <ConfirmDialog
        open={!!confirmRemove}
        danger
        title="删除机构"
        message={
          <>
            确认删除机构「{confirmRemove?.name}」？
            <div style={{ marginTop: 6, fontSize: 12.5, color: 'var(--ink-400)' }}>
              机构下还有下级机构或在册人员时无法删除，请先调整归属。
            </div>
          </>
        }
        confirmLabel={removing ? '删除中...' : '删除'}
        onConfirm={handleRemove}
        onCancel={() => setConfirmRemove(null)}
      />
    </PageContainer>
  )
}

function OrgTreeNode({
  node, depth, expanded, selectedId, onToggle, onSelect,
}: {
  node: OrganizationNode
  depth: number
  expanded: Set<string>
  selectedId: string | null
  onToggle: (id: string) => void
  onSelect: (id: string) => void
}) {
  const hasChildren = node.children.length > 0
  const isOpen = expanded.has(node.id)
  const active = selectedId === node.id

  return (
    <div>
      <div
        onClick={() => onSelect(node.id)}
        style={{
          display: 'flex', alignItems: 'center', gap: 4,
          padding: '6px 8px', paddingLeft: 8 + depth * 16,
          borderRadius: 8, cursor: 'pointer',
          background: active ? 'var(--active)' : 'transparent',
        }}
        onMouseEnter={(e) => { if (!active) e.currentTarget.style.background = 'var(--hover)' }}
        onMouseLeave={(e) => { if (!active) e.currentTarget.style.background = 'transparent' }}
      >
        <button
          onClick={(e) => { e.stopPropagation(); if (hasChildren) onToggle(node.id) }}
          style={{
            border: 'none', background: 'transparent', padding: 0, width: 16, height: 16,
            display: 'flex', alignItems: 'center', justifyContent: 'center',
            cursor: hasChildren ? 'pointer' : 'default', color: 'var(--ink-400)', flex: 'none',
          }}
        >
          {hasChildren ? (isOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />) : null}
        </button>
        <span
          style={{
            fontSize: 13.5, fontWeight: active ? 600 : 500, color: 'var(--ink-900)',
            flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap',
          }}
        >
          {node.name}
        </span>
        {node.source !== 'local' && <Badge tone="info">同步</Badge>}
        {node.member_count > 0 && (
          <span style={{ fontSize: 12, color: 'var(--ink-400)', flex: 'none' }}>
            {node.member_count}
          </span>
        )}
      </div>
      {isOpen && node.children.map((child) => (
        <OrgTreeNode
          key={child.id}
          node={child}
          depth={depth + 1}
          expanded={expanded}
          selectedId={selectedId}
          onToggle={onToggle}
          onSelect={onSelect}
        />
      ))}
    </div>
  )
}

function OrgDetail({
  org, onAddChild, onEdit, onRemove,
}: {
  org: OrganizationNode
  onAddChild: () => void
  onEdit: () => void
  onRemove: () => void
}) {
  const external = org.source !== 'local'
  return (
    <div>
      <div style={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', gap: 12, marginBottom: 18 }}>
        <div style={{ minWidth: 0 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <span style={{ fontSize: 16, fontWeight: 600 }}>{org.name}</span>
            {external && <Badge tone="info">ebp 同步</Badge>}
          </div>
          {org.description && (
            <div style={{ fontSize: 13, color: 'var(--ink-400)', marginTop: 4 }}>{org.description}</div>
          )}
        </div>
        <div style={{ display: 'flex', gap: 8, flex: 'none' }}>
          <Btn variant="ghost" size="sm" onClick={onAddChild}><Plus size={15} /> 下级机构</Btn>
          <Btn variant="ghost" size="sm" onClick={onEdit}><Pencil size={15} /> 编辑</Btn>
          <Btn variant="ghost" size="sm" onClick={onRemove}><Trash2 size={15} /> 删除</Btn>
        </div>
      </div>

      <InfoRow label="机构别名">{org.alias || '-'}</InfoRow>
      <InfoRow label="机构编码">{org.code || '-'}</InfoRow>
      <InfoRow label="职级">{org.job_grade || '-'}</InfoRow>
      <InfoRow label="层级">第 {org.level} 级</InfoRow>
      <InfoRow label="下级机构">{org.children.length} 个</InfoRow>
      <InfoRow label="直属人员">
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
          <Users size={14} style={{ color: 'var(--ink-400)' }} />
          {org.member_count} 人
        </span>
      </InfoRow>
      <InfoRow label="数据来源">
        {external ? `外部同步（${org.source}）` : '本地维护'}
      </InfoRow>
      {external && (
        <>
          <InfoRow label="外部 ID">{org.external_id || '-'}</InfoRow>
          <InfoRow label="最近同步">{formatDateTime(org.last_synced_at)}</InfoRow>
        </>
      )}
      <InfoRow label="创建时间">{formatDateTime(org.created_at)}</InfoRow>
    </div>
  )
}

function OrgEditModal({
  state, tree, onClose, onSaved,
}: {
  state: EditState
  tree: OrganizationNode[]
  onClose: () => void
  onSaved: (org: Organization) => void | Promise<void>
}) {
  const isEdit = state.mode === 'edit'
  const org = state.org
  const external = !!org && org.source !== 'local'

  const [name, setName] = useState(org?.name ?? '')
  const [alias, setAlias] = useState(org?.alias ?? '')
  const [code, setCode] = useState(org?.code ?? '')
  const [jobGrade, setJobGrade] = useState(org?.job_grade ?? '')
  const [description, setDescription] = useState(org?.description ?? '')
  const [parentId, setParentId] = useState(state.parentId ?? '')
  const [saving, setSaving] = useState(false)

  // 编辑时不能把机构挂到自己或自己的子孙下，选项里直接摘掉整棵子树
  const parentOptions = useMemo(
    () => [
      { value: '', label: '（顶级机构）' },
      ...toSelectOptions(flattenOrgOptions(tree, 0, isEdit ? org?.id : undefined)),
    ],
    [tree, isEdit, org?.id],
  )

  async function handleSave() {
    if (!name.trim()) {
      toast.error('机构名称不能为空')
      return
    }
    setSaving(true)
    try {
      // 外部托管机构只下发本地仍可改的字段：后端见到 name/code/parent_id 就整单拒绝，
      // 哪怕值没变（PATCH 靠字段是否出现来判断「有没有要改层级」）。
      const payload: OrganizationPayload = external ? {
        alias: alias.trim() || null,
        job_grade: jobGrade.trim() || null,
        description: description.trim() || null,
      } : {
        name: name.trim(),
        alias: alias.trim() || null,
        code: code.trim() || null,
        job_grade: jobGrade.trim() || null,
        description: description.trim() || null,
        parent_id: parentId || null,
      }
      const res = isEdit && org
        ? await organizationApi.update(org.id, payload)
        : await organizationApi.create(payload)
      toast.success(isEdit ? '机构已更新' : '机构已创建')
      await onSaved(res.data)
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '保存机构失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal open onClose={onClose} width={460}>
      <div style={{ padding: 24 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 18 }}>
          <span style={{ fontSize: 16, fontWeight: 600 }}>{isEdit ? '编辑机构' : '新建机构'}</span>
          <button onClick={onClose} style={closeBtnStyle}><X size={18} /></button>
        </div>

        {external && (
          <div style={noticeStyle}>
            该机构由外部系统同步维护，名称、编码与上级机构请在源系统修改。
          </div>
        )}

        <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
          <div>
            <label style={labelStyle}>机构名称 *</label>
            <Input value={name} onChange={setName} placeholder="如：技术部" disabled={external} />
          </div>
          <div>
            <label style={labelStyle}>上级机构</label>
            <Select
              value={parentId}
              onChange={setParentId}
              options={parentOptions}
              disabled={external}
              style={{ height: 38 }}
            />
          </div>
          <div>
            <label style={labelStyle}>机构别名</label>
            <Input value={alias} onChange={setAlias} placeholder="选填" />
          </div>
          <div>
            <label style={labelStyle}>机构编码</label>
            <Input value={code} onChange={setCode} placeholder="选填" disabled={external} />
          </div>
          <div>
            <label style={labelStyle}>职级</label>
            <Input value={jobGrade} onChange={setJobGrade} placeholder="选填，如：处级" />
          </div>
          <div>
            <label style={labelStyle}>描述</label>
            <Textarea value={description} onChange={setDescription} placeholder="选填" rows={3} />
          </div>
        </div>

        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 20 }}>
          <Btn variant="ghost" size="md" onClick={onClose}>取消</Btn>
          <Btn variant="primary" size="md" onClick={handleSave} disabled={saving || !name.trim()}>
            {saving && <Loader2 size={16} style={{ animation: 'ncb-spin .9s linear infinite' }} />}
            保存
          </Btn>
        </div>
      </div>
    </Modal>
  )
}

const labelStyle = {
  display: 'block', fontSize: 12.5, color: 'var(--ink-500)', marginBottom: 6,
} as const

const closeBtnStyle = {
  border: 'none', background: 'transparent', cursor: 'pointer', color: 'var(--ink-400)',
} as const

const noticeStyle = {
  padding: '9px 12px', borderRadius: 8, background: 'var(--hover)',
  fontSize: 12.5, color: 'var(--ink-600)', marginBottom: 14,
} as const
