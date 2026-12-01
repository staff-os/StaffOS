// AgentEditPanel.tsx — 智能体编辑面板（8 标签页：基本设置 / 工具 / 技能 / MCP / 知识库 / 模型设置 / 工作引擎 / 核心文件）
// 非弹窗：内联渲染于主区域，覆盖智能体列表；顶部「返回列表」回到列表。各 tab 接真实后端。
import { useEffect, useState } from 'react'
import { Icon } from '../icons'
import type { IconName } from '../icons'
import { Avatar, Btn, Modal } from '../primitives'
import { api } from '@/lib/api'
import { sopApi } from '@/admin/api'
import { useWorkbenchStore } from '@/store/workbench'
import { useAgentById } from '../useAgentos'
import { IdentityTab, type IdentityDraft } from './IdentityTab'
import { CoreFilesTab } from './CoreFilesTab'
import { SkillsTab, type SkillItem } from './SkillsTab'
import { SopTab } from './SopTab'
import { KnowledgeTab } from './KnowledgeTab'
import { ToolsTab } from './ToolsTab'
import { EngineTab } from './EngineTab'
import { McpTab } from './McpTab'
import { ApiAccessTab } from './ApiAccessTab'
import { ConfigVersionsTab } from './ConfigVersionsTab'
import { WebhooksTab } from './WebhooksTab'
import { PermissionsTab } from './PermissionsTab'
import { MemoryTab } from './MemoryTab'

// 没有 'model'：模型由管理员在管理端「模型」统一配置，智能体不再各存一份。
export type Tab = 'identity' | 'tools' | 'skills' | 'sop' | 'mcp' | 'knowledge' | 'engine' | 'files' | 'memory' | 'api' | 'versions' | 'webhooks' | 'permissions'

const NAV: { id: Tab; label: string; icon: IconName }[] = [
  { id: 'identity', label: '基本设置', icon: 'User' },
  { id: 'tools', label: '工具', icon: 'Sliders' },
  { id: 'skills', label: '技能', icon: 'Skill' },
  { id: 'sop', label: 'SOP', icon: 'ClipboardList' },
  { id: 'mcp', label: 'MCP', icon: 'Plugin' },
  { id: 'knowledge', label: '知识库', icon: 'Folder' },
  { id: 'engine', label: '工作引擎', icon: 'Server' },
  { id: 'files', label: '核心文件', icon: 'Book' },
  { id: 'memory', label: '记忆', icon: 'Brain' },
  { id: 'api', label: 'API 访问', icon: 'Code' },
  { id: 'versions', label: '配置版本', icon: 'Clock' },
  { id: 'webhooks', label: '事件推送', icon: 'Globe' },
  { id: 'permissions', label: '工具权限', icon: 'Shield' },
]

// 组织内共享（guest）不提供的运维面：工作引擎依赖 GET /instances/{id}（含 env_vars，需 viewer），
// 核心文件的读写端点要求 admin，guest 请求都会 403，整页隐藏而不是展示错误。
//
// 配置版本与工具权限也在此列：两者是只读信息，但端点门槛是 viewer，而 guest 的
// 级别低于 viewer（见 instance_member_service.check_instance_access）。不隐藏就会
// 出现这个仓库明确要避免的那种「列表里看得到、点进去 403」。
const HIDDEN_FOR_GUEST = new Set<Tab>([
  'engine', 'files', 'memory', 'api', 'webhooks', 'versions', 'permissions',
])

const emptyDraft: IdentityDraft = { name: '', description: '', style: '', avatarUrl: '' }

export function AgentEditPanel({
  agentId,
  onBack,
  onSaved,
  initialTab,
}: {
  agentId: string
  onBack: () => void
  onSaved?: () => void
  initialTab?: Tab
}) {
  const ag = useAgentById(agentId)
  // 组织内共享而来的智能体（后端 my_role=guest）：可看不可改，写操作后端也会 403。
  const readOnly = ag?.readOnly === true
  const [tab, setTab] = useState<Tab>(initialTab ?? 'identity')
  const [draft, setDraft] = useState<IdentityDraft>(emptyDraft)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [skillCount, setSkillCount] = useState<number | null>(null)
  const [sopCount, setSopCount] = useState<number | null>(null)
  const [kbCount, setKbCount] = useState<number | null>(null)
  const [restartOpen, setRestartOpen] = useState(false)
  const [restarting, setRestarting] = useState(false)
  const [restartErr, setRestartErr] = useState('')
  const [restartMsg, setRestartMsg] = useState('')

  useEffect(() => {
    if (!ag) return
    setTab(initialTab ?? 'identity')
    setDraft({ name: ag.name, description: ag.desc || '', style: ag.style || '', avatarUrl: ag.avatarUrl || '' })
    setErr('')
    setBusy(false)
    setRestartOpen(false)
    setRestarting(false)
    setRestartErr('')
    setRestartMsg('')
    // 预取技能数用于导航计数（技能页自行管理列表与启用态）。
    setSkillCount(null)
    api
      .get<SkillItem[]>(`/instances/${ag.id}/skills`)
      .then(({ data }) => setSkillCount(data?.length ?? 0))
      .catch(() => setSkillCount(null))
    // 预取已安装 SOP 数用于导航计数。
    setSopCount(null)
    sopApi
      .listInstanceSops(ag.id)
      .then(({ data }) => setSopCount(data?.length ?? 0))
      .catch(() => setSopCount(null))
    // 同上，预取已关联知识库数用于导航计数。
    setKbCount(null)
    api
      .get<unknown[]>(`/instances/${ag.id}/knowledge-bases`)
      .then(({ data }) => setKbCount(data?.length ?? 0))
      .catch(() => setKbCount(null))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [agentId, initialTab])

  if (!ag) {
    return (
      <div style={{ flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center', color: 'var(--ink-500)', fontSize: 14 }}>
        未找到该智能体。
        <Btn variant="quiet" onClick={onBack} style={{ marginLeft: 12 }}>返回列表</Btn>
      </div>
    )
  }

  const nav = readOnly ? NAV.filter((n) => !HIDDEN_FOR_GUEST.has(n.id)) : NAV
  const activeTab: Tab = readOnly && HIDDEN_FOR_GUEST.has(tab) ? 'identity' : tab

  const saveIdentity = async () => {
    if (busy) return
    setBusy(true)
    setErr('')
    try {
      // 头像上传走独立端点（已持久化 key）；此处仅当用户手填外链 URL 时才回写 avatar_url，
      // 避免把上传所得的短时签名 URL 覆盖掉数据库里的存储 key。
      const avatar = draft.avatarUrl.trim()
      const isManualUrl = /^https?:\/\//i.test(avatar)
      await api.patch(`/instances/${ag.id}/agent-profile`, {
        name: draft.name.trim() || undefined,
        description: draft.description,
        style: draft.style,
        avatar_url: isManualUrl ? avatar : undefined,
      })
      await useWorkbenchStore.getState().fetchAvailableInstances()
      onSaved?.()
      onBack()
    } catch (e) {
      setErr(e instanceof Error ? e.message : '保存失败，请稍后重试')
      setBusy(false)
    }
  }

  const doRestart = async () => {
    if (restarting) return
    setRestarting(true)
    setRestartErr('')
    try {
      await api.post(`/instances/${ag.id}/restart`)
      setRestartOpen(false)
      setRestartMsg('已触发重启，实例将在数秒后恢复')
      window.setTimeout(() => setRestartMsg(''), 6000)
    } catch (e) {
      setRestartErr(e instanceof Error ? e.message : '重启失败，请稍后重试')
    } finally {
      setRestarting(false)
    }
  }

  return (
    <div style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column', background: '#fff' }}>
      {/* header */}
      <div
        style={{
          flex: 'none',
          display: 'flex',
          alignItems: 'center',
          gap: 14,
          padding: '14px 22px',
          borderBottom: '1px solid var(--line)',
        }}
      >
        <Btn variant="quiet" onClick={onBack}>
          <Icon.ChevronR size={16} style={{ transform: 'rotate(180deg)' }} />
          返回列表
        </Btn>
        <div style={{ width: 1, height: 22, background: 'var(--line-2)', flex: 'none' }} />
        <Avatar agent={{ ...ag, name: draft.name || ag.name, avatarUrl: draft.avatarUrl || ag.avatarUrl }} size={40} radius={12} />
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ fontSize: 16, fontWeight: 700, color: 'var(--ink-900)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
            {draft.name || ag.name}
          </div>
          <div className="mono" style={{ fontSize: 11, color: 'var(--ink-400)', marginTop: 2 }}>
            ID: {ag.id}
          </div>
        </div>
        {restartMsg && (
          <span style={{ fontSize: 12.5, color: 'var(--ink-500)', flex: 'none' }}>{restartMsg}</span>
        )}
        {readOnly ? (
          <span
            style={{
              flex: 'none',
              display: 'inline-flex',
              alignItems: 'center',
              gap: 6,
              fontSize: 12.5,
              color: 'var(--ink-500)',
              background: 'var(--hover)',
              border: '1px solid var(--line-2)',
              borderRadius: 8,
              padding: '5px 10px',
            }}
            title="该智能体由其他成员共享给组织，你只能查看与对话"
          >
            <Icon.Globe size={14} />
            共享·只读
          </span>
        ) : (
          <Btn variant="ghost" onClick={() => setRestartOpen(true)} title="重启该智能体实例">
            <Icon.Restart size={15} />
            重启
          </Btn>
        )}
      </div>

      {/* body: nav + content */}
      <div style={{ flex: 1, minHeight: 0, display: 'flex' }}>
        <nav style={{ flex: 'none', width: 184, borderRight: '1px solid var(--line)', padding: '16px 14px', display: 'flex', flexDirection: 'column', gap: 3 }}>
          {nav.map((n) => {
            const G = Icon[n.icon]
            const on = activeTab === n.id
            const count =
              n.id === 'skills' ? skillCount ?? undefined
                : n.id === 'sop' ? sopCount ?? undefined
                  : n.id === 'knowledge' ? kbCount ?? undefined
                    : undefined
            return (
              <button
                key={n.id}
                onClick={() => setTab(n.id)}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: 11,
                  padding: '9px 11px',
                  borderRadius: 9,
                  border: 'none',
                  background: on ? 'var(--active)' : 'transparent',
                  color: on ? 'var(--ink-900)' : 'var(--ink-600)',
                  fontSize: 13.5,
                  fontWeight: on ? 600 : 500,
                  cursor: 'pointer',
                  textAlign: 'left',
                  transition: 'background .12s',
                }}
                onMouseEnter={(e) => { if (!on) e.currentTarget.style.background = 'var(--hover)' }}
                onMouseLeave={(e) => { if (!on) e.currentTarget.style.background = 'transparent' }}
              >
                <G size={17} style={{ color: on ? 'var(--ink-700)' : 'var(--ink-400)', flex: 'none' }} />
                <span style={{ flex: 1 }}>{n.label}</span>
                {count !== undefined && count > 0 && (
                  <span className="mono" style={{ fontSize: 10.5, color: 'var(--ink-400)', flex: 'none' }}>{count}</span>
                )}
              </button>
            )
          })}
        </nav>

        <div style={{ flex: 1, minWidth: 0, overflowY: 'auto', padding: '24px 30px', display: 'flex', flexDirection: 'column' }}>
          {activeTab === 'files' ? (
            <div style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column' }}>
              <CoreFilesTab agentId={ag.id} runtime={ag.runtime} />
            </div>
          ) : (
            <div style={{ maxWidth: 940 }}>
              {activeTab === 'identity' && <IdentityTab agent={ag} draft={draft} onChange={(p) => setDraft((d) => ({ ...d, ...p }))} readOnly={readOnly} />}
              {activeTab === 'skills' && <SkillsTab agentId={ag.id} agentName={ag.name} onCountChange={setSkillCount} readOnly={readOnly} />}
              {activeTab === 'sop' && <SopTab agentId={ag.id} agentName={ag.name} onCountChange={setSopCount} readOnly={readOnly} />}
              {activeTab === 'mcp' && <McpTab agentId={ag.id} readOnly={readOnly} />}
              {activeTab === 'knowledge' && <KnowledgeTab agentId={ag.id} onCountChange={setKbCount} readOnly={readOnly} />}
              {activeTab === 'engine' && <EngineTab agentId={ag.id} />}
              {activeTab === 'tools' && <ToolsTab agentId={ag.id} readOnly={readOnly} />}
              {activeTab === 'memory' && <MemoryTab agentId={ag.id} readOnly={readOnly} />}
              {activeTab === 'api' && <ApiAccessTab agentId={ag.id} readOnly={readOnly} />}
              {activeTab === 'versions' && <ConfigVersionsTab agentId={ag.id} readOnly={readOnly} />}
              {activeTab === 'webhooks' && <WebhooksTab agentId={ag.id} readOnly={readOnly} />}
              {activeTab === 'permissions' && <PermissionsTab agentId={ag.id} />}
            </div>
          )}
        </div>
      </div>

      {/* footer */}
      {activeTab === 'identity' && !readOnly && (
        <div
          style={{
            flex: 'none',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'flex-end',
            gap: 12,
            padding: '12px 22px',
            borderTop: '1px solid var(--line)',
          }}
        >
          {err && <span style={{ flex: 1, fontSize: 12.5, color: 'var(--danger)' }}>{err}</span>}
          <Btn variant="primary" onClick={saveIdentity}>
            {busy ? '保存中…' : '保存'}
          </Btn>
        </div>
      )}

      <Modal open={restartOpen} onClose={() => !restarting && setRestartOpen(false)} width={480}>
        <div style={{ padding: '22px 24px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 14 }}>
            <span style={{ width: 38, height: 38, borderRadius: 11, background: 'rgba(220,150,40,.12)', color: 'var(--warn, #d8861f)', display: 'inline-flex', alignItems: 'center', justifyContent: 'center', flex: 'none' }}>
              <Icon.Restart size={19} />
            </span>
            <div style={{ flex: 1, minWidth: 0 }}>
              <div style={{ fontSize: 16, fontWeight: 700, color: 'var(--ink-900)' }}>重启智能体</div>
              <div style={{ fontSize: 12.5, color: 'var(--ink-400)', marginTop: 1 }}>重启期间服务将短暂不可用</div>
            </div>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '10px 12px', border: '1px solid var(--line-2)', borderRadius: 12, marginBottom: 14 }}>
            <Avatar agent={{ ...ag, name: draft.name || ag.name, avatarUrl: draft.avatarUrl || ag.avatarUrl }} size={36} radius={11} />
            <div style={{ minWidth: 0 }}>
              <div style={{ fontSize: 14, fontWeight: 600, color: 'var(--ink-900)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{draft.name || ag.name}</div>
              <div className="mono" style={{ fontSize: 11.5, color: 'var(--ink-400)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{ag.id}</div>
            </div>
          </div>

          <div style={{ fontSize: 13, lineHeight: 1.65, color: 'var(--ink-600)', marginBottom: 16 }}>
            重启该智能体将会：
            <ul style={{ margin: '8px 0 0', paddingLeft: 18 }}>
              <li>停止实例内所有正在运行的进程</li>
              <li>重启期间服务暂时不可用</li>
              <li>中断进行中的对话与任务</li>
            </ul>
          </div>

          {restartErr && (
            <div style={{ fontSize: 12.5, color: 'var(--danger)', marginBottom: 12 }}>{restartErr}</div>
          )}

          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10 }}>
            <Btn variant="quiet" onClick={() => !restarting && setRestartOpen(false)}>取消</Btn>
            <Btn variant="primary" onClick={doRestart}>
              <Icon.Restart size={15} />
              {restarting ? '重启中…' : '确认重启'}
            </Btn>
          </div>
        </div>
      </Modal>
    </div>
  )
}
