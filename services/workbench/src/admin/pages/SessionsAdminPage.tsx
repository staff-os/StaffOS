// SessionsAdminPage.tsx — 管理端全局会话管理页面
// 展示全平台工作台会话列表，支持筛选、查看消息、删除会话。
import { useState, useEffect, useCallback, type CSSProperties } from 'react'
import {
  MessageSquare,
  Search,
  ChevronLeft,
  ChevronRight,
  Eye,
  Trash2,
  Loader2,
} from 'lucide-react'
import { Btn, Modal } from '@/agentos/primitives'
import { Input, Select, Table, EmptyState, toast, ConfirmDialog } from '../ui'
import { type TableColumn } from '../ui'
import { PageHeader, PageContainer, LoadingState, formatDateTime } from '../ui/pageUtils'
import { sessionAdminApi, type AdminSession, type SessionStats, type SessionMessage } from '../api'

const KIND_LABELS: Record<string, string> = {
  agent: '单聊',
  dispatch: '调度',
  external: '外部 API',
}

const STATUS_LABELS: Record<string, string> = {
  active: '活跃',
  archived: '已归档',
}

export function SessionsAdminPage() {
  const [loading, setLoading] = useState(false)
  const [sessions, setSessions] = useState<AdminSession[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize] = useState(20)
  const [stats, setStats] = useState<SessionStats | null>(null)

  // Filters
  const [kindFilter, setKindFilter] = useState('')
  const [statusFilter, setStatusFilter] = useState('')
  const [searchQuery, setSearchQuery] = useState('')
  const [fromTime, setFromTime] = useState('')
  const [toTime, setToTime] = useState('')

  // Message viewer
  const [viewingSession, setViewingSession] = useState<AdminSession | null>(null)
  const [messages, setMessages] = useState<SessionMessage[]>([])
  const [messagesLoading, setMessagesLoading] = useState(false)
  const [msgPage, setMsgPage] = useState(1)
  const [msgTotal, setMsgTotal] = useState(0)

  // Delete confirmation
  const [deletingSession, setDeletingSession] = useState<AdminSession | null>(null)
  const [deleting, setDeleting] = useState(false)

  const totalPages = Math.max(1, Math.ceil(total / pageSize))

  const fetchSessions = useCallback(async () => {
    setLoading(true)
    try {
      const res = await sessionAdminApi.list({
        page,
        page_size: pageSize,
        kind: kindFilter || undefined,
        status: statusFilter || undefined,
        q: searchQuery.trim() || undefined,
        from_time: fromTime ? new Date(fromTime).toISOString() : undefined,
        to_time: toTime ? new Date(toTime).toISOString() : undefined,
      })
      setSessions(res.sessions ?? [])
      setTotal(res.total ?? 0)
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '加载会话列表失败')
    } finally {
      setLoading(false)
    }
  }, [page, pageSize, kindFilter, statusFilter, searchQuery, fromTime, toTime])

  const fetchStats = useCallback(async () => {
    try {
      const res = await sessionAdminApi.stats()
      setStats(res)
    } catch {
      // Stats are non-critical, silently ignore
    }
  }, [])

  useEffect(() => {
    fetchSessions()
  }, [fetchSessions])

  useEffect(() => {
    fetchStats()
  }, [fetchStats])

  function applyFilters() {
    setPage(1)
    fetchSessions()
  }

  async function handleViewMessages(session: AdminSession) {
    setViewingSession(session)
    setMsgPage(1)
    setMessagesLoading(true)
    try {
      const res = await sessionAdminApi.messages(session.id, 1, 50)
      setMessages(res.messages ?? [])
      setMsgTotal(res.total ?? 0)
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '加载消息失败')
    } finally {
      setMessagesLoading(false)
    }
  }

  async function loadMoreMessages() {
    if (!viewingSession) return
    const nextPage = msgPage + 1
    setMessagesLoading(true)
    try {
      const res = await sessionAdminApi.messages(viewingSession.id, nextPage, 50)
      setMessages(prev => [...prev, ...(res.messages ?? [])])
      setMsgPage(nextPage)
      setMsgTotal(res.total ?? 0)
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '加载更多消息失败')
    } finally {
      setMessagesLoading(false)
    }
  }

  async function handleDelete() {
    if (!deletingSession) return
    setDeleting(true)
    try {
      await sessionAdminApi.delete(deletingSession.id)
      toast.success('会话已删除')
      setDeletingSession(null)
      fetchSessions()
      fetchStats()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '删除会话失败')
    } finally {
      setDeleting(false)
    }
  }

  const kindOptions = [
    { value: '', label: '全部' },
    { value: 'agent', label: '单聊' },
    { value: 'dispatch', label: '调度' },
    { value: 'external', label: '外部 API' },
  ]

  const statusOptions = [
    { value: '', label: '全部' },
    { value: 'active', label: '活跃' },
    { value: 'archived', label: '已归档' },
  ]

  const columns: TableColumn<AdminSession>[] = [
    {
      key: 'title',
      title: '标题',
      width: 220,
      render: (s) => (
        <span style={{ fontSize: 13, fontWeight: 500, color: 'var(--ink-900)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
          {s.title || '(无标题)'}
        </span>
      ),
    },
    {
      key: 'user',
      title: '用户',
      width: 100,
      render: (s) => <span style={{ fontSize: 13 }}>{s.user_name || s.user_id.slice(0, 8)}</span>,
    },
    {
      key: 'kind',
      title: '类型',
      width: 90,
      render: (s) => (
        <span style={{
          display: 'inline-block', padding: '2px 8px', borderRadius: 5,
          fontSize: 11, fontWeight: 500,
          background: 'var(--hover)', color: 'var(--ink-700)',
        }}>
          {KIND_LABELS[s.kind] || s.kind}
        </span>
      ),
    },
    {
      key: 'status',
      title: '状态',
      width: 70,
      render: (s) => (
        <span style={{
          display: 'inline-block', padding: '2px 8px', borderRadius: 5,
          fontSize: 11, fontWeight: 500,
          background: s.status === 'active' ? 'var(--accent-bg)' : 'var(--hover)',
          color: s.status === 'active' ? 'var(--accent)' : 'var(--ink-500)',
        }}>
          {STATUS_LABELS[s.status] || s.status}
        </span>
      ),
    },
    {
      key: 'instance',
      title: 'AI 员工',
      width: 120,
      render: (s) => (
        <span style={{ fontSize: 13, color: 'var(--ink-600)' }}>
          {s.instance_display_name || '-'}
        </span>
      ),
    },
    {
      key: 'count',
      title: '消息数',
      width: 70,
      align: 'center',
      render: (s) => <span style={{ fontSize: 13 }}>{s.message_count}</span>,
    },
    {
      key: 'last_msg',
      title: '最后消息',
      width: 150,
      render: (s) => (
        <span style={{ fontSize: 12, fontFamily: 'var(--font-mono)', color: 'var(--ink-500)', whiteSpace: 'nowrap' }}>
          {s.last_message_at ? formatDateTime(s.last_message_at) : '-'}
        </span>
      ),
    },
    {
      key: 'created',
      title: '创建时间',
      width: 150,
      render: (s) => (
        <span style={{ fontSize: 12, fontFamily: 'var(--font-mono)', color: 'var(--ink-500)', whiteSpace: 'nowrap' }}>
          {formatDateTime(s.created_at)}
        </span>
      ),
    },
    {
      key: 'actions',
      title: '操作',
      width: 130,
      render: (s) => (
        <div style={{ display: 'flex', gap: 4 }}>
          <button
            onClick={() => handleViewMessages(s)}
            title="查看消息"
            style={actionBtnStyle}
          >
            <Eye size={14} />
          </button>
          <button
            onClick={() => setDeletingSession(s)}
            title="删除会话"
            style={{ ...actionBtnStyle, color: 'var(--danger)' }}
          >
            <Trash2 size={14} />
          </button>
        </div>
      ),
    },
  ]

  return (
    <PageContainer>
      <PageHeader
        icon={<MessageSquare size={20} style={{ color: 'var(--ink-600)' }} />}
        title="会话管理"
        description="查看和管理全平台用户与 AI 员工的对话会话"
      />

      {/* 统计概览 */}
      {stats && (
        <div style={{ display: 'flex', gap: 12, marginBottom: 20 }}>
          <StatCard label="总会话" value={stats.total} />
          <StatCard label="活跃会话" value={stats.active} highlight />
          <StatCard label="今日新增" value={stats.today_new} />
        </div>
      )}

      {/* 筛选 */}
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 12, marginBottom: 16 }}>
        <div>
          <label style={filterLabelStyle}>类型</label>
          <Select
            value={kindFilter}
            onChange={(v) => { setKindFilter(v); setPage(1) }}
            options={kindOptions}
            style={{ height: 32, width: 120, fontSize: 12 }}
          />
        </div>
        <div>
          <label style={filterLabelStyle}>状态</label>
          <Select
            value={statusFilter}
            onChange={(v) => { setStatusFilter(v); setPage(1) }}
            options={statusOptions}
            style={{ height: 32, width: 120, fontSize: 12 }}
          />
        </div>
        <div>
          <label style={filterLabelStyle}>搜索标题</label>
          <div style={{ position: 'relative', width: 200 }}>
            <Search size={14} style={{ position: 'absolute', left: 10, top: '50%', transform: 'translateY(-50%)', color: 'var(--ink-400)' }} />
            <Input
              value={searchQuery}
              onChange={setSearchQuery}
              placeholder="搜索会话标题..."
              style={{ paddingLeft: 30, height: 32, fontSize: 12 }}
              onKeyDown={(e) => { if (e.key === 'Enter') applyFilters() }}
            />
          </div>
        </div>
        <div>
          <label style={filterLabelStyle}>开始时间</label>
          <input
            type="datetime-local"
            value={fromTime}
            onChange={(e) => setFromTime(e.target.value)}
            style={dateInputStyle}
          />
        </div>
        <div>
          <label style={filterLabelStyle}>结束时间</label>
          <input
            type="datetime-local"
            value={toTime}
            onChange={(e) => setToTime(e.target.value)}
            style={dateInputStyle}
          />
        </div>
        <div style={{ display: 'flex', alignItems: 'flex-end' }}>
          <Btn variant="ghost" size="md" onClick={applyFilters}>
            <Search size={16} /> 筛选
          </Btn>
        </div>
      </div>

      {/* 表格 */}
      {loading ? (
        <LoadingState />
      ) : sessions.length === 0 ? (
        <EmptyState icon={MessageSquare} title="暂无会话" description="当前筛选条件下没有匹配的会话记录" />
      ) : (
        <Table columns={columns} data={sessions} rowKey={(s) => s.id} />
      )}

      {/* 分页 */}
      {sessions.length > 0 && (
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginTop: 16 }}>
          <span style={{ fontSize: 12, color: 'var(--ink-400)' }}>
            第 {page} / {totalPages} 页，共 {total} 条
          </span>
          <div style={{ display: 'flex', gap: 8 }}>
            <button
              onClick={() => setPage(p => Math.max(1, p - 1))}
              disabled={page <= 1}
              style={pageBtnStyle(page <= 1)}
            >
              <ChevronLeft size={14} /> 上一页
            </button>
            <button
              onClick={() => setPage(p => Math.min(totalPages, p + 1))}
              disabled={page >= totalPages}
              style={pageBtnStyle(page >= totalPages)}
            >
              下一页 <ChevronRight size={14} />
            </button>
          </div>
        </div>
      )}

      {/* 消息查看弹窗 */}
      <Modal
        open={!!viewingSession}
        onClose={() => { setViewingSession(null); setMessages([]) }}
        width={640}
      >
        <div style={{ padding: 24 }}>
          <div style={{ fontSize: 16, fontWeight: 600, color: 'var(--ink-900)', marginBottom: 16 }}>
            会话消息: {viewingSession?.title || '(无标题)'}
          </div>
          <div style={{ fontSize: 12, color: 'var(--ink-400)', marginBottom: 12 }}>
            用户: {viewingSession?.user_name || '-'} | AI 员工: {viewingSession?.instance_display_name || '-'} | 共 {msgTotal} 条消息
          </div>

          {messagesLoading && messages.length === 0 ? (
            <div style={{ padding: '32px 0', textAlign: 'center' }}>
              <Loader2 size={18} className="ncb-spin" style={{ animation: 'ncb-spin .9s linear infinite', color: 'var(--ink-400)' }} />
            </div>
          ) : messages.length === 0 ? (
            <div style={{ padding: '32px 0', textAlign: 'center', fontSize: 13, color: 'var(--ink-400)' }}>
              该会话暂无消息
            </div>
          ) : (
            <>
              <div style={{ maxHeight: 400, overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 8 }}>
                {messages.map((m) => (
                  <div
                    key={m.id}
                    style={{
                      padding: '10px 12px',
                      borderRadius: 8,
                      background: m.sender_type === 'user' ? 'var(--hover)' : 'var(--rail)',
                      border: '1px solid var(--line-2)',
                    }}
                  >
                    <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 4 }}>
                      <span style={{ fontSize: 12, fontWeight: 600, color: m.sender_type === 'user' ? 'var(--ink-700)' : 'var(--accent)' }}>
                        [{m.sender_type}] {m.sender_name}
                      </span>
                      <span style={{ fontSize: 11, color: 'var(--ink-400)' }}>
                        {formatDateTime(m.created_at)}
                      </span>
                    </div>
                    <div style={{ fontSize: 13, color: 'var(--ink-800)', lineHeight: 1.6, whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
                      {m.content || '(空消息)'}
                    </div>
                  </div>
                ))}
              </div>
              {messages.length < msgTotal && (
                <div style={{ textAlign: 'center', marginTop: 12 }}>
                  <Btn
                    variant="ghost"
                    size="md"
                    onClick={loadMoreMessages}
                    disabled={messagesLoading}
                  >
                    {messagesLoading ? <Loader2 size={14} className="ncb-spin" style={{ animation: 'ncb-spin .9s linear infinite' }} /> : null}
                    加载更多 ({messages.length}/{msgTotal})
                  </Btn>
                </div>
              )}
            </>
          )}

          <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: 16 }}>
            <Btn variant="ghost" size="md" onClick={() => { setViewingSession(null); setMessages([]) }}>
              关闭
            </Btn>
          </div>
        </div>
      </Modal>

      {/* 删除确认 */}
      <ConfirmDialog
        open={!!deletingSession}
        title="删除会话"
        message={`确定删除会话「${deletingSession?.title || '(无标题)'}」吗？删除后会话将不再可见，消息记录保留在数据库中。`}
        confirmLabel={deleting ? '删除中...' : '删除'}
        cancelLabel="取消"
        danger
        onConfirm={handleDelete}
        onCancel={() => { if (!deleting) setDeletingSession(null) }}
      />
    </PageContainer>
  )
}

function StatCard({ label, value, highlight }: { label: string; value: number; highlight?: boolean }) {
  return (
    <div style={{
      flex: 1,
      padding: '16px 20px',
      borderRadius: 10,
      border: '1px solid var(--line-2)',
      background: highlight ? 'var(--accent-bg)' : 'var(--rail)',
    }}>
      <div style={{ fontSize: 12, color: 'var(--ink-500)', marginBottom: 6 }}>{label}</div>
      <div style={{
        fontSize: 24, fontWeight: 700,
        color: highlight ? 'var(--accent)' : 'var(--ink-900)',
      }}>
        {value}
      </div>
    </div>
  )
}

const filterLabelStyle: CSSProperties = {
  fontSize: 12,
  color: 'var(--ink-500)',
  marginBottom: 4,
  display: 'block',
}

const dateInputStyle: CSSProperties = {
  height: 32,
  width: 176,
  padding: '0 8px',
  fontSize: 12,
  border: '1px solid var(--line-2)',
  borderRadius: 9,
  fontFamily: 'inherit',
  color: 'var(--ink-900)',
  background: '#fff',
}

const actionBtnStyle: CSSProperties = {
  display: 'inline-flex',
  alignItems: 'center',
  justifyContent: 'center',
  width: 28,
  height: 28,
  borderRadius: 6,
  border: '1px solid var(--line-2)',
  background: 'transparent',
  color: 'var(--ink-600)',
  cursor: 'pointer',
  transition: 'background .12s',
}

function pageBtnStyle(disabled: boolean): CSSProperties {
  return {
    display: 'inline-flex',
    alignItems: 'center',
    gap: 4,
    padding: '6px 10px',
    borderRadius: 8,
    border: '1px solid var(--line-2)',
    background: 'transparent',
    fontSize: 12,
    color: 'var(--ink-700)',
    cursor: disabled ? 'not-allowed' : 'pointer',
    opacity: disabled ? 0.4 : 1,
  }
}
