// UsersPage.tsx — 管理端「用户管理」页
// 账号档案的完整维护：新建、编辑、机构归属、重置密码、启停、删除。
// 可见范围由后端按机构 path 收敛，这里不做二次过滤。
// source 非 local 的账号由外部权威源（ebp）同步，姓名/邮箱/手机/机构归属在本地只读，
// 但启用状态与平台角色仍归本系统管，所以那两项不禁用。
import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Users, Plus, Pencil, Trash2, X, Loader2, Search, KeyRound, Building2, Power, Copy,
} from 'lucide-react'
import { Btn, Modal } from '@/agentos/primitives'
import {
  Input, Select, Table, Checkbox, ConfirmDialog, EmptyState, Badge, toast, type TableColumn,
} from '../ui'
import { PageHeader, PageContainer, LoadingState, formatDateTime } from '../ui/pageUtils'
import {
  organizationApi, userAdminApi,
  type AdminUser, type OrganizationNode,
} from '../api'
import { flattenOrgOptions, toSelectOptions, type OrgOption } from '../orgTreeUtils'
import { useWorkbenchStore } from '@/store/workbench'

const PAGE_SIZE = 20

const ROLE_OPTIONS = [
  { value: 'user', label: '普通成员' },
  { value: 'admin', label: '管理员' },
]

const ROLE_LABEL: Record<string, string> = {
  user: '普通成员',
  admin: '管理员',
}

const STATUS_FILTER_OPTIONS = [
  { value: '', label: '全部状态' },
  { value: 'active', label: '已启用' },
  { value: 'inactive', label: '已禁用' },
]

export function UsersPage() {
  const currentUser = useWorkbenchStore((s) => s.currentUser)
  const viewerIsSuperAdmin = currentUser?.is_super_admin ?? false

  const [loading, setLoading] = useState(true)
  const [users, setUsers] = useState<AdminUser[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [tree, setTree] = useState<OrganizationNode[]>([])

  const [keywordInput, setKeywordInput] = useState('')
  const [keyword, setKeyword] = useState('')
  const [orgFilter, setOrgFilter] = useState('')
  const [statusFilter, setStatusFilter] = useState('')

  const [editing, setEditing] = useState<AdminUser | 'new' | null>(null)
  const [orgFor, setOrgFor] = useState<AdminUser | null>(null)
  const [resetFor, setResetFor] = useState<AdminUser | null>(null)
  const [confirmRemove, setConfirmRemove] = useState<AdminUser | null>(null)
  const [removing, setRemoving] = useState(false)
  const [togglingId, setTogglingId] = useState<string | null>(null)

  const orgOptions = useMemo(() => flattenOrgOptions(tree), [tree])

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const res = await userAdminApi.list({
        page, page_size: PAGE_SIZE,
        keyword: keyword || undefined,
        org_id: orgFilter || undefined,
        is_active: statusFilter ? statusFilter === 'active' : undefined,
      })
      setUsers(res.data)
      setTotal(res.pagination.total)
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '加载用户失败')
    } finally {
      setLoading(false)
    }
  }, [page, keyword, orgFilter, statusFilter])

  useEffect(() => { void load() }, [load])

  useEffect(() => {
    organizationApi.getTree()
      .then((res) => setTree(res.data))
      .catch(() => { /* 机构树只用于筛选与归属，取不到不阻塞用户列表 */ })
  }, [])

  function applyKeyword() {
    setPage(1)
    setKeyword(keywordInput.trim())
  }

  async function toggleActive(user: AdminUser) {
    setTogglingId(user.id)
    try {
      await userAdminApi.update(user.id, { is_active: !user.is_active })
      toast.success(user.is_active ? '账号已禁用' : '账号已启用')
      await load()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '操作失败')
    } finally {
      setTogglingId(null)
    }
  }

  async function handleRemove() {
    if (!confirmRemove) return
    setRemoving(true)
    try {
      await userAdminApi.remove(confirmRemove.id)
      toast.success('用户已删除')
      setConfirmRemove(null)
      await load()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '删除用户失败')
    } finally {
      setRemoving(false)
    }
  }

  const columns: TableColumn<AdminUser>[] = [
    {
      key: 'name',
      title: '姓名 / 账号',
      render: (u) => (
        <div style={{ minWidth: 0 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontWeight: 500 }}>
            {u.name}
            {u.is_super_admin && <Badge tone="warning">超管</Badge>}
            {u.source !== 'local' && <Badge tone="info">ebp 同步</Badge>}
          </div>
          <div style={{ fontSize: 12, color: 'var(--ink-400)' }}>
            {u.username || '-'}{u.employee_no ? ` · 工号 ${u.employee_no}` : ''}
          </div>
        </div>
      ),
    },
    {
      key: 'contact',
      title: '邮箱 / 手机',
      width: 200,
      render: (u) => (
        <div style={{ fontSize: 12.5, color: 'var(--ink-500)', minWidth: 0 }}>
          <div style={ellipsis}>{u.email || '-'}</div>
          <div>{u.phone || '-'}</div>
        </div>
      ),
    },
    {
      key: 'org',
      title: '机构',
      width: 190,
      render: (u) => (
        <div style={{ fontSize: 12.5, minWidth: 0 }}>
          <div style={ellipsis}>{u.primary_org?.name || '未分配'}</div>
          {u.organizations.length > 1 && (
            <div style={{ color: 'var(--ink-400)' }}>另 {u.organizations.length - 1} 个兼职机构</div>
          )}
          {u.job_title && <div style={{ color: 'var(--ink-400)' }}>{u.job_title}</div>}
        </div>
      ),
    },
    {
      key: 'role',
      title: '角色',
      width: 90,
      render: (u) => <span style={{ fontSize: 13 }}>{ROLE_LABEL[u.role] ?? u.role}</span>,
    },
    {
      key: 'status',
      title: '状态',
      width: 80,
      render: (u) => (
        u.is_active ? <Badge tone="ok">启用</Badge> : <Badge tone="danger">禁用</Badge>
      ),
    },
    {
      key: 'last_login',
      title: '最后登录',
      width: 150,
      render: (u) => (
        <span style={{ fontSize: 12, color: 'var(--ink-500)' }}>{formatDateTime(u.last_login_at)}</span>
      ),
    },
    {
      key: 'actions',
      title: '操作',
      width: 176,
      align: 'right',
      render: (u) => {
        const isSelf = u.id === currentUser?.id
        return (
          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 6 }}>
            <IconBtn title="编辑" onClick={() => setEditing(u)}><Pencil size={14} /></IconBtn>
            <IconBtn
              title={u.source === 'local' ? '设置机构' : '机构归属由外部系统同步维护'}
              disabled={u.source !== 'local'}
              onClick={() => setOrgFor(u)}
            >
              <Building2 size={14} />
            </IconBtn>
            <IconBtn
              title={u.source === 'local' ? '重置密码' : '外部账号走 SSO，请到源系统重置密码'}
              disabled={u.source !== 'local'}
              onClick={() => setResetFor(u)}
            >
              <KeyRound size={14} />
            </IconBtn>
            <IconBtn
              title={isSelf ? '不能停用自己' : u.is_active ? '禁用' : '启用'}
              disabled={isSelf || togglingId === u.id}
              onClick={() => void toggleActive(u)}
            >
              <Power size={14} />
            </IconBtn>
            <IconBtn
              title={isSelf ? '不能删除自己' : '删除'}
              disabled={isSelf}
              onClick={() => setConfirmRemove(u)}
            >
              <Trash2 size={14} />
            </IconBtn>
          </div>
        )
      },
    },
  ]

  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE))

  return (
    <PageContainer>
      <PageHeader
        icon={<Users size={20} style={{ color: 'var(--ink-600)' }} />}
        title="用户管理"
        description="维护平台账号及其机构归属；你只能看到自己所在机构及其下级的人员"
        actions={
          <Btn variant="primary" size="md" onClick={() => setEditing('new')}>
            <Plus size={16} /> 新建用户
          </Btn>
        }
      />

      {/* 筛选栏 */}
      <div style={{ display: 'flex', gap: 10, marginBottom: 14, alignItems: 'center' }}>
        <div style={{ position: 'relative', width: 260 }}>
          <Search
            size={15}
            style={{ position: 'absolute', left: 10, top: 11, color: 'var(--ink-400)', pointerEvents: 'none' }}
          />
          <Input
            value={keywordInput}
            onChange={setKeywordInput}
            placeholder="搜索姓名 / 账号 / 邮箱 / 手机 / 工号"
            onKeyDown={(e) => { if (e.key === 'Enter') applyKeyword() }}
            onBlur={applyKeyword}
            style={{ paddingLeft: 32 }}
          />
        </div>
        <Select
          value={orgFilter}
          onChange={(v) => { setPage(1); setOrgFilter(v) }}
          options={[{ value: '', label: '全部机构' }, ...toSelectOptions(orgOptions)]}
          style={{ width: 200, height: 38 }}
        />
        <Select
          value={statusFilter}
          onChange={(v) => { setPage(1); setStatusFilter(v) }}
          options={STATUS_FILTER_OPTIONS}
          style={{ width: 130, height: 38 }}
        />
        <span style={{ marginLeft: 'auto', fontSize: 12.5, color: 'var(--ink-400)' }}>
          共 {total} 人
        </span>
      </div>

      {loading ? (
        <LoadingState />
      ) : (
        <Table
          columns={columns}
          data={users}
          rowKey={(u) => u.id}
          emptyState={
            <EmptyState
              icon={Users}
              title={keyword || orgFilter || statusFilter ? '没有匹配的用户' : '暂无用户'}
              description={
                keyword || orgFilter || statusFilter
                  ? '换个搜索词或清掉筛选条件试试'
                  : '点击「新建用户」添加账号，并指定其所属机构'
              }
            />
          }
        />
      )}

      {totalPages > 1 && (
        <div style={{ display: 'flex', justifyContent: 'flex-end', alignItems: 'center', gap: 10, marginTop: 14 }}>
          <Btn variant="ghost" size="sm" disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>
            上一页
          </Btn>
          <span style={{ fontSize: 12.5, color: 'var(--ink-500)' }}>{page} / {totalPages}</span>
          <Btn variant="ghost" size="sm" disabled={page >= totalPages} onClick={() => setPage((p) => p + 1)}>
            下一页
          </Btn>
        </div>
      )}

      {editing && (
        <UserDialog
          user={editing === 'new' ? null : editing}
          orgOptions={orgOptions}
          viewerIsSuperAdmin={viewerIsSuperAdmin}
          isSelf={editing !== 'new' && editing.id === currentUser?.id}
          onClose={() => setEditing(null)}
          onSaved={() => { setEditing(null); void load() }}
        />
      )}

      {orgFor && (
        <OrgAssignDialog
          user={orgFor}
          orgOptions={orgOptions}
          onClose={() => setOrgFor(null)}
          onSaved={() => { setOrgFor(null); void load() }}
        />
      )}

      {resetFor && (
        <ResetPasswordDialog user={resetFor} onClose={() => setResetFor(null)} />
      )}

      <ConfirmDialog
        open={!!confirmRemove}
        danger
        title="删除用户"
        message={
          <>
            确认删除账号 <strong>{confirmRemove?.name}</strong>（{confirmRemove?.username}）？
            <div style={{ marginTop: 6, fontSize: 12.5, color: 'var(--ink-400)' }}>
              删除后该账号无法登录，其历史会话与产物不会被删除。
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

// ── 新建 / 编辑 ───────────────────────────────────────────

function UserDialog({
  user, orgOptions, viewerIsSuperAdmin, isSelf, onClose, onSaved,
}: {
  user: AdminUser | null
  orgOptions: OrgOption[]
  viewerIsSuperAdmin: boolean
  isSelf: boolean
  onClose: () => void
  onSaved: () => void
}) {
  const isEdit = !!user
  const external = !!user && user.source !== 'local'

  const [name, setName] = useState(user?.name ?? '')
  const [username, setUsername] = useState(user?.username ?? '')
  const [password, setPassword] = useState('')
  const [email, setEmail] = useState(user?.email ?? '')
  const [phone, setPhone] = useState(user?.phone ?? '')
  const [employeeNo, setEmployeeNo] = useState(user?.employee_no ?? '')
  const [jobTitle, setJobTitle] = useState(user?.job_title ?? '')
  const [role, setRole] = useState(user?.role ?? 'user')
  const [primaryOrgId, setPrimaryOrgId] = useState(user?.primary_org?.id ?? '')
  const [saving, setSaving] = useState(false)

  const selectOptions = useMemo(
    () => [{ value: '', label: '（暂不分配）' }, ...toSelectOptions(orgOptions)],
    [orgOptions],
  )

  async function submit() {
    if (!name.trim()) { toast.error('请填写姓名'); return }
    if (!isEdit) {
      if (!username.trim()) { toast.error('请填写登录账号'); return }
      if (password.length < 6) { toast.error('密码至少 6 位'); return }
    }
    setSaving(true)
    try {
      if (user) {
        // 外部托管账号只下发本系统自己管的字段，避免后端拒绝整个请求。
        // 清空某项要传空串而不是 null —— 后端拿 null 当「本次不改」。
        await userAdminApi.update(user.id, external ? { role } : {
          name: name.trim(),
          email: email.trim(),
          phone: phone.trim(),
          employee_no: employeeNo.trim(),
          job_title: jobTitle.trim(),
          role,
        })
        toast.success('账号已更新')
      } else {
        await userAdminApi.create({
          name: name.trim(),
          username: username.trim(),
          password,
          email: email.trim() || null,
          phone: phone.trim() || null,
          employee_no: employeeNo.trim() || null,
          job_title: jobTitle.trim() || null,
          role,
          primary_org_id: primaryOrgId || null,
          organization_ids: primaryOrgId ? [primaryOrgId] : [],
        })
        toast.success('账号已创建，用户首次登录需修改密码')
      }
      onSaved()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '保存账号失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal open onClose={onClose} width={480}>
      <div style={{ padding: 24 }}>
        <DialogTitle title={isEdit ? '编辑用户' : '新建用户'} onClose={onClose} />

        {external && (
          <div style={noticeStyle}>
            该账号由外部系统同步维护，姓名、联系方式与机构归属请在源系统修改；这里只能调整平台角色。
          </div>
        )}

        <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
          <Field label="姓名 *">
            <Input value={name} onChange={setName} placeholder="真实姓名" disabled={external} />
          </Field>
          <Field label="登录账号 *">
            <Input
              value={username}
              onChange={setUsername}
              placeholder="用于登录的用户名"
              disabled={isEdit}
            />
          </Field>
          {!isEdit && (
            <Field label="初始密码 *">
              <Input
                value={password}
                onChange={setPassword}
                type="password"
                placeholder="至少 6 位，用户首次登录须修改"
              />
            </Field>
          )}
          <div style={{ display: 'flex', gap: 12 }}>
            <Field label="邮箱" style={{ flex: 1 }}>
              <Input value={email} onChange={setEmail} placeholder="选填" disabled={external} />
            </Field>
            <Field label="手机号" style={{ flex: 1 }}>
              <Input value={phone} onChange={setPhone} placeholder="选填" disabled={external} />
            </Field>
          </div>
          <div style={{ display: 'flex', gap: 12 }}>
            <Field label="工号" style={{ flex: 1 }}>
              <Input value={employeeNo} onChange={setEmployeeNo} placeholder="选填" disabled={external} />
            </Field>
            <Field label="岗位" style={{ flex: 1 }}>
              <Input value={jobTitle} onChange={setJobTitle} placeholder="选填" disabled={external} />
            </Field>
          </div>
          <Field label="平台角色">
            <Select
              value={role}
              onChange={setRole}
              options={ROLE_OPTIONS}
              disabled={isSelf}
              style={{ height: 38 }}
            />
            {isSelf && <Hint>不能改自己的角色</Hint>}
            {!isSelf && viewerIsSuperAdmin && (
              <Hint>超管权限在用户列表之外单独授予，这里只管普通成员 / 管理员</Hint>
            )}
          </Field>
          {!isEdit && (
            <Field label="所属机构">
              <Select
                value={primaryOrgId}
                onChange={setPrimaryOrgId}
                options={selectOptions}
                style={{ height: 38 }}
              />
              <Hint>创建后可在列表里用「设置机构」补充兼职机构</Hint>
            </Field>
          )}
        </div>

        <DialogFooter onClose={onClose} onSubmit={submit} saving={saving} />
      </div>
    </Modal>
  )
}

// ── 机构归属 ─────────────────────────────────────────────

function OrgAssignDialog({
  user, orgOptions, onClose, onSaved,
}: {
  user: AdminUser
  orgOptions: OrgOption[]
  onClose: () => void
  onSaved: () => void
}) {
  const [selected, setSelected] = useState<Set<string>>(
    () => new Set(user.organizations.map((o) => o.id)),
  )
  const [primaryOrgId, setPrimaryOrgId] = useState(user.primary_org?.id ?? '')
  const [saving, setSaving] = useState(false)

  // 主机构必须在勾选集合里 —— 后端会自动补上，这里同步收敛下拉的候选
  const primaryOptions = useMemo(
    () => [
      { value: '', label: '（不设主机构）' },
      ...toSelectOptions(orgOptions.filter((o) => selected.has(o.value))),
    ],
    [orgOptions, selected],
  )

  function toggle(id: string) {
    setSelected((prev) => {
      const next = new Set(prev)
      if (next.has(id)) {
        next.delete(id)
        if (primaryOrgId === id) setPrimaryOrgId('')
      } else {
        next.add(id)
      }
      return next
    })
  }

  async function submit() {
    setSaving(true)
    try {
      await userAdminApi.assignOrganizations(user.id, {
        primary_org_id: primaryOrgId || null,
        organization_ids: [...selected],
      })
      toast.success('机构归属已更新')
      onSaved()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '设置机构失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal open onClose={onClose} width={460}>
      <div style={{ padding: 24 }}>
        <DialogTitle title={`设置机构 — ${user.name}`} onClose={onClose} />

        <Field label="所属机构（可多选）">
          <div
            style={{
              border: '1px solid var(--line-2)', borderRadius: 9, padding: 8,
              maxHeight: 260, overflowY: 'auto',
            }}
          >
            {orgOptions.length === 0 ? (
              <div style={{ fontSize: 13, color: 'var(--ink-400)', padding: '12px 4px', textAlign: 'center' }}>
                还没有机构，请先到「机构管理」创建
              </div>
            ) : orgOptions.map((o) => (
              <div key={o.value} style={{ padding: '4px 0', paddingLeft: o.depth * 18 }}>
                <Checkbox
                  checked={selected.has(o.value)}
                  onChange={() => toggle(o.value)}
                  label={o.label}
                />
              </div>
            ))}
          </div>
        </Field>

        <div style={{ marginTop: 14 }}>
          <Field label="主机构">
            <Select
              value={primaryOrgId}
              onChange={setPrimaryOrgId}
              options={primaryOptions}
              style={{ height: 38 }}
            />
            <Hint>主机构决定该用户在组织架构里的归口，也是其可见范围的起点</Hint>
          </Field>
        </div>

        <DialogFooter onClose={onClose} onSubmit={submit} saving={saving} />
      </div>
    </Modal>
  )
}

// ── 重置密码 ─────────────────────────────────────────────

function ResetPasswordDialog({ user, onClose }: { user: AdminUser; onClose: () => void }) {
  const [password, setPassword] = useState('')
  const [issued, setIssued] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)

  async function submit() {
    if (password && password.length < 6) { toast.error('密码至少 6 位'); return }
    setSaving(true)
    try {
      const res = await userAdminApi.resetPassword(user.id, password || undefined)
      setIssued(res.data.password)
      toast.success('密码已重置，用户下次登录须修改')
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '重置密码失败')
    } finally {
      setSaving(false)
    }
  }

  async function copyPassword() {
    if (!issued) return
    try {
      await navigator.clipboard.writeText(issued)
      toast.success('已复制到剪贴板')
    } catch {
      toast.error('复制失败，请手动选中')
    }
  }

  return (
    <Modal open onClose={onClose} width={440}>
      <div style={{ padding: 24 }}>
        <DialogTitle title={`重置密码 — ${user.name}`} onClose={onClose} />

        {issued ? (
          <>
            <div style={noticeStyle}>
              新密码只展示这一次，请立即转交给用户。用户下次登录会被要求修改。
            </div>
            <div
              style={{
                display: 'flex', alignItems: 'center', gap: 8, padding: '10px 12px',
                border: '1px solid var(--line-2)', borderRadius: 9, background: 'var(--rail)',
              }}
            >
              <code style={{ flex: 1, fontSize: 14, letterSpacing: '.04em', wordBreak: 'break-all' }}>
                {issued}
              </code>
              <Btn variant="ghost" size="sm" onClick={() => void copyPassword()}>
                <Copy size={14} /> 复制
              </Btn>
            </div>
            <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: 20 }}>
              <Btn variant="primary" size="md" onClick={onClose}>我已记下</Btn>
            </div>
          </>
        ) : (
          <>
            <Field label="新密码">
              <Input
                value={password}
                onChange={setPassword}
                type="password"
                placeholder="留空则由系统随机生成"
              />
              <Hint>重置后该账号会被标记为「须修改密码」</Hint>
            </Field>
            <DialogFooter onClose={onClose} onSubmit={submit} saving={saving} submitLabel="重置" />
          </>
        )}
      </div>
    </Modal>
  )
}

// ── 小组件 ───────────────────────────────────────────────

function DialogTitle({ title, onClose }: { title: string; onClose: () => void }) {
  return (
    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 18 }}>
      <span style={{ fontSize: 16, fontWeight: 600 }}>{title}</span>
      <button
        onClick={onClose}
        style={{ border: 'none', background: 'transparent', cursor: 'pointer', color: 'var(--ink-400)' }}
      >
        <X size={18} />
      </button>
    </div>
  )
}

function DialogFooter({ onClose, onSubmit, saving, submitLabel = '保存' }: {
  onClose: () => void
  onSubmit: () => void | Promise<void>
  saving: boolean
  submitLabel?: string
}) {
  return (
    <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 20 }}>
      <Btn variant="ghost" size="md" onClick={onClose}>取消</Btn>
      <Btn variant="primary" size="md" onClick={() => void onSubmit()} disabled={saving}>
        {saving && <Loader2 size={16} style={{ animation: 'ncb-spin .9s linear infinite' }} />}
        {submitLabel}
      </Btn>
    </div>
  )
}

function Field({ label, children, style }: {
  label: string
  children: React.ReactNode
  style?: React.CSSProperties
}) {
  return (
    <div style={style}>
      <label style={{ display: 'block', fontSize: 12.5, color: 'var(--ink-500)', marginBottom: 6 }}>
        {label}
      </label>
      {children}
    </div>
  )
}

function Hint({ children }: { children: React.ReactNode }) {
  return (
    <div style={{ fontSize: 11.5, color: 'var(--ink-400)', marginTop: 5 }}>{children}</div>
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

const ellipsis = {
  overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap',
} as const

const noticeStyle = {
  padding: '9px 12px', borderRadius: 8, background: 'var(--hover)',
  fontSize: 12.5, color: 'var(--ink-600)', marginBottom: 14, lineHeight: 1.6,
} as const
