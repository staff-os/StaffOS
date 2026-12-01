// AuditPage.tsx — 审计日志页面
// 展示组织操作审计日志，支持按操作类型、目标类型、时间范围筛选和分页。
import { useState, useEffect, useCallback } from 'react'
import { ScrollText, Search, ChevronLeft, ChevronRight, Download } from 'lucide-react'
import { Btn } from '@/agentos/primitives'
import { Input, Select, Table, EmptyState, toast } from '../ui'
import { type TableColumn } from '../ui'
import { PageHeader, PageContainer, LoadingState, formatDateTime } from '../ui/pageUtils'
import { auditApi, type AuditLog } from '../api'

/** 审计日志 action 英文键值 -> 中文翻译映射表。
 *  键值来源：后端所有 hooks.emit("operation_audit", action=...) 调用。
 *  未命中的 action 按前缀规则（tool.* / deploy.*）兜底，仍无法匹配时显示原始值。 */
const ACTION_LABELS: Record<string, string> = {
  // auth
  'auth.login': '登录',
  'auth.logout': '登出',
  'auth.password_changed': '修改密码',
  'auth.staff_updated': '更新员工信息',
  'auth.ldap_login': 'LDAP 登录',
  // instance
  'instance.deleted': '删除实例',
  'instance.scaled': '扩缩容',
  'instance.restart': '重启实例',
  'instance.renamed': '重命名实例',
  'instance.config_saved': '保存配置',
  'instance.config_applied': '应用配置',
  'instance.rolled_back': '回滚实例',
  'instance.token_synced': '同步 Token',
  'instance.rebuild': '重建实例',
  'instance.engine_upgraded': '升级引擎',
  'instance.backup_created': '创建备份',
  'instance.backup_deleted': '删除备份',
  'instance.restored': '恢复实例',
  'instance.cloned': '克隆实例',
  'instance.knowledge_bases_updated': '更新知识库',
  'instance.llm_config_updated': '更新 LLM 配置',
  'instance.runtime_restarted': '重启运行时',
  'instance.agent_profile_updated': '更新 Agent 资料',
  'instance.visibility_updated': '更新可见性',
  'instance.avatar_updated': '更新头像',
  'instance.exec_shell.started': '开启终端',
  'instance.exec_shell.closed': '关闭终端',
  // deploy
  'deploy.started': '开始部署',
  'deploy.cancelled': '取消部署',
  // cluster
  'cluster.created': '创建集群',
  'cluster.updated': '更新集群',
  'cluster.deleted': '删除集群',
  'cluster.kubeconfig_updated': '更新 KubeConfig',
  // org
  'org.created': '创建组织',
  'org.updated': '更新组织',
  'org.deleted': '删除组织',
  'org.collaboration_depth_updated': '更新协作深度',
  'org.member_added': '添加成员',
  'org.member_role_updated': '更新成员角色',
  'org.member_removed': '移除成员',
  'org.member_password_reset': '重置成员密码',
  'org.member_joined': '成员加入',
  'org.member_left': '成员离开',
  // 事件 key 是历史落库的审计记录，不能改；只把展示文案对齐现在的说法
  'org.required_gene_added': '添加必需技能',
  'org.required_gene_removed': '移除必需技能',
  'org.smtp_config_updated': '更新 SMTP 配置',
  'org.update_settings': '更新组织设置',
  // workspace
  'workspace.created': '创建工作区',
  'workspace.updated': '更新工作区',
  'workspace.deleted': '删除工作区',
  'workspace.agent_added': '添加 Agent',
  'workspace.agent_updated': '更新 Agent',
  'workspace.agent_removed': '移除 Agent',
  'workspace.agent_recruited': '招募 Agent',
  'workspace.member_added': '添加工作区成员',
  'workspace.member_updated': '更新工作区成员',
  'workspace.member_removed': '移除工作区成员',
  // model provider
  'model_provider.created': '创建模型 Key',
  'model_provider.updated': '更新模型 Key',
  'model_provider.deleted': '删除模型 Key',
  'embedding_model.created': '创建嵌入模型',
  'embedding_model.updated': '更新嵌入模型',
  'embedding_model.deleted': '删除嵌入模型',
  'rerank_model.created': '创建重排序模型',
  'rerank_model.updated': '更新重排序模型',
  'rerank_model.deleted': '删除重排序模型',
  // system
  'system.setting_updated': '更新系统设置',
  // agent
  'agent.message_sent': 'Agent 发送消息',
  // external knowledge
  'external_knowledge_api.created': '创建外部知识库 API',
  'external_knowledge_api.updated': '更新外部知识库 API',
  'external_knowledge_api.deleted': '删除外部知识库 API',
  'knowledge_base.imported': '导入知识库',
  // EE - sso / role / platform_member / plan
  'sso.ldap_config_updated': '更新 LDAP 配置',
  'role.created': '创建角色',
  'role.updated': '更新角色',
  'role.deleted': '删除角色',
  'platform_member.added': '添加平台成员',
  'platform_member.role_updated': '更新平台成员角色',
  'platform_member.removed': '移除平台成员',
  'plan.created': '创建套餐',
  'plan.updated': '更新套餐',
  'plan.deleted': '删除套餐',
  'plan.assigned': '分配套餐',
}

/** 将英文 action 键值翻译为中文，未命中时按前缀兜底。 */
function translateAction(action: string): string {
  if (ACTION_LABELS[action]) return ACTION_LABELS[action]
  // tool.before.xxx / tool.after.xxx — 动态工具调用
  if (action.startsWith('tool.before.')) return `工具调用前: ${action.slice(12)}`
  if (action.startsWith('tool.after.')) return `工具调用后: ${action.slice(11)}`
  return action
}

/** 将英文 target_type 翻译为中文。 */
const TARGET_TYPE_LABELS: Record<string, string> = {
  user: '用户',
  instance: '实例',
  cluster: '集群',
  workspace: '工作区',
  organization: '组织',
  org_membership: '成员关系',
  llm_key: '模型 Key',
  model_provider: '模型 Key',
  system_config: '系统配置',
}

function translateTargetType(type: string): string {
  return TARGET_TYPE_LABELS[type] || type
}

export function AuditPage() {
  const [loading, setLoading] = useState(false)
  const [logs, setLogs] = useState<AuditLog[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const pageSize = 20

  // Filters
  const [actionFilter, setActionFilter] = useState('')
  const [targetTypeFilter, setTargetTypeFilter] = useState('')
  const [fromTime, setFromTime] = useState('')
  const [toTime, setToTime] = useState('')

  const totalPages = Math.max(1, Math.ceil(total / pageSize))

  const targetTypeOptions = [
    { value: '', label: '全部' },
    { value: 'user', label: '用户' },
    { value: 'instance', label: '实例' },
    { value: 'cluster', label: '集群' },
    { value: 'workspace', label: '工作区' },
    { value: 'organization', label: '组织' },
    { value: 'org_membership', label: '成员关系' },
    { value: 'llm_key', label: '模型 Key' },
    { value: 'system_config', label: '系统配置' },
  ]

  const fetchLogs = useCallback(async () => {
    setLoading(true)
    try {
      const params: Record<string, string | number> = { page, page_size: pageSize }
      if (actionFilter.trim()) params.action = actionFilter.trim()
      if (targetTypeFilter) params.target_type = targetTypeFilter
      if (fromTime) params.from_time = new Date(fromTime).toISOString()
      if (toTime) params.to_time = new Date(toTime).toISOString()

      // The audit-logs endpoint returns { data: [...], pagination: { total } }
      const res = await auditApi.list({
        page,
        page_size: pageSize,
        action: actionFilter.trim() || undefined,
        target_type: targetTypeFilter || undefined,
        from_time: fromTime ? new Date(fromTime).toISOString() : undefined,
        to_time: toTime ? new Date(toTime).toISOString() : undefined,
      })
      setLogs(res.data ?? [])
      setTotal(res.pagination?.total ?? 0)
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '加载审计日志失败')
    } finally {
      setLoading(false)
    }
  }, [page, actionFilter, targetTypeFilter, fromTime, toTime])

  useEffect(() => {
    fetchLogs()
  }, [fetchLogs])

  function applyFilters() {
    setPage(1)
    fetchLogs()
  }

  async function handleExport() {
    try {
      const { blob, filename } = await auditApi.export({
        action: actionFilter.trim() || undefined,
        target_type: targetTypeFilter || undefined,
        from_time: fromTime ? new Date(fromTime).toISOString() : undefined,
        to_time: toTime ? new Date(toTime).toISOString() : undefined,
      })
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = filename
      document.body.appendChild(a)
      a.click()
      document.body.removeChild(a)
      URL.revokeObjectURL(url)
      toast.success('导出成功')
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '导出失败')
    }
  }

  const columns: TableColumn<AuditLog>[] = [
    {
      key: 'time',
      title: '时间',
      width: 160,
      render: (log) => <span style={{ fontSize: 12, fontFamily: 'var(--font-mono)', color: 'var(--ink-500)', whiteSpace: 'nowrap' }}>{formatDateTime(log.created_at)}</span>,
    },
    {
      key: 'action',
      title: '操作',
      width: 160,
      render: (log) => (
        <span title={log.action} style={{
          display: 'inline-block', padding: '2px 8px', borderRadius: 5,
          fontSize: 11, fontWeight: 500,
          background: 'var(--hover)', color: 'var(--ink-700)',
        }}>
          {translateAction(log.action)}
        </span>
      ),
    },
    {
      key: 'targetType',
      title: '目标类型',
      width: 100,
      render: (log) => <span style={{ fontSize: 13 }}>{translateTargetType(log.target_type) || '-'}</span>,
    },
    {
      key: 'targetId',
      title: '目标 ID',
      width: 120,
      render: (log) => (
        <span style={{ fontSize: 12, fontFamily: 'var(--font-mono)', color: 'var(--ink-500)' }}>
          {log.target_id ? (log.target_id.length > 12 ? log.target_id.slice(0, 12) + '...' : log.target_id) : '-'}
        </span>
      ),
    },
    {
      key: 'actor',
      title: '操作人',
      render: (log) => <span style={{ fontSize: 13 }}>{log.actor_name || log.actor_id?.slice(0, 8) || '-'}</span>,
    },
  ]

  return (
    <PageContainer>
      <PageHeader
        icon={<ScrollText size={20} style={{ color: 'var(--ink-600)' }} />}
        title="审计日志"
        description="记录组织内的关键操作，支持按条件和时间范围筛选"
        actions={
          <Btn variant="ghost" size="md" onClick={handleExport}>
            <Download size={16} /> 导出
          </Btn>
        }
      />

      {/* 筛选 */}
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 12, marginBottom: 16 }}>
        <div>
          <label style={{ fontSize: 12, color: 'var(--ink-500)', marginBottom: 4, display: 'block' }}>操作类型</label>
          <div style={{ position: 'relative', width: 200 }}>
            <Search size={14} style={{ position: 'absolute', left: 10, top: '50%', transform: 'translateY(-50%)', color: 'var(--ink-400)' }} />
            <Input
              value={actionFilter}
              onChange={setActionFilter}
              placeholder="如 auth.login..."
              style={{ paddingLeft: 30, height: 32, fontSize: 12 }}
              onKeyDown={(e) => { if (e.key === 'Enter') applyFilters() }}
            />
          </div>
        </div>
        <div>
          <label style={{ fontSize: 12, color: 'var(--ink-500)', marginBottom: 4, display: 'block' }}>目标类型</label>
          <Select
            value={targetTypeFilter}
            onChange={(v) => { setTargetTypeFilter(v); setPage(1) }}
            options={targetTypeOptions}
            style={{ height: 32, width: 140, fontSize: 12 }}
          />
        </div>
        <div>
          <label style={{ fontSize: 12, color: 'var(--ink-500)', marginBottom: 4, display: 'block' }}>开始时间</label>
          <input
            type="datetime-local"
            value={fromTime}
            onChange={(e) => setFromTime(e.target.value)}
            style={{
              height: 32, width: 176, padding: '0 8px', fontSize: 12,
              border: '1px solid var(--line-2)', borderRadius: 9, fontFamily: 'inherit',
              color: 'var(--ink-900)', background: '#fff',
            }}
          />
        </div>
        <div>
          <label style={{ fontSize: 12, color: 'var(--ink-500)', marginBottom: 4, display: 'block' }}>结束时间</label>
          <input
            type="datetime-local"
            value={toTime}
            onChange={(e) => setToTime(e.target.value)}
            style={{
              height: 32, width: 176, padding: '0 8px', fontSize: 12,
              border: '1px solid var(--line-2)', borderRadius: 9, fontFamily: 'inherit',
              color: 'var(--ink-900)', background: '#fff',
            }}
          />
        </div>
      </div>

      {/* 表格 */}
      {loading ? (
        <LoadingState />
      ) : logs.length === 0 ? (
        <EmptyState icon={ScrollText} title="暂无审计日志" description="当前筛选条件下没有匹配的审计记录" />
      ) : (
        <Table columns={columns} data={logs} rowKey={(log) => log.id} />
      )}

      {/* 分页 */}
      {logs.length > 0 && (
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
    </PageContainer>
  )
}

function pageBtnStyle(disabled: boolean): React.CSSProperties {
  return {
    display: 'inline-flex', alignItems: 'center', gap: 4,
    padding: '6px 10px', borderRadius: 8,
    border: '1px solid var(--line-2)', background: 'transparent',
    fontSize: 12, color: 'var(--ink-700)', cursor: disabled ? 'not-allowed' : 'pointer',
    opacity: disabled ? 0.4 : 1,
  }
}
