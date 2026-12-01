// AdminApp.tsx — 管理端根组件
// 渲染左侧系统设置导航栏 + 底部"工作台"返回按钮 + 右侧内容区。
import { type CSSProperties, Suspense, lazy } from 'react'
import { Sidebar, LogOut } from 'lucide-react'
import { adminNavGroups, allAdminItems, type AdminNavItem } from './adminNav'
import { ToastContainer, LoadingState } from './ui'
import { useWorkbenchStore } from '@/store/workbench'

// 懒加载页面组件
const OverviewPage = lazy(() => import('./pages/OverviewPage').then(m => ({ default: m.OverviewPage })))
const OrganizationsPage = lazy(() => import('./pages/OrganizationsPage').then(m => ({ default: m.OrganizationsPage })))
const UsersPage = lazy(() => import('./pages/UsersPage').then(m => ({ default: m.UsersPage })))
const ProjectsPage = lazy(() => import('./pages/ProjectsPage').then(m => ({ default: m.ProjectsPage })))
const AuditPage = lazy(() => import('./pages/AuditPage').then(m => ({ default: m.AuditPage })))
const ClustersPage = lazy(() => import('./pages/ClustersPage').then(m => ({ default: m.ClustersPage })))
const RegistryPage = lazy(() => import('./pages/RegistryPage').then(m => ({ default: m.RegistryPage })))
const EngineVersionsPage = lazy(() => import('./pages/EngineVersionsPage').then(m => ({ default: m.EngineVersionsPage })))
const SpecsPage = lazy(() => import('./pages/SpecsPage').then(m => ({ default: m.SpecsPage })))
const EnvironmentsPage = lazy(() => import('./pages/EnvironmentsPage').then(m => ({ default: m.EnvironmentsPage })))
const RuntimePage = lazy(() => import('./pages/RuntimePage').then(m => ({ default: m.RuntimePage })))
const NetworkPage = lazy(() => import('./pages/NetworkPage').then(m => ({ default: m.NetworkPage })))
const ModelsPage = lazy(() => import('./pages/models/ModelsPage').then(m => ({ default: m.ModelsPage })))
const LLMUsagePage = lazy(() => import('./pages/LLMUsagePage').then(m => ({ default: m.LLMUsagePage })))
const SMTPPage = lazy(() => import('./pages/SMTPPage').then(m => ({ default: m.SMTPPage })))
const EnterpriseFilesPage = lazy(() => import('./pages/EnterpriseFilesPage').then(m => ({ default: m.EnterpriseFilesPage })))
const AgentsAdminPage = lazy(() => import('./pages/AgentsAdminPage').then(m => ({ default: m.AgentsAdminPage })))
const DispatchPage = lazy(() => import('./pages/DispatchPage').then(m => ({ default: m.DispatchPage })))
const KnowledgeAdminPage = lazy(() => import('./pages/KnowledgeAdminPage').then(m => ({ default: m.KnowledgeAdminPage })))
const SchedulesAdminPage = lazy(() => import('./pages/SchedulesAdminPage').then(m => ({ default: m.SchedulesAdminPage })))
const SessionsAdminPage = lazy(() => import('./pages/SessionsAdminPage').then(m => ({ default: m.SessionsAdminPage })))
const AgentTracePage = lazy(() => import('./pages/AgentTracePage').then(m => ({ default: m.AgentTracePage })))
const SopsPage = lazy(() => import('./pages/SopsPage').then(m => ({ default: m.SopsPage })))

interface AdminAppProps {
  tab: string
  onTabChange: (tab: string) => void
  onBackToWorkbench: () => void
  onLogout: () => void
  /** 智能体页面点击「开始对话」时回到工作台打开会话。 */
  onOpenChat?: (agentId: string) => void
}

export function AdminApp({ tab, onTabChange, onBackToWorkbench, onLogout, onOpenChat }: AdminAppProps) {
  const currentUser = useWorkbenchStore(s => s.currentUser)

  const isSuperAdmin = currentUser?.is_super_admin ?? false
  const isAdmin = currentUser?.org_role === 'admin' || isSuperAdmin

  const filteredGroups = adminNavGroups.map(group => ({
    ...group,
    items: group.items.filter(() => isAdmin),
  })).filter(g => g.items.length > 0)

  return (
    <div style={{ display: 'flex', flex: 1, minWidth: 0, height: '100%' }}>
      {/* 左侧导航栏 */}
      <aside
        style={{
          width: 240,
          flex: 'none',
          background: 'var(--rail)',
          borderRight: '1px solid var(--line)',
          display: 'flex',
          flexDirection: 'column',
          height: '100%',
        }}
      >
        {/* 标题 */}
        <div style={{ padding: '16px 14px 8px', fontSize: 13, fontWeight: 600, color: 'var(--ink-400)', letterSpacing: '.04em' }}>
          系统设置
        </div>

        {/* 菜单滚动区 */}
        <nav style={{ flex: 1, overflowY: 'auto', padding: '4px 10px 12px' }}>
          {filteredGroups.map((group) => (
            <div key={group.label} style={{ marginBottom: 6 }}>
              <div
                style={{
                  padding: '8px 8px 4px',
                  fontSize: 11,
                  fontWeight: 600,
                  color: 'var(--ink-400)',
                  letterSpacing: '.04em',
                }}
              >
                {group.label}
              </div>
              {group.items.map((item) => (
                <AdminNavButton
                  key={item.key}
                  item={item}
                  active={tab === item.key}
                  onClick={() => onTabChange(item.key)}
                />
              ))}
            </div>
          ))}
        </nav>

        {/* 底部"工作台"返回按钮 + 退出登录 */}
        <div style={{ borderTop: '1px solid var(--line)', padding: '8px 10px' }}>
          <button
            onClick={onBackToWorkbench}
            style={{
              width: '100%',
              display: 'flex',
              alignItems: 'center',
              gap: 11,
              padding: '9px 10px',
              border: 'none',
              borderRadius: 9,
              cursor: 'pointer',
              textAlign: 'left',
              background: 'transparent',
              color: 'var(--ink-900)',
              transition: 'background .12s',
            }}
            onMouseEnter={(e) => { e.currentTarget.style.background = 'var(--hover)' }}
            onMouseLeave={(e) => { e.currentTarget.style.background = 'transparent' }}
          >
            <Sidebar size={19} style={{ color: 'var(--ink-600)' }} />
            <span style={{ fontSize: 14, fontWeight: 500 }}>工作台</span>
          </button>
          <button
            onClick={onLogout}
            style={{
              width: '100%',
              display: 'flex',
              alignItems: 'center',
              gap: 11,
              padding: '9px 10px',
              marginTop: 4,
              border: 'none',
              borderRadius: 9,
              cursor: 'pointer',
              textAlign: 'left',
              background: 'transparent',
              color: 'var(--ink-600)',
              transition: 'background .12s',
            }}
            onMouseEnter={(e) => { e.currentTarget.style.background = 'var(--hover)' }}
            onMouseLeave={(e) => { e.currentTarget.style.background = 'transparent' }}
          >
            <LogOut size={19} />
            <span style={{ fontSize: 14, fontWeight: 500 }}>退出登录</span>
          </button>
        </div>
      </aside>

      {/* 右侧内容区 */}
      <main style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column', background: 'var(--canvas)', overflowY: 'auto' }}>
        <AdminContent tab={tab} onOpenChat={onOpenChat} />
      </main>

      {/* Toast 提示渲染器 */}
      <ToastContainer />
    </div>
  )
}

function AdminNavButton({ item, active, onClick }: { item: AdminNavItem; active: boolean; onClick: () => void }) {
  const IconComp = item.icon
  return (
    <button
      onClick={onClick}
      style={{
        width: '100%',
        display: 'flex',
        alignItems: 'center',
        gap: 10,
        padding: '7px 10px',
        marginBottom: 1,
        border: 'none',
        borderRadius: 8,
        cursor: 'pointer',
        textAlign: 'left',
        background: active ? 'var(--active)' : 'transparent',
        color: 'var(--ink-900)',
        transition: 'background .12s',
      }}
      onMouseEnter={(e) => { if (!active) e.currentTarget.style.background = 'var(--hover)' }}
      onMouseLeave={(e) => { if (!active) e.currentTarget.style.background = 'transparent' }}
    >
      <IconComp size={17} style={{ color: active ? 'var(--ink-900)' : 'var(--ink-600)', flex: 'none' }} />
      <span style={{ fontSize: 13, fontWeight: active ? 600 : 500, flex: 1 }}>{item.label}</span>
    </button>
  )
}

/** 根据当前 tab 渲染对应的页面内容。 */
function AdminContent({ tab, onOpenChat }: { tab: string; onOpenChat?: (agentId: string) => void }) {
  const page = renderPage(tab, onOpenChat)
  if (page) {
    return (
      <Suspense fallback={<LoadingState />}>
        {page}
      </Suspense>
    )
  }

  // 未实现的页面显示占位符
  const item = allAdminItems.find((i) => i.key === tab)
  const label = item?.label ?? tab
  const placeholderStyle: CSSProperties = {
    flex: 1,
    display: 'flex',
    flexDirection: 'column',
    alignItems: 'center',
    justifyContent: 'center',
    gap: 12,
    color: 'var(--ink-500)',
  }
  return (
    <div style={placeholderStyle}>
      <div style={{ fontSize: 18, fontWeight: 600, color: 'var(--ink-700)' }}>{label}</div>
      <div style={{ fontSize: 14, color: 'var(--ink-400)' }}>该页面正在迁移中，敬请期待。</div>
    </div>
  )
}

/** 页面路由表 */
function renderPage(tab: string, onOpenChat?: (agentId: string) => void): React.ReactNode | null {
  switch (tab) {
    case 'overview': return <OverviewPage />
    case 'organizations': return <OrganizationsPage />
    case 'users': return <UsersPage />
    case 'projects': return <ProjectsPage />
    case 'audit': return <AuditPage />
    case 'clusters': return <ClustersPage />
    case 'registry': return <RegistryPage />
    case 'engine-versions': return <EngineVersionsPage />
    case 'specs': return <SpecsPage />
    case 'environments': return <EnvironmentsPage />
    case 'runtime': return <RuntimePage />
    case 'network': return <NetworkPage />
    case 'dispatch': return <DispatchPage />
    // 对话 / Embedding / Rerank 三类合并到「模型服务」一页。'embedding-models' 是
    // 上一版短暂存在过的独立页，留着这条别名免得书签和外链直接 404。
    case 'llm-keys':
    case 'embedding-models':
      return <ModelsPage />
    case 'llm-usage': return <LLMUsagePage />
    case 'smtp': return <SMTPPage />
    case 'files': return <EnterpriseFilesPage />
    case 'agents': return <AgentsAdminPage onOpenChat={onOpenChat} />
    case 'knowledge': return <KnowledgeAdminPage />
    case 'schedules': return <SchedulesAdminPage />
    case 'sessions': return <SessionsAdminPage />
    case 'traces': return <AgentTracePage />
    case 'sops': return <SopsPage />
    default: return null
  }
}
