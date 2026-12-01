// ProjectsPage.tsx — 管理端「项目」页
// 项目是全站的资源隔离边界（工作台左上角切换的工作空间），这里做增删改查与成员维护。
// 资源归属由资源自身决定，这里只提供只读概览，不做手动关联。
import { useEffect, useState } from 'react'
import { FolderKanban, Plus, Pencil, Trash2, Users, Eye, X, Loader2, UserPlus } from 'lucide-react'
import { Btn } from '@/agentos/primitives'
import { Input, Textarea, Select, Table, ConfirmDialog, EmptyState, Badge, toast } from '../ui'
import { type TableColumn } from '../ui'
import { PageHeader, PageContainer, LoadingState, formatDateTime } from '../ui/pageUtils'
import { userApi, type UserInfo } from '../api'
import {
  projectApi,
  PROJECT_STATUS_LABEL,
  type Project,
  type ProjectMember,
  type ProjectOverview,
  type ProjectStatus,
} from '@/lib/projectApi'

const STATUS_OPTIONS = (Object.keys(PROJECT_STATUS_LABEL) as ProjectStatus[]).map((v) => ({
  value: v,
  label: PROJECT_STATUS_LABEL[v],
}))

const PROJECT_ROLE_OPTIONS = [
  { value: 'admin', label: '管理员' },
  { value: 'member', label: '成员' },
  { value: 'viewer', label: '只读' },
]

export function ProjectsPage() {
  const [loading, setLoading] = useState(true)
  const [projects, setProjects] = useState<Project[]>([])
  const [editing, setEditing] = useState<Project | 'new' | null>(null)
  const [confirmRemove, setConfirmRemove] = useState<Project | null>(null)
  const [removing, setRemoving] = useState(false)
  const [membersFor, setMembersFor] = useState<Project | null>(null)
  const [overviewFor, setOverviewFor] = useState<Project | null>(null)

  const load = async () => {
    setLoading(true)
    try {
      const res = await projectApi.list({ page_size: 100 })
      setProjects(res.data ?? [])
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '加载项目失败')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    void load()
  }, [])

  async function handleRemove() {
    if (!confirmRemove) return
    setRemoving(true)
    try {
      await projectApi.remove(confirmRemove.id)
      toast.success('项目已删除，名下资源已迁回默认项目')
      setConfirmRemove(null)
      await load()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '删除项目失败')
    } finally {
      setRemoving(false)
    }
  }

  const columns: TableColumn<Project>[] = [
    {
      key: 'title',
      title: '项目',
      render: (p) => (
        <div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontWeight: 500 }}>
            {p.title}
            {p.is_default && <Badge tone="info">默认</Badge>}
          </div>
          {p.description && (
            <div style={{ fontSize: 12, color: 'var(--ink-400)' }}>{p.description}</div>
          )}
        </div>
      ),
    },
    {
      key: 'status',
      title: '状态',
      width: 90,
      render: (p) => <span style={{ fontSize: 13 }}>{PROJECT_STATUS_LABEL[p.status]}</span>,
    },
    {
      key: 'members',
      title: '成员',
      width: 80,
      render: (p) => (
        <span style={{ fontSize: 13, color: 'var(--ink-500)' }}>
          {p.is_default ? '全组织' : p.member_count}
        </span>
      ),
    },
    {
      key: 'resources',
      title: '资源',
      width: 190,
      render: (p) => (
        <span style={{ fontSize: 12, color: 'var(--ink-500)' }}>
          智能体 {p.instance_count} · 知识库 {p.kb_count} · 会话 {p.session_count}
        </span>
      ),
    },
    {
      key: 'created',
      title: '创建时间',
      width: 140,
      render: (p) => (
        <span style={{ fontSize: 12, color: 'var(--ink-500)' }}>{formatDateTime(p.created_at)}</span>
      ),
    },
    {
      key: 'actions',
      title: '操作',
      width: 140,
      align: 'right',
      render: (p) => (
        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 6 }}>
          <IconBtn title="概览" onClick={() => setOverviewFor(p)}><Eye size={14} /></IconBtn>
          <IconBtn
            title={p.is_default ? '默认项目对全组织可见，无需维护成员' : '成员'}
            disabled={p.is_default}
            onClick={() => setMembersFor(p)}
          >
            <Users size={14} />
          </IconBtn>
          <IconBtn title="编辑" onClick={() => setEditing(p)}><Pencil size={14} /></IconBtn>
          <IconBtn
            title={p.is_default ? '默认项目不可删除' : '删除'}
            disabled={p.is_default}
            onClick={() => setConfirmRemove(p)}
          >
            <Trash2 size={14} />
          </IconBtn>
        </div>
      ),
    },
  ]

  return (
    <PageContainer>
      <PageHeader
        icon={<FolderKanban size={20} style={{ color: 'var(--ink-600)' }} />}
        title="项目"
        description="项目是组织内的资源隔离边界，成员在工作台左上角切换；默认项目对全组织可见"
        actions={
          <Btn variant="primary" size="md" onClick={() => setEditing('new')}>
            <Plus size={16} /> 新建项目
          </Btn>
        }
      />

      {loading ? (
        <LoadingState />
      ) : projects.length === 0 ? (
        <EmptyState icon={FolderKanban} title="暂无项目" description="点击「新建项目」创建隔离的工作空间" />
      ) : (
        <Table columns={columns} data={projects} rowKey={(p) => p.id} />
      )}

      {editing && (
        <ProjectDialog
          project={editing === 'new' ? null : editing}
          onClose={() => setEditing(null)}
          onSaved={() => {
            setEditing(null)
            void load()
          }}
        />
      )}

      {membersFor && (
        <MembersDrawer project={membersFor} onClose={() => { setMembersFor(null); void load() }} />
      )}

      {overviewFor && <OverviewDrawer project={overviewFor} onClose={() => setOverviewFor(null)} />}

      <ConfirmDialog
        open={!!confirmRemove}
        title="删除项目"
        danger
        message={
          <>
            确定删除项目 <strong>{confirmRemove?.title}</strong> 吗？
            名下的智能体、知识库、会话与案例会迁回默认项目，不会被删除。
          </>
        }
        confirmLabel={removing ? '删除中…' : '删除'}
        onConfirm={handleRemove}
        onCancel={() => setConfirmRemove(null)}
      />
    </PageContainer>
  )
}

function IconBtn({ title, disabled, onClick, children }: {
  title: string
  disabled?: boolean
  onClick: () => void
  children: React.ReactNode
}) {
  return (
    <button
      title={title}
      disabled={disabled}
      onClick={onClick}
      style={{
        width: 30, height: 30, borderRadius: 7, border: '1px solid var(--line-2)',
        background: 'transparent', cursor: disabled ? 'not-allowed' : 'pointer',
        display: 'flex', alignItems: 'center', justifyContent: 'center',
        color: disabled ? 'var(--ink-300)' : 'var(--ink-500)',
      }}
    >
      {children}
    </button>
  )
}

// ── 新建 / 编辑 ───────────────────────────────────────────

function ProjectDialog({ project, onClose, onSaved }: {
  project: Project | null
  onClose: () => void
  onSaved: () => void
}) {
  const [title, setTitle] = useState(project?.title ?? '')
  const [description, setDescription] = useState(project?.description ?? '')
  const [objective, setObjective] = useState(project?.objective ?? '')
  const [status, setStatus] = useState<ProjectStatus>(project?.status ?? 'active')
  const [saving, setSaving] = useState(false)

  const submit = async () => {
    const t = title.trim()
    if (!t) {
      toast.error('请填写项目名称')
      return
    }
    setSaving(true)
    try {
      if (project) {
        // 默认项目的状态受后端保护（不可归档），这里也不下发。
        await projectApi.update(project.id, {
          title: t,
          description: description.trim(),
          objective: objective.trim(),
          ...(project.is_default ? {} : { status }),
        })
        toast.success('项目已更新')
      } else {
        await projectApi.create({ title: t, description: description.trim(), objective: objective.trim() })
        toast.success('项目已创建')
      }
      onSaved()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '保存失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Overlay onClose={onClose} width={460} title={project ? '编辑项目' : '新建项目'}>
      <div style={{ padding: 20, display: 'flex', flexDirection: 'column', gap: 14 }}>
        <Field label="项目名称">
          <Input value={title} onChange={setTitle} placeholder="例如：Q3 安全审计" />
        </Field>
        <Field label="项目描述">
          <Textarea value={description} onChange={setDescription} rows={2} placeholder="一句话说明项目背景" />
        </Field>
        <Field label="项目目标">
          <Textarea value={objective} onChange={setObjective} rows={3} placeholder="项目要达成的目标" />
        </Field>
        {project && !project.is_default && (
          <Field label="状态">
            <Select value={status} onChange={(v) => setStatus(v as ProjectStatus)} options={STATUS_OPTIONS} />
          </Field>
        )}
        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
          <Btn variant="ghost" size="md" onClick={onClose}>取消</Btn>
          <Btn variant="primary" size="md" disabled={saving} onClick={() => void submit()}>
            {saving && <Loader2 size={16} style={{ animation: 'ncb-spin .9s linear infinite' }} />}
            保存
          </Btn>
        </div>
      </div>
    </Overlay>
  )
}

// ── 成员管理 ──────────────────────────────────────────────

function MembersDrawer({ project, onClose }: {
  project: Project
  onClose: () => void
}) {
  const [loading, setLoading] = useState(true)
  const [members, setMembers] = useState<ProjectMember[]>([])
  // 候选池是全站用户。只有超管能读 /auth/users，普通管理员拿不到就退化成空列表，
  // 已有成员的角色调整与移除仍可用。
  const [allUsers, setAllUsers] = useState<UserInfo[]>([])
  const [addUserId, setAddUserId] = useState('')
  const [addRole, setAddRole] = useState('member')
  const [busy, setBusy] = useState(false)

  const load = async () => {
    setLoading(true)
    try {
      const [pm, us] = await Promise.all([
        projectApi.members.list(project.id),
        userApi.list().catch(() => ({ data: [] as UserInfo[] })),
      ])
      setMembers(pm.data ?? [])
      setAllUsers(us.data ?? [])
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '加载成员失败')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    void load()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [project.id])

  const joined = new Set(members.map((m) => m.user_id))
  const candidates = allUsers
    .filter((u) => !joined.has(u.id))
    .map((u) => ({ value: u.id, label: u.name || u.email || u.id }))

  const add = async () => {
    if (!addUserId) return
    setBusy(true)
    try {
      await projectApi.members.add(project.id, { user_id: addUserId, role: addRole })
      setAddUserId('')
      await load()
      toast.success('成员已添加')
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '添加成员失败')
    } finally {
      setBusy(false)
    }
  }

  const changeRole = async (m: ProjectMember, role: string) => {
    try {
      await projectApi.members.updateRole(project.id, m.user_id, role)
      await load()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '更新角色失败')
    }
  }

  const remove = async (m: ProjectMember) => {
    try {
      await projectApi.members.remove(project.id, m.user_id)
      await load()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '移除成员失败')
    }
  }

  return (
    <Overlay onClose={onClose} width={520} title={`${project.title} · 成员`}>
      <div style={{ padding: 20 }}>
        <div style={{ display: 'flex', gap: 8, marginBottom: 16 }}>
          <div style={{ flex: 1 }}>
            <Select
              value={addUserId}
              onChange={setAddUserId}
              options={[{ value: '', label: candidates.length ? '选择用户…' : '没有可添加的用户' }, ...candidates]}
            />
          </div>
          <div style={{ width: 110 }}>
            <Select value={addRole} onChange={setAddRole} options={PROJECT_ROLE_OPTIONS} />
          </div>
          <Btn variant="primary" size="md" disabled={!addUserId || busy} onClick={() => void add()}>
            <UserPlus size={15} /> 添加
          </Btn>
        </div>

        {loading ? (
          <LoadingState />
        ) : members.length === 0 ? (
          <EmptyState icon={Users} title="暂无成员" description="项目 owner 与平台管理员始终可访问，无需添加" />
        ) : (
          <div>
            {members.map((m) => (
              <div
                key={m.id}
                style={{
                  display: 'flex', alignItems: 'center', gap: 8,
                  padding: '8px 0', borderBottom: '1px solid var(--line)',
                }}
              >
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div style={{ fontSize: 13, fontWeight: 500 }}>{m.user_name || m.user_id}</div>
                  <div style={{ fontSize: 12, color: 'var(--ink-400)' }}>{m.user_email || '——'}</div>
                </div>
                {m.role === 'owner' ? (
                  <span style={{ fontSize: 12, color: 'var(--ink-500)', width: 110, textAlign: 'center' }}>
                    负责人
                  </span>
                ) : (
                  <div style={{ width: 110 }}>
                    <Select
                      value={m.role}
                      onChange={(v) => void changeRole(m, v)}
                      options={PROJECT_ROLE_OPTIONS}
                      style={{ height: 30, fontSize: 12 }}
                    />
                  </div>
                )}
                <IconBtn
                  title={m.role === 'owner' ? '负责人不可移除' : '移除'}
                  disabled={m.role === 'owner'}
                  onClick={() => void remove(m)}
                >
                  <Trash2 size={14} />
                </IconBtn>
              </div>
            ))}
          </div>
        )}
      </div>
    </Overlay>
  )
}

// ── 只读概览 ──────────────────────────────────────────────

function OverviewDrawer({ project, onClose }: { project: Project; onClose: () => void }) {
  const [data, setData] = useState<ProjectOverview | null>(null)
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    ;(async () => {
      setLoading(true)
      try {
        const res = await projectApi.overview(project.id)
        setData(res.data)
      } catch (e) {
        toast.error(e instanceof Error ? e.message : '加载概览失败')
      } finally {
        setLoading(false)
      }
    })()
  }, [project.id])

  return (
    <Overlay onClose={onClose} width={560} title={`${project.title} · 概览`}>
      <div style={{ padding: 20 }}>
        {loading || !data ? (
          <LoadingState />
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
            {data.objective && (
              <Section title="项目目标">
                <div style={{ fontSize: 13, color: 'var(--ink-700)', lineHeight: 1.6 }}>{data.objective}</div>
              </Section>
            )}
            <Section title={`智能体（${data.instances.length}）`}>
              <NameList names={data.instances.map((i) => i.name)} empty="本项目暂无智能体" />
            </Section>
            <Section title={`知识库（${data.knowledge_bases.length}）`}>
              <NameList
                names={data.knowledge_bases.map((k) => (k.visibility === 'global' ? `${k.name}（组织公开）` : k.name))}
                empty="本项目暂无知识库"
              />
            </Section>
            <Section title="其他">
              <div style={{ fontSize: 13, color: 'var(--ink-600)' }}>
                会话 {data.session_count} · 案例 {data.case_count} · 决策 {data.decision_count} · 交付物 {data.deliverable_count}
              </div>
            </Section>
          </div>
        )}
      </div>
    </Overlay>
  )
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div>
      <div style={{ fontSize: 12.5, fontWeight: 600, color: 'var(--ink-500)', marginBottom: 8 }}>{title}</div>
      {children}
    </div>
  )
}

function NameList({ names, empty }: { names: string[]; empty: string }) {
  if (!names.length) return <div style={{ fontSize: 13, color: 'var(--ink-400)' }}>{empty}</div>
  return (
    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
      {names.map((n) => (
        <span
          key={n}
          style={{
            fontSize: 12.5, padding: '3px 8px', borderRadius: 6,
            background: 'var(--hover)', color: 'var(--ink-700)',
          }}
        >
          {n}
        </span>
      ))}
    </div>
  )
}

// ── 通用弹层 ──────────────────────────────────────────────

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <label style={{ fontSize: 13, fontWeight: 500, color: 'var(--ink-700)', marginBottom: 6, display: 'block' }}>
        {label}
      </label>
      {children}
    </div>
  )
}

function Overlay({ title, width, onClose, children }: {
  title: string
  width: number
  onClose: () => void
  children: React.ReactNode
}) {
  return (
    <div
      onMouseDown={onClose}
      style={{
        position: 'fixed', inset: 0, zIndex: 300,
        background: 'rgba(17,24,39,.28)', backdropFilter: 'blur(2px)',
        display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 24,
      }}
    >
      <div
        onMouseDown={(e) => e.stopPropagation()}
        className="ncb-pop"
        style={{
          width, maxWidth: '100%', maxHeight: '100%', overflowY: 'auto',
          background: '#fff', borderRadius: 16,
          boxShadow: 'var(--shadow-lg)', border: '1px solid var(--line-2)',
        }}
      >
        <div style={{
          padding: '18px 20px', borderBottom: '1px solid var(--line)',
          display: 'flex', alignItems: 'center', justifyContent: 'space-between',
        }}>
          <span style={{ fontSize: 16, fontWeight: 600 }}>{title}</span>
          <button onClick={onClose} style={{ border: 'none', background: 'transparent', cursor: 'pointer', color: 'var(--ink-400)' }}>
            <X size={18} />
          </button>
        </div>
        {children}
      </div>
    </div>
  )
}
