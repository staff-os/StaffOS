// GroupSidebar.tsx — 群组侧边栏：任务 / 产物 / 文件。
// 与单聊侧边栏（chat.tsx 的 ChatSidebar）视觉一致，但数据全部来自群组（workspace）
// 的持久化接口，刷新不丢：
//   任务 → GET/POST /workspaces/{id}/blackboard/tasks（workspace_tasks 表，
//          与 portal 办公室的任务看板同源；agent 也能通过黑板工具读写）
//   产物 → 父组件从群聊消息的 agent_file 附件聚合后传入（落在 workspace_messages）
//   文件 → GET /workspaces/{id}/blackboard/files（blackboard_files 表，对象存储）
// 任务/文件的变更由 GroupChatView 的 SSE 转成 reloadKey 递增触发重拉。
import { useEffect, useMemo, useRef, useState } from 'react'
import { Icon } from '../icons'
import { Avatar, Badge, Btn, MenuItem, Popover } from '../primitives'
import { saveBlob } from '../chat'
import { fmtBytes } from '../adapters'
import { api } from '@/lib/api'
import type { Agent } from '../data'

/** 后端 TaskInfo（schemas/workspace.py）里侧边栏用得到的字段。 */
export interface GroupTask {
  id: string
  title: string
  description?: string | null
  status: string
  priority: string
  assignee_instance_id?: string | null
  assignee_name?: string | null
  deadline?: string | null
  /** 已归档任务的 status 会被后端归一成 done，只有这个字段能区分。 */
  archived_at?: string | null
}

/** 群聊消息里的 agent 产物附件（tunnel adapter 落库的 agent_file）。 */
export interface GroupArtifact {
  id: string
  name: string
  size?: number
  contentType?: string | null
  url: string
}

/** 后端共享文件条目（blackboard files）。 */
interface SharedFile {
  id: string
  name: string
  is_directory: boolean
  file_size: number
  content_type: string
  uploader_name: string
}

interface MyPermissions {
  is_admin?: boolean
  permissions?: string[]
}

type SideTab = 'task' | 'art' | 'file'

/** 可手动切换的任务状态（archived 只能经归档接口进入，不在此列）。 */
const TASK_STATUSES = ['pending', 'in_progress', 'done', 'blocked', 'failed']

const STATUS_META: Record<string, { label: string; tone: 'default' | 'ok' | 'run' | 'info' | 'danger' }> = {
  pending: { label: '待办', tone: 'default' },
  in_progress: { label: '进行中', tone: 'run' },
  done: { label: '完成', tone: 'ok' },
  blocked: { label: '受阻', tone: 'info' },
  failed: { label: '失败', tone: 'danger' },
  archived: { label: '已归档', tone: 'default' },
}

const PRIORITY_LABEL: Record<string, string> = {
  low: '低',
  medium: '中',
  high: '高',
  urgent: '紧急',
}

/** ISO 时间 → 「7-29 14:30」；无值或非法返回空串。 */
function fmtTime(iso?: string | null): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getMonth() + 1}-${d.getDate()} ${p(d.getHours())}:${p(d.getMinutes())}`
}

export function GroupSidebar({
  workspaceId,
  members,
  artifacts,
  taskReloadKey,
  fileReloadKey,
  onClose,
}: {
  workspaceId: string
  members: Agent[]
  artifacts: GroupArtifact[]
  taskReloadKey: number
  fileReloadKey: number
  onClose: () => void
}) {
  const [tab, setTab] = useState<SideTab>('task')
  const [tasks, setTasks] = useState<GroupTask[]>([])
  const [tasksLoading, setTasksLoading] = useState(true)
  const [canEdit, setCanEdit] = useState(false)
  // 已归档任务默认收起，避免完成的活堆在列表里。
  const [showArchived, setShowArchived] = useState(false)
  // 文件浏览状态放在这一层，tab 上的计数才能随目录内容一起更新。
  const [filePath, setFilePath] = useState('/')
  const [files, setFiles] = useState<SharedFile[]>([])
  const [filesLoading, setFilesLoading] = useState(true)

  // showArchived 会随请求参数一起变，用 ref 让 loadTasks 始终读到最新值。
  const showArchivedRef = useRef(showArchived)
  showArchivedRef.current = showArchived

  const loadTasks = async () => {
    try {
      const { data } = await api.get<GroupTask[]>(
        `/workspaces/${workspaceId}/blackboard/tasks?exclude_archived=${showArchivedRef.current ? 'false' : 'true'}`,
      )
      setTasks(data || [])
    } catch {
      /* 保留上一次结果 */
    } finally {
      setTasksLoading(false)
    }
  }

  // 切换群组 / 切换归档过滤 → 重拉任务。
  useEffect(() => {
    setTasksLoading(true)
    setTasks([])
    void loadTasks()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [workspaceId, showArchived])

  useEffect(() => {
    setFilePath('/')
  }, [workspaceId])

  // 抽屉重开时 key 可能已非 0，挂载那次由上面的 effect 负责，这里跳过，
  // 否则会对同一份任务发两次请求。
  const taskKeyMounted = useRef(false)
  useEffect(() => {
    if (!taskKeyMounted.current) {
      taskKeyMounted.current = true
      return
    }
    void loadTasks()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [taskReloadKey])

  // 共享文件：切目录 / 切群组 / SSE 文件事件都重拉。
  useEffect(() => {
    let alive = true
    setFilesLoading(true)
    void (async () => {
      try {
        const { data } = await api.get<SharedFile[]>(
          `/workspaces/${workspaceId}/blackboard/files?parent_path=${encodeURIComponent(filePath)}`,
        )
        if (alive) setFiles(data || [])
      } catch {
        if (alive) setFiles([])
      } finally {
        if (alive) setFilesLoading(false)
      }
    })()
    return () => {
      alive = false
    }
  }, [workspaceId, filePath, fileReloadKey])

  // 无 edit_blackboard 权限的成员创建任务会被后端 403，提前隐藏入口。
  useEffect(() => {
    let alive = true
    setCanEdit(false)
    void (async () => {
      try {
        const { data } = await api.get<MyPermissions>(`/workspaces/${workspaceId}/my-permissions`)
        if (!alive) return
        setCanEdit(!!data?.is_admin || (data?.permissions || []).includes('edit_blackboard'))
      } catch {
        /* 拿不到权限就当作不可编辑 */
      }
    })()
    return () => {
      alive = false
    }
  }, [workspaceId])

  const tabs: { id: SideTab; label: string; n: number }[] = [
    { id: 'task', label: '任务', n: tasks.length },
    { id: 'art', label: '产物', n: artifacts.length },
    { id: 'file', label: '文件', n: files.length },
  ]

  return (
    <div style={{ height: '100%', display: 'flex', flexDirection: 'column', background: '#fff' }}>
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          gap: 4,
          padding: '12px 12px 10px',
          borderBottom: '1px solid var(--line)',
        }}
      >
        <div style={{ display: 'flex', gap: 2, background: 'var(--hover)', borderRadius: 9, padding: 3, flex: 1 }}>
          {tabs.map((t) => (
            <button
              key={t.id}
              onClick={() => setTab(t.id)}
              style={{
                flex: 1,
                height: 30,
                border: 'none',
                borderRadius: 7,
                cursor: 'pointer',
                fontSize: 12.5,
                fontWeight: 500,
                background: tab === t.id ? '#fff' : 'transparent',
                color: tab === t.id ? 'var(--ink-900)' : 'var(--ink-500)',
                boxShadow: tab === t.id ? 'var(--shadow-sm)' : 'none',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                gap: 5,
              }}
            >
              {t.label}
              {t.n > 0 && (
                <span className="mono" style={{ fontSize: 10, color: 'var(--ink-400)' }}>
                  {t.n}
                </span>
              )}
            </button>
          ))}
        </div>
        <button
          onClick={onClose}
          title="收起"
          style={{
            border: 'none',
            background: 'transparent',
            color: 'var(--ink-400)',
            padding: 6,
            borderRadius: 7,
            display: 'flex',
            cursor: 'pointer',
          }}
        >
          <Icon.Close size={16} />
        </button>
      </div>

      <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', padding: 14 }}>
        {tab === 'task' && (
          <TasksTab
            workspaceId={workspaceId}
            tasks={tasks}
            loading={tasksLoading}
            members={members}
            canEdit={canEdit}
            showArchived={showArchived}
            onToggleArchived={() => setShowArchived((v) => !v)}
            onChanged={loadTasks}
          />
        )}
        {tab === 'art' && <ArtifactsTab artifacts={artifacts} />}
        {tab === 'file' && (
          <FilesTab
            workspaceId={workspaceId}
            files={files}
            loading={filesLoading}
            path={filePath}
            onNavigate={setFilePath}
          />
        )}
      </div>
    </div>
  )
}

function EmptyHint({ text }: { text: string }) {
  return <div style={{ padding: '40px 8px', textAlign: 'center', fontSize: 12.5, color: 'var(--ink-400)' }}>{text}</div>
}

/* ── 任务 ── */

function TasksTab({
  workspaceId,
  tasks,
  loading,
  members,
  canEdit,
  showArchived,
  onToggleArchived,
  onChanged,
}: {
  workspaceId: string
  tasks: GroupTask[]
  loading: boolean
  members: Agent[]
  canEdit: boolean
  showArchived: boolean
  onToggleArchived: () => void
  onChanged: () => Promise<void>
}) {
  const [formOpen, setFormOpen] = useState(false)
  const memberById = useMemo(() => new Map(members.map((m) => [m.id, m])), [members])

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
      {canEdit &&
        (formOpen ? (
          <NewTaskForm
            workspaceId={workspaceId}
            members={members}
            onCancel={() => setFormOpen(false)}
            onCreated={async () => {
              setFormOpen(false)
              await onChanged()
            }}
          />
        ) : (
          <button
            onClick={() => setFormOpen(true)}
            style={{
              width: '100%',
              padding: '9px 0',
              border: '1px dashed var(--line-2)',
              borderRadius: 11,
              background: 'transparent',
              color: 'var(--ink-600)',
              cursor: 'pointer',
              fontSize: 13,
              display: 'inline-flex',
              alignItems: 'center',
              justifyContent: 'center',
              gap: 6,
            }}
          >
            <Icon.Plus size={15} /> 新建任务
          </button>
        ))}

      <button
        onClick={onToggleArchived}
        style={{
          alignSelf: 'flex-end',
          border: 'none',
          background: 'transparent',
          color: showArchived ? 'var(--ink-700)' : 'var(--ink-400)',
          cursor: 'pointer',
          fontSize: 11.5,
          padding: '2px 4px',
          display: 'inline-flex',
          alignItems: 'center',
          gap: 5,
        }}
      >
        <Icon.Book size={13} />
        {showArchived ? '隐藏已归档' : '显示已归档'}
      </button>

      {loading ? (
        <EmptyHint text="加载中…" />
      ) : tasks.length === 0 ? (
        <EmptyHint text="暂无任务" />
      ) : (
        tasks.map((t) => (
          <TaskCard
            key={t.id}
            workspaceId={workspaceId}
            task={t}
            agent={t.assignee_instance_id ? memberById.get(t.assignee_instance_id) : undefined}
            members={members}
            canEdit={canEdit}
            onChanged={onChanged}
          />
        ))
      )}
    </div>
  )
}

function TaskCard({
  workspaceId,
  task,
  agent,
  members,
  canEdit,
  onChanged,
}: {
  workspaceId: string
  task: GroupTask
  agent?: Agent
  members: Agent[]
  canEdit: boolean
  onChanged: () => Promise<void>
}) {
  const [statusOpen, setStatusOpen] = useState(false)
  const [assignOpen, setAssignOpen] = useState(false)
  const [menuOpen, setMenuOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const statusRef = useRef<HTMLButtonElement>(null)
  const assignRef = useRef<HTMLButtonElement>(null)
  const menuRef = useRef<HTMLButtonElement>(null)

  // 后端把已归档任务对外呈现为 done，只有 archived_at 能区分二者。
  const archived = !!task.archived_at
  const st = archived ? STATUS_META.archived : STATUS_META[task.status] || STATUS_META.pending
  const deadline = fmtTime(task.deadline)
  const assignee = task.assignee_name || (agent ? agent.name : '')
  // 归档任务是终态，改状态/指派入口一并关掉，避免改了却看不到效果。
  const editable = canEdit && !archived

  const mutate = async (fn: () => Promise<unknown>) => {
    if (busy) return
    setBusy(true)
    try {
      await fn()
      await onChanged()
    } catch {
      /* 失败保持原样；SSE / 下次重拉会以服务端为准 */
    } finally {
      setBusy(false)
    }
  }

  const setStatus = (status: string) => {
    setStatusOpen(false)
    if (status === task.status) return
    void mutate(() => api.put(`/workspaces/${workspaceId}/blackboard/tasks/${task.id}`, { status }))
  }
  const setAssignee = (assigneeId: string) => {
    setAssignOpen(false)
    if (assigneeId === (task.assignee_instance_id || '')) return
    void mutate(() =>
      api.put(`/workspaces/${workspaceId}/blackboard/tasks/${task.id}`, { assignee_id: assigneeId || null }),
    )
  }
  const archive = () => {
    setMenuOpen(false)
    void mutate(() => api.post(`/workspaces/${workspaceId}/blackboard/tasks/${task.id}/archive`))
  }

  return (
    <div
      style={{
        border: '1px solid var(--line-2)',
        borderRadius: 11,
        padding: 12,
        background: '#fff',
        opacity: archived ? 0.62 : busy ? 0.7 : 1,
        transition: 'opacity .15s',
      }}
    >
      <div style={{ display: 'flex', alignItems: 'flex-start', gap: 8 }}>
        <div style={{ flex: 1, minWidth: 0, fontSize: 13.5, fontWeight: 500, lineHeight: 1.4, color: 'var(--ink-900)' }}>
          {task.title}
        </div>
        {canEdit && !archived && (
          <button
            ref={menuRef}
            onClick={() => setMenuOpen((o) => !o)}
            title="更多操作"
            style={{
              border: 'none',
              background: 'transparent',
              color: 'var(--ink-400)',
              padding: 3,
              borderRadius: 6,
              display: 'flex',
              cursor: 'pointer',
              flex: 'none',
            }}
          >
            <Icon.Dots size={16} />
          </button>
        )}
      </div>

      {task.description && (
        <div
          style={{
            fontSize: 12,
            color: 'var(--ink-500)',
            lineHeight: 1.5,
            marginTop: 4,
            display: '-webkit-box',
            WebkitLineClamp: 2,
            WebkitBoxOrient: 'vertical',
            overflow: 'hidden',
          }}
        >
          {task.description}
        </div>
      )}

      <div style={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 8, marginTop: 8 }}>
        {editable ? (
          <button
            ref={statusRef}
            onClick={() => setStatusOpen((o) => !o)}
            title="修改状态"
            style={{
              border: 'none',
              background: 'transparent',
              padding: 0,
              cursor: 'pointer',
              display: 'inline-flex',
              alignItems: 'center',
              gap: 2,
            }}
          >
            <Badge tone={st.tone}>{st.label}</Badge>
            <Icon.Chevron size={13} style={{ color: 'var(--ink-400)' }} />
          </button>
        ) : (
          <Badge tone={st.tone}>{st.label}</Badge>
        )}
        {task.priority && task.priority !== 'medium' && (
          <Badge tone={task.priority === 'urgent' ? 'danger' : 'default'}>
            {PRIORITY_LABEL[task.priority] || task.priority}
          </Badge>
        )}
        {deadline && (
          <span className="mono" style={{ fontSize: 11, color: 'var(--ink-400)' }}>
            截止 {deadline}
          </span>
        )}
      </div>

      {(assignee || editable) && (
        <div style={{ marginTop: 9 }}>
          <button
            ref={assignRef}
            onClick={editable ? () => setAssignOpen((o) => !o) : undefined}
            disabled={!editable}
            title={editable ? '指派负责人' : undefined}
            style={{
              border: 'none',
              background: 'transparent',
              padding: 0,
              display: 'inline-flex',
              alignItems: 'center',
              gap: 7,
              cursor: editable ? 'pointer' : 'default',
            }}
          >
            {agent ? (
              <Avatar agent={agent} size={20} radius={6} />
            ) : (
              <span
                style={{
                  width: 20,
                  height: 20,
                  borderRadius: 6,
                  background: 'var(--hover)',
                  display: 'inline-flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  flex: 'none',
                }}
              >
                <Icon.Agent size={12} style={{ color: 'var(--ink-500)' }} />
              </span>
            )}
            <span style={{ fontSize: 11.5, color: assignee ? 'var(--ink-500)' : 'var(--ink-400)' }}>
              {assignee || '未指派'}
            </span>
          </button>
        </div>
      )}

      <Popover open={statusOpen} onClose={() => setStatusOpen(false)} anchorRef={statusRef} width={168} offset={6}>
        {TASK_STATUSES.map((s) => (
          <MenuItem
            key={s}
            label={STATUS_META[s].label}
            active={s === task.status}
            right={s === task.status ? <Icon.Check size={15} style={{ color: 'var(--ok)' }} /> : undefined}
            onClick={() => setStatus(s)}
          />
        ))}
      </Popover>

      <Popover open={assignOpen} onClose={() => setAssignOpen(false)} anchorRef={assignRef} width={240} offset={6}>
        <MenuItem
          icon="User"
          label="不指派"
          active={!task.assignee_instance_id}
          onClick={() => setAssignee('')}
        />
        {members.map((m) => (
          <div
            key={m.id}
            onClick={() => setAssignee(m.id)}
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: 9,
              padding: '8px 9px',
              borderRadius: 8,
              cursor: 'pointer',
              background: m.id === task.assignee_instance_id ? 'var(--active)' : 'transparent',
            }}
          >
            <Avatar agent={m} size={24} radius={7} />
            <span style={{ flex: 1, minWidth: 0, fontSize: 13.5, color: 'var(--ink-900)' }}>{m.name}</span>
            {m.id === task.assignee_instance_id && <Icon.Check size={15} style={{ color: 'var(--ok)' }} />}
          </div>
        ))}
      </Popover>

      <Popover open={menuOpen} onClose={() => setMenuOpen(false)} anchorRef={menuRef} align="right" width={168} offset={6}>
        <MenuItem icon="Book" label="归档任务" onClick={archive} />
      </Popover>
    </div>
  )
}

function NewTaskForm({
  workspaceId,
  members,
  onCancel,
  onCreated,
}: {
  workspaceId: string
  members: Agent[]
  onCancel: () => void
  onCreated: () => Promise<void>
}) {
  const [title, setTitle] = useState('')
  const [assigneeId, setAssigneeId] = useState<string>('')
  const [priority, setPriority] = useState('medium')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [pickOpen, setPickOpen] = useState(false)
  const pickRef = useRef<HTMLButtonElement>(null)

  const assignee = members.find((m) => m.id === assigneeId)

  const submit = async () => {
    const t = title.trim()
    if (!t || saving) return
    setSaving(true)
    setError('')
    try {
      await api.post(`/workspaces/${workspaceId}/blackboard/tasks`, {
        title: t,
        priority,
        assignee_id: assigneeId || null,
      })
      await onCreated()
    } catch (e) {
      setError(e instanceof Error ? e.message : '创建失败')
      setSaving(false)
    }
  }

  const fieldStyle = {
    width: '100%',
    border: '1px solid var(--line-2)',
    borderRadius: 9,
    background: '#fff',
    padding: '8px 10px',
    fontSize: 13,
    color: 'var(--ink-900)',
    outline: 'none',
    fontFamily: 'var(--font-sans)',
  } as const

  return (
    <div style={{ border: '1px solid var(--line-2)', borderRadius: 11, padding: 12, background: 'var(--rail)' }}>
      <input
        autoFocus
        value={title}
        onChange={(e) => setTitle(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter') { e.preventDefault(); void submit() }
          if (e.key === 'Escape') { e.preventDefault(); onCancel() }
        }}
        placeholder="任务标题"
        style={fieldStyle}
      />
      <div style={{ display: 'flex', gap: 8, marginTop: 8 }}>
        <button
          ref={pickRef}
          onClick={() => setPickOpen((o) => !o)}
          style={{
            ...fieldStyle,
            flex: 1,
            minWidth: 0,
            textAlign: 'left',
            cursor: 'pointer',
            display: 'flex',
            alignItems: 'center',
            gap: 7,
            color: assignee ? 'var(--ink-900)' : 'var(--ink-400)',
          }}
        >
          {assignee ? <Avatar agent={assignee} size={18} radius={5} /> : <Icon.User size={15} />}
          <span style={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            {assignee ? assignee.name : '不指派'}
          </span>
        </button>
        <select
          value={priority}
          onChange={(e) => setPriority(e.target.value)}
          style={{ ...fieldStyle, width: 78, flex: 'none', cursor: 'pointer' }}
        >
          <option value="low">低</option>
          <option value="medium">中</option>
          <option value="high">高</option>
          <option value="urgent">紧急</option>
        </select>
      </div>

      <Popover open={pickOpen} onClose={() => setPickOpen(false)} anchorRef={pickRef} width={240} offset={6}>
        <div
          onClick={() => { setAssigneeId(''); setPickOpen(false) }}
          style={{ display: 'flex', alignItems: 'center', gap: 9, padding: '8px 9px', borderRadius: 8, cursor: 'pointer', fontSize: 13.5 }}
        >
          <Icon.User size={17} style={{ color: 'var(--ink-500)' }} />
          不指派
        </div>
        {members.map((m) => (
          <div
            key={m.id}
            onClick={() => { setAssigneeId(m.id); setPickOpen(false) }}
            style={{ display: 'flex', alignItems: 'center', gap: 9, padding: '8px 9px', borderRadius: 8, cursor: 'pointer' }}
          >
            <Avatar agent={m} size={24} radius={7} />
            <span style={{ fontSize: 13.5, color: 'var(--ink-900)' }}>{m.name}</span>
          </div>
        ))}
      </Popover>

      {error && <div style={{ fontSize: 12, color: 'var(--danger)', marginTop: 8 }}>{error}</div>}
      <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 10 }}>
        <Btn size="sm" variant="quiet" onClick={onCancel}>
          取消
        </Btn>
        <Btn size="sm" variant="primary" onClick={submit} disabled={!title.trim() || saving}>
          {saving ? '创建中…' : '创建'}
        </Btn>
      </div>
    </div>
  )
}

/* ── 产物 ── */

function ArtifactsTab({ artifacts }: { artifacts: GroupArtifact[] }) {
  if (artifacts.length === 0) return <EmptyHint text="暂无产物" />
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      {artifacts.map((a) => (
        <FileRow
          key={a.id}
          name={a.name}
          meta={[a.size != null ? fmtBytes(a.size) : '', a.contentType || ''].filter(Boolean).join(' · ')}
          icon="Doc"
          onDownload={() => void saveBlob(a.url, a.name)}
        />
      ))}
    </div>
  )
}

/* ── 文件（群组共享文件库） ── */

function FilesTab({
  workspaceId,
  files,
  loading,
  path,
  onNavigate,
}: {
  workspaceId: string
  files: SharedFile[]
  loading: boolean
  path: string
  onNavigate: (path: string) => void
}) {
  // 共享文件存在对象存储里，先换 presigned URL 再交给浏览器下载（该链接自带鉴权）。
  const download = async (f: SharedFile) => {
    try {
      const { data } = await api.get<{ url: string }>(`/workspaces/${workspaceId}/blackboard/files/${f.id}/url`)
      if (data?.url) window.open(data.url, '_blank', 'noopener')
    } catch {
      /* 取链接失败：静默，与单聊下载失败的处理一致 */
    }
  }

  const parts = path.split('/').filter(Boolean)

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      {parts.length > 0 && (
        <div style={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 3, fontSize: 12, color: 'var(--ink-500)' }}>
          <button
            onClick={() => onNavigate('/')}
            style={{ border: 'none', background: 'transparent', color: 'var(--ink-500)', cursor: 'pointer', padding: '2px 3px', fontSize: 12 }}
          >
            根目录
          </button>
          {parts.map((p, i) => (
            <span key={`${p}-${i}`} style={{ display: 'inline-flex', alignItems: 'center', gap: 3 }}>
              <Icon.ChevronR size={13} style={{ color: 'var(--ink-300)' }} />
              <button
                onClick={() => onNavigate('/' + parts.slice(0, i + 1).join('/') + '/')}
                style={{
                  border: 'none',
                  background: 'transparent',
                  color: i === parts.length - 1 ? 'var(--ink-900)' : 'var(--ink-500)',
                  cursor: 'pointer',
                  padding: '2px 3px',
                  fontSize: 12,
                }}
              >
                {p}
              </button>
            </span>
          ))}
        </div>
      )}

      {loading ? (
        <EmptyHint text="加载中…" />
      ) : files.length === 0 ? (
        <EmptyHint text="暂无文件" />
      ) : (
        files.map((f) =>
          f.is_directory ? (
            <FileRow key={f.id} name={f.name} meta={f.uploader_name} icon="Folder" onOpen={() => onNavigate(path + f.name + '/')} />
          ) : (
            <FileRow
              key={f.id}
              name={f.name}
              meta={[fmtBytes(f.file_size), f.uploader_name].filter(Boolean).join(' · ')}
              icon="File"
              onDownload={() => void download(f)}
            />
          ),
        )
      )}
    </div>
  )
}

/* ── 共用行（产物 / 文件） ── */

function FileRow({
  name,
  meta,
  icon,
  onOpen,
  onDownload,
}: {
  name: string
  meta: string
  icon: 'Doc' | 'File' | 'Folder'
  onOpen?: () => void
  onDownload?: () => void
}) {
  const Glyph = Icon[icon]
  return (
    <div
      onClick={onOpen}
      style={{
        display: 'flex',
        alignItems: 'center',
        gap: 11,
        padding: 11,
        border: '1px solid var(--line-2)',
        borderRadius: 11,
        background: '#fff',
        cursor: onOpen ? 'pointer' : 'default',
      }}
    >
      <span
        style={{
          width: 32,
          height: 32,
          borderRadius: 8,
          background: 'var(--hover)',
          color: 'var(--ink-600)',
          display: 'inline-flex',
          alignItems: 'center',
          justifyContent: 'center',
          flex: 'none',
        }}
      >
        <Glyph size={16} />
      </span>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ fontSize: 13, fontWeight: 500, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
          {name}
        </div>
        {meta && <div className="mono" style={{ fontSize: 11, color: 'var(--ink-400)', marginTop: 2 }}>{meta}</div>}
      </div>
      {onDownload && (
        <button
          title="下载"
          onClick={(e) => { e.stopPropagation(); onDownload() }}
          style={{
            border: 'none',
            background: 'transparent',
            color: 'var(--ink-400)',
            padding: 7,
            borderRadius: 8,
            display: 'flex',
            cursor: 'pointer',
          }}
        >
          <Icon.Download size={16} />
        </button>
      )}
      {onOpen && <Icon.ChevronR size={16} style={{ color: 'var(--ink-300)', flex: 'none' }} />}
    </div>
  )
}
