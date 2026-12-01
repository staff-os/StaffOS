// ToolsTab.tsx — 工具：接 GET/PUT /instances/{id}/tools-config，两种渲染方式。
// - 后端返回 tools（qwenpaw）：实例上真实的工具清单，逐项开关。禁用写 agent.json
//   的 tools.builtin_tools.<name>.enabled=false，引擎每轮对话重读 agent.json，
//   故「下一轮对话生效」。
// - 后端返回 tools=null（openclaw）：内置工具编译在引擎里、实例上没有清单可读，
//   退回下方内置分组，按组开关写 openclaw.json 的 tools.deny，重启后生效。
// 两种方式的 PUT 请求体一致：deny 为完整的被禁用工具名列表。
import { useEffect, useState, type CSSProperties } from 'react'
import { Icon } from '../icons'
import type { IconName } from '../icons'
import { Btn } from '../primitives'
import { api } from '@/lib/api'

interface ToolItem {
  name: string
  description: string
  enabled: boolean
}

interface ToolsConfig {
  engine?: string | null
  deny: string[]
  tools: ToolItem[] | null
}

interface ToolGroup {
  id: string
  label: string
  icon: IconName
  tools: string[]
  sub: string
}

// openclaw 内置工具分组；工具名取自 openclaw 内置工具注册（snake_case），
// deny 中的未知名为无害空操作。
const GROUPS: ToolGroup[] = [
  { id: 'fs', label: '文件系统', icon: 'Folder', tools: ['list', 'read', 'grep', 'glob', 'ripgrep', 'write', 'edit'], sub: 'List, Read, Grep, Glob, Ripgrep, Write, Edit' },
  { id: 'web', label: '网络与浏览', icon: 'Globe', tools: ['web_search', 'web_fetch'], sub: 'Web Search, Web Fetch' },
  { id: 'supplier', label: '选品找商', icon: 'Bolt', tools: ['product_supplier_search'], sub: 'Product Supplier Search' },
  { id: 'code', label: '代码与终端', icon: 'Terminal', tools: ['bash', 'process', 'cron'], sub: 'Bash, Process, Cron' },
  { id: 'media', label: '图像与媒体', icon: 'Image', tools: ['image_generate', 'image_edit', 'see_image'], sub: 'Image Generate, Image Edit, See Image' },
  { id: 'util', label: '实用工具', icon: 'Sliders', tools: ['weather', 'time', 'location', 'listen_emails', 'unlisten_emails', 'ask_user', 'skill'], sub: 'Weather, Time, Location, Listen Emails, Unlisten Emails, Ask User, Skill' },
  { id: 'memory', label: '记忆与规划', icon: 'Server', tools: ['memory_search', 'memory_get', 'task_create', 'task_get', 'task_update', 'task_list'], sub: 'Memory Search, Memory Get, Task Create, Task Get, Task Update, Task List' },
  { id: 'collab', label: '智能体协作', icon: 'Team', tools: ['sessions_spawn', 'sessions_list', 'sessions_history', 'sessions_send'], sub: 'Sessions Spawn, Sessions List, Sessions History, Sessions Send' },
]

// 清单里工具名的中文展示；未命中的（如插件工具）回落到工具名与后端描述。
const TOOL_META: Record<string, { label: string; desc: string; group: string }> = {
  read_file: { label: '读取文件', desc: '读取工作区文件内容', group: 'fs' },
  write_file: { label: '写入文件', desc: '把内容写入文件', group: 'fs' },
  edit_file: { label: '编辑文件', desc: '按查找替换修改文件', group: 'fs' },
  grep_search: { label: '内容检索', desc: '按模式搜索文件内容', group: 'fs' },
  glob_search: { label: '文件查找', desc: '按通配符查找文件', group: 'fs' },
  send_file_to_user: { label: '发送文件', desc: '把文件发给用户', group: 'fs' },
  execute_shell_command: { label: '执行命令', desc: '在工作区执行 Shell 命令', group: 'code' },
  browser_use: { label: '浏览器操作', desc: '自动化浏览网页并交互', group: 'web' },
  web_search: { label: '联网搜索', desc: '搜索互联网上的实时信息', group: 'web' },
  web_fetch: { label: '网页抓取', desc: '抓取并阅读指定网址内容', group: 'web' },
  view_image: { label: '识别图片', desc: '把图片加载进上下文供理解', group: 'media' },
  view_video: { label: '识别视频', desc: '把视频加载进上下文供理解', group: 'media' },
  desktop_screenshot: { label: '桌面截图', desc: '截取桌面画面', group: 'media' },
  get_current_time: { label: '获取时间', desc: '获取当前日期与时间', group: 'util' },
  set_user_timezone: { label: '设置时区', desc: '设置用户所在时区', group: 'util' },
  get_token_usage: { label: 'Token 用量', desc: '查询模型 token 消耗', group: 'util' },
  list_agents: { label: '查看同事', desc: '列出可协作的其他智能体', group: 'collab' },
  chat_with_agent: { label: '与同事对话', desc: '向其他智能体提问并等待回复', group: 'collab' },
  submit_to_agent: { label: '委派任务', desc: '把后台任务交给其他智能体', group: 'collab' },
  check_agent_task: { label: '查询任务', desc: '查看已委派任务的进度', group: 'collab' },
  spawn_subagent: { label: '派生子任务', desc: '在当前工作区拆出临时子任务', group: 'collab' },
  delegate_external_agent: { label: '外部智能体', desc: '把工作委派给外部 ACP 智能体', group: 'collab' },
}

const GROUP_META: { id: string; label: string; icon: IconName }[] = [
  { id: 'fs', label: '文件系统', icon: 'Folder' },
  { id: 'code', label: '代码与终端', icon: 'Terminal' },
  { id: 'web', label: '网络与浏览', icon: 'Globe' },
  { id: 'media', label: '图像与媒体', icon: 'Image' },
  { id: 'util', label: '实用工具', icon: 'Sliders' },
  { id: 'collab', label: '智能体协作', icon: 'Team' },
  { id: 'other', label: '其他工具', icon: 'Plugin' },
]

export function ToolsTab({ agentId, readOnly = false }: { agentId: string; readOnly?: boolean }) {
  const [deny, setDeny] = useState<Set<string>>(new Set())
  const [tools, setTools] = useState<ToolItem[] | null>(null)
  const [engine, setEngine] = useState('')
  const [original, setOriginal] = useState<string>('')
  const [loaded, setLoaded] = useState(false)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  const [savedMsg, setSavedMsg] = useState('')

  useEffect(() => {
    let alive = true
    setLoading(true)
    setError('')
    setLoaded(false)
    api
      .get<ToolsConfig>(`/instances/${agentId}/tools-config`)
      .then(({ data }) => {
        if (!alive) return
        const d = new Set(data.deny || [])
        setDeny(d)
        setTools(data.tools ?? null)
        setEngine(data.engine || '')
        setOriginal(JSON.stringify([...d].sort()))
        setLoaded(true)
        setLoading(false)
      })
      .catch((e) => {
        if (!alive) return
        setError(e instanceof Error ? e.message : '加载工具配置失败')
        setLoading(false)
      })
    return () => { alive = false }
  }, [agentId])

  // 工具清单来自实例（qwenpaw）时改动下一轮对话即生效；退回内置分组（openclaw）
  // 时改的是引擎启动时读取的 deny，需重启。
  const perTool = tools !== null
  // 无实例清单时只有 openclaw 有内置分组可退（engine 为空按 openclaw 处理，兼容旧后端）。
  const groupFallback = !perTool && (!engine || engine === 'openclaw')
  const effectHint = perTool ? '下一轮对话生效' : '重启实例后生效'

  const toggleTool = (name: string) => {
    setSavedMsg('')
    setDeny((prev) => {
      const next = new Set(prev)
      if (next.has(name)) next.delete(name)
      else next.add(name)
      return next
    })
  }

  const groupOn = (g: ToolGroup) => g.tools.some((t) => !deny.has(t))

  const toggleGroup = (g: ToolGroup) => {
    setSavedMsg('')
    setDeny((prev) => {
      const next = new Set(prev)
      if (groupOn(g)) g.tools.forEach((t) => next.add(t))
      else g.tools.forEach((t) => next.delete(t))
      return next
    })
  }

  const dirty = JSON.stringify([...deny].sort()) !== original

  const save = async () => {
    if (saving || !dirty) return
    setSaving(true)
    setError('')
    setSavedMsg('')
    try {
      const { data } = await api.put<{ deny: string[] }>(`/instances/${agentId}/tools-config`, { deny: [...deny] })
      const d = new Set(data.deny || [])
      setDeny(d)
      setOriginal(JSON.stringify([...d].sort()))
      setSavedMsg(`已保存，${effectHint}`)
    } catch (e) {
      setError(e instanceof Error ? e.message : '保存失败')
    } finally {
      setSaving(false)
    }
  }

  // 按分组归拢实例清单；未识别的工具落到「其他工具」。
  const sections = GROUP_META
    .map((g) => ({
      ...g,
      items: (tools || []).filter((t) => (TOOL_META[t.name]?.group ?? 'other') === g.id),
    }))
    .filter((s) => s.items.length > 0)

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 7, fontSize: 13, fontWeight: 600, color: 'var(--ink-700)' }}>
          <Icon.Sliders size={15} />
          工具
        </div>
        <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 4 }}>
          {perTool
            ? `关闭后该工具不再提供给智能体（${effectHint}）。`
            : groupFallback
              ? `关闭某组将禁用其下全部工具（写入 openclaw tools.deny，${effectHint}）。`
              : '工具由工作引擎自行管理。'}
        </div>
      </div>

      {loading ? (
        <Hint text="加载中…" />
      ) : !loaded ? (
        <Hint text={error || '加载工具配置失败'} danger />
      ) : perTool && sections.length === 0 ? (
        <Hint text="未读取到该智能体的工具清单，请确认实例已启动完成后重试。" />
      ) : !perTool && !groupFallback ? (
        <Hint text="当前工作引擎暂不支持在此管理工具。" />
      ) : (
        <>
          {perTool ? (
            sections.map((s) => {
              const G = Icon[s.icon]
              return (
                <div key={s.id} style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 7, fontSize: 12.5, fontWeight: 600, color: 'var(--ink-600)' }}>
                    <G size={14} style={{ color: 'var(--ink-400)' }} />
                    {s.label}
                  </div>
                  <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
                    {s.items.map((t) => {
                      const meta = TOOL_META[t.name]
                      return (
                        <div key={t.name} style={CARD}>
                          <div style={{ flex: 1, minWidth: 0 }}>
                            <div style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-900)' }}>{meta?.label || t.name}</div>
                            <div style={{ fontSize: 11.5, color: 'var(--ink-400)', lineHeight: 1.5, marginTop: 3 }}>
                              {meta?.desc || t.description || '—'}
                            </div>
                            <div className="mono" style={{ fontSize: 10.5, color: 'var(--ink-300)', marginTop: 4 }}>{t.name}</div>
                          </div>
                          <Switch on={!deny.has(t.name)} onClick={() => toggleTool(t.name)} disabled={readOnly} />
                        </div>
                      )
                    })}
                  </div>
                </div>
              )
            })
          ) : (
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
              {GROUPS.map((g) => {
                const G = Icon[g.icon]
                const on = groupOn(g)
                return (
                  <div key={g.id} style={CARD}>
                    <span style={{ width: 34, height: 34, borderRadius: 10, background: 'var(--ink-900)', color: '#fff', display: 'inline-flex', alignItems: 'center', justifyContent: 'center', flex: 'none' }}>
                      <G size={17} />
                    </span>
                    <div style={{ flex: 1, minWidth: 0 }}>
                      <div style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-900)' }}>{g.label}</div>
                      <div style={{ fontSize: 11.5, color: 'var(--ink-400)', lineHeight: 1.5, marginTop: 3 }}>{g.sub}</div>
                    </div>
                    <Switch on={on} onClick={() => toggleGroup(g)} disabled={readOnly} />
                  </div>
                )
              })}
            </div>
          )}

          <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
            {!readOnly && (
              <>
                <Btn variant="primary" onClick={save} style={{ opacity: dirty ? 1 : 0.5 }}>{saving ? '保存中…' : '保存'}</Btn>
                {savedMsg && <span style={{ fontSize: 12.5, color: 'var(--ok)' }}>{savedMsg}</span>}
                {error && <span style={{ fontSize: 12.5, color: 'var(--danger)' }}>{error}</span>}
              </>
            )}
            {engine && (
              <span className="mono" style={{ marginLeft: 'auto', fontSize: 11, color: 'var(--ink-400)' }}>{engine}</span>
            )}
          </div>
        </>
      )}
    </div>
  )
}

const CARD: CSSProperties = {
  display: 'flex',
  alignItems: 'flex-start',
  gap: 12,
  padding: 14,
  border: '1px solid var(--line-2)',
  borderRadius: 13,
  background: '#fff',
}

function Switch({ on, onClick, disabled }: { on: boolean; onClick: () => void; disabled?: boolean }) {
  return (
    <button
      onClick={onClick}
      disabled={disabled}
      style={{ width: 40, height: 23, borderRadius: 12, border: 'none', cursor: disabled ? 'default' : 'pointer', flex: 'none', background: on ? 'var(--ok)' : 'var(--line-2)', position: 'relative', transition: 'background .18s', padding: 0, opacity: disabled ? 0.7 : 1 }}
    >
      <span style={{ position: 'absolute', top: 2.5, left: on ? 20 : 2.5, width: 18, height: 18, borderRadius: '50%', background: '#fff', boxShadow: '0 1px 3px rgba(0,0,0,.25)', transition: 'left .18s' }} />
    </button>
  )
}

function Hint({ text, danger }: { text: string; danger?: boolean }) {
  return <div style={{ padding: '40px 8px', textAlign: 'center', fontSize: 13, color: danger ? 'var(--danger)' : 'var(--ink-400)' }}>{text}</div>
}
