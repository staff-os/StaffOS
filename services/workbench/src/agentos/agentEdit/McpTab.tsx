// McpTab.tsx — MCP 服务管理：接 GET/POST/PUT/DELETE /instances/{id}/mcp-servers
// 每条记录展示名称、传输方式、命令/URL、来源标签、状态徽标。
// 支持添加/编辑/删除，以及手动同步到实例配置文件。
import { useEffect, useMemo, useState, type CSSProperties } from 'react'
import { useTranslation } from 'react-i18next'
import { Icon } from '../icons'
import { Btn, Modal, Badge } from '../primitives'
import { api } from '@/lib/api'

interface McpServerInfo {
  id: string
  instance_id: string
  name: string
  transport: string
  command: string | null
  url: string | null
  args: Record<string, unknown> | null
  env: Record<string, string> | null
  headers: Record<string, string> | null
  is_active: boolean
  source: string
  source_gene_id: string | null
  created_at: string
  sync_status?: string
}

interface McpToolInfo {
  name: string
  description: string
  input_schema: Record<string, unknown>
}

interface McpToolTestResult {
  success: boolean
  result: unknown
  error: string | null
}

type Transport = 'stdio' | 'http' | 'sse'
// 表单的配置方式：JSON 粘贴导入，或按传输方式逐字段填写
type FormMode = 'json' | Transport

const SOURCE_LABELS: Record<string, string> = {
  manual: '手动',
  agent: 'Agent 创建',
  template: '模板',
}

const TRANSPORT_LABELS: Record<Transport, string> = {
  stdio: 'stdio（本地进程）',
  http: 'HTTP（Streamable）',
  sse: 'SSE（HTTP 流）',
}

const MODE_TABS: { key: FormMode; label: string }[] = [
  { key: 'json', label: 'JSON' },
  { key: 'stdio', label: 'Stdio（本地）' },
  { key: 'http', label: 'HTTP' },
  { key: 'sse', label: 'SSE' },
]

const JSON_PLACEHOLDER = `粘贴 Claude Desktop / Cursor 或自定义配置：

{
  "mcpServers": {
    "my-server": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-everything"],
      "env": { "API_KEY": "sk-xxx" }
    },
    "my-remote": {
      "type": "http",
      "url": "https://example.com/mcp",
      "headers": { "Authorization": "Bearer sk-xxx" }
    }
  }
}`

function argsToText(args: Record<string, unknown> | null): string {
  if (!args) return ''
  const argv = args.argv
  if (Array.isArray(argv)) return argv.join(' ')
  if (Array.isArray(args)) return (args as unknown[]).join(' ')
  return ''
}

function textToArgs(text: string): Record<string, unknown> {
  const trimmed = text.trim()
  if (!trimmed) return {}
  const argv = trimmed.split(/\s+/).filter(Boolean)
  return { argv }
}

/** 环境变量与请求头共用「每行 KEY=VALUE」的文本编辑格式。 */
function kvToText(kv: Record<string, string> | null): string {
  if (!kv) return ''
  return Object.entries(kv)
    .map(([k, v]) => `${k}=${v}`)
    .join('\n')
}

function textToKv(text: string): Record<string, string> {
  const kv: Record<string, string> = {}
  for (const line of text.split('\n')) {
    const trimmed = line.trim()
    if (!trimmed) continue
    const eq = trimmed.indexOf('=')
    if (eq < 0) continue
    const key = trimmed.slice(0, eq).trim()
    const val = trimmed.slice(eq + 1).trim()
    if (key) kv[key] = val
  }
  return kv
}

interface ParsedServer {
  name: string
  transport: Transport
  command: string | null
  url: string | null
  args: string[]
  env: Record<string, string>
  headers: Record<string, string>
}

interface ParseResult {
  servers: ParsedServer[]
  errors: string[]
  warnings: string[]
}

/** 归一化各家配置里的 transport 写法；缺省时按有无 url 推断。 */
function normalizeTransport(entry: Record<string, unknown>): Transport {
  const raw = entry.type ?? entry.transport
  const t = typeof raw === 'string' ? raw.trim().toLowerCase() : ''
  if (t === 'sse') return 'sse'
  if (t === 'http' || t === 'streamable_http' || t === 'streamablehttp' || t === 'http-stream') return 'http'
  if (t === 'stdio') return 'stdio'
  return entry.url ? 'http' : 'stdio'
}

/** 把 env/headers 节点转成字符串映射；缺省返回空对象，类型不对返回 null。 */
function toStringMap(raw: unknown): Record<string, string> | null {
  if (raw == null) return {}
  if (typeof raw !== 'object' || Array.isArray(raw)) return null
  const out: Record<string, string> = {}
  for (const [k, v] of Object.entries(raw as Record<string, unknown>)) {
    out[k] = v == null ? '' : String(v)
  }
  return out
}

/** 解析粘贴的 MCP JSON，兼容 mcpServers 包裹、裸映射、单个 server 三种写法。 */
export function parseMcpJson(text: string): ParseResult {
  const trimmed = text.trim()
  if (!trimmed) return { servers: [], errors: [], warnings: [] }

  let root: unknown
  try {
    root = JSON.parse(trimmed)
  } catch (e) {
    return { servers: [], errors: [`JSON 格式错误：${e instanceof Error ? e.message : String(e)}`], warnings: [] }
  }
  if (!root || typeof root !== 'object' || Array.isArray(root)) {
    return { servers: [], errors: ['JSON 根节点必须是对象'], warnings: [] }
  }

  const obj = root as Record<string, unknown>
  const wrapped = obj.mcpServers ?? obj.servers
  let entries: [string, unknown][]
  if (wrapped && typeof wrapped === 'object' && !Array.isArray(wrapped)) {
    entries = Object.entries(wrapped as Record<string, unknown>)
  } else if (typeof obj.name === 'string' && (obj.command || obj.url)) {
    entries = [[obj.name, obj]]
  } else {
    entries = Object.entries(obj)
  }

  const servers: ParsedServer[] = []
  const errors: string[] = []
  const warnings: string[] = []
  const seen = new Set<string>()

  for (const [key, value] of entries) {
    const name = key.trim()
    if (!name) {
      errors.push('存在名称为空的服务')
      continue
    }
    if (!value || typeof value !== 'object' || Array.isArray(value)) {
      errors.push(`${name}：配置必须是对象`)
      continue
    }
    if (seen.has(name)) {
      errors.push(`${name}：名称重复`)
      continue
    }
    seen.add(name)

    const entry = value as Record<string, unknown>
    const transport = normalizeTransport(entry)
    const command = typeof entry.command === 'string' ? entry.command.trim() : ''
    const url = typeof entry.url === 'string' ? entry.url.trim() : ''

    if (transport === 'stdio' && !command) {
      errors.push(`${name}：stdio 缺少 command`)
      continue
    }
    if (transport !== 'stdio' && !url) {
      errors.push(`${name}：${transport === 'sse' ? 'SSE' : 'HTTP'} 缺少 url`)
      continue
    }

    const args: string[] = []
    if (Array.isArray(entry.args)) {
      for (const a of entry.args) args.push(String(a))
    } else if (entry.args != null) {
      warnings.push(`${name}：args 不是数组，已忽略`)
    }

    const env = toStringMap(entry.env)
    if (env === null) warnings.push(`${name}：env 不是对象，已忽略`)

    const headers = toStringMap(entry.headers)
    if (headers === null) warnings.push(`${name}：headers 不是对象，已忽略`)
    else if (transport === 'stdio' && Object.keys(headers).length > 0) {
      warnings.push(`${name}：stdio 不支持 headers，已忽略`)
    }

    if (entry.disabled === true) warnings.push(`${name}：disabled 字段不生效，导入后默认启用`)

    servers.push({
      name,
      transport,
      command: transport === 'stdio' ? command : null,
      url: transport === 'stdio' ? null : url,
      args: transport === 'stdio' ? args : [],
      env: env ?? {},
      headers: transport === 'stdio' ? {} : headers ?? {},
    })
  }

  if (servers.length === 0 && errors.length === 0) errors.push('未解析到任何 MCP 服务')
  return { servers, errors, warnings }
}

export function McpTab({ agentId, readOnly = false }: { agentId: string; readOnly?: boolean }) {
  const [servers, setServers] = useState<McpServerInfo[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [syncing, setSyncing] = useState(false)
  const [syncMsg, setSyncMsg] = useState('')
  const [formOpen, setFormOpen] = useState(false)
  const [editing, setEditing] = useState<McpServerInfo | null>(null)
  const [deleteTarget, setDeleteTarget] = useState<McpServerInfo | null>(null)

  const load = () => {
    setLoading(true)
    setError('')
    api
      .get<{ data: McpServerInfo[] } | McpServerInfo[]>(`/instances/${agentId}/mcp-servers`)
      .then(({ data }) => {
        const list = Array.isArray(data) ? data : (data as { data: McpServerInfo[] }).data ?? []
        setServers(list)
      })
      .catch((e) => {
        setError(e instanceof Error ? e.message : '加载 MCP 服务列表失败')
      })
      .finally(() => setLoading(false))
  }

  useEffect(() => {
    load()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [agentId])

  const doSync = async () => {
    if (syncing) return
    setSyncing(true)
    setSyncMsg('')
    try {
      const { data } = await api.post(`/instances/${agentId}/mcp-servers/sync`)
      const msg = (data as { message?: string })?.message || '同步完成'
      setSyncMsg(msg)
    } catch (e) {
      setSyncMsg(e instanceof Error ? e.message : '同步失败')
    } finally {
      setSyncing(false)
    }
  }

  const openAdd = () => {
    setEditing(null)
    setFormOpen(true)
  }

  const openEdit = (s: McpServerInfo) => {
    setEditing(s)
    setFormOpen(true)
  }

  const handleDelete = async () => {
    if (!deleteTarget) return
    try {
      await api.delete(`/instances/${agentId}/mcp-servers/${deleteTarget.id}`)
      setDeleteTarget(null)
      load()
    } catch (e) {
      setError(e instanceof Error ? e.message : '删除失败')
      setDeleteTarget(null)
    }
  }

  const onSaved = () => {
    setFormOpen(false)
    load()
  }

  const handleToggle = async (s: McpServerInfo) => {
    try {
      await api.put(`/instances/${agentId}/mcp-servers/${s.id}`, { is_active: !s.is_active })
      setServers((prev) => prev.map((item) => item.id === s.id ? { ...item, is_active: !item.is_active } : item))
    } catch (e) {
      setError(e instanceof Error ? e.message : '更新状态失败')
    }
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 7, fontSize: 13, fontWeight: 600, color: 'var(--ink-700)' }}>
          <Icon.Plugin size={15} />
          MCP 服务
        </div>
        <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 4 }}>
          管理 MCP Server，同步后智能体可调用对应工具。新增/修改后自动同步到实例配置文件。
        </div>
      </div>

      <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
        {!readOnly && (
          <>
            <Btn variant="ghost" onClick={doSync} style={{ opacity: syncing ? 0.6 : 1 }}>
              {syncing ? '同步中…' : '同步到实例'}
            </Btn>
            {syncMsg && (
              <span style={{ fontSize: 12.5, color: syncMsg.includes('失败') ? 'var(--danger)' : 'var(--ok)' }}>
                {syncMsg}
              </span>
            )}
          </>
        )}
      </div>

      {loading ? (
        <div style={{ padding: '40px 8px', textAlign: 'center', fontSize: 13, color: 'var(--ink-400)' }}>加载中…</div>
      ) : error ? (
        <div style={{ padding: '40px 8px', textAlign: 'center', fontSize: 13, color: 'var(--danger)' }}>{error}</div>
      ) : servers.length === 0 ? (
        <div style={{ padding: '48px 8px', textAlign: 'center', fontSize: 13, color: 'var(--ink-400)' }}>
          暂无 MCP 服务。
          {!readOnly && '点击下方添加。'}
        </div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 11 }}>
          {servers.map((s) => (
            <McpCard
              key={s.id}
              s={s}
              agentId={agentId}
              readOnly={readOnly}
              onToggle={() => handleToggle(s)}
              onEdit={() => openEdit(s)}
              onDelete={() => setDeleteTarget(s)}
            />
          ))}
        </div>
      )}

      {!readOnly && !loading && (
        <button
          onClick={openAdd}
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            gap: 8,
            padding: 14,
            border: '1.5px dashed var(--line-2)',
            borderRadius: 13,
            background: 'transparent',
            color: 'var(--ink-500)',
            cursor: 'pointer',
            fontSize: 13,
            fontWeight: 500,
          }}
          onMouseEnter={(e) => {
            e.currentTarget.style.borderColor = 'var(--ink-300)'
            e.currentTarget.style.background = 'var(--rail)'
          }}
          onMouseLeave={(e) => {
            e.currentTarget.style.borderColor = 'var(--line-2)'
            e.currentTarget.style.background = 'transparent'
          }}
        >
          <Icon.Plus size={16} />
          添加 MCP 服务
        </button>
      )}

      {formOpen && (
        <McpServerForm
          agentId={agentId}
          editing={editing}
          existingNames={servers.filter((s) => s.id !== editing?.id).map((s) => s.name)}
          onSaved={onSaved}
          onRefresh={load}
          onCancel={() => setFormOpen(false)}
        />
      )}

      <Modal open={!!deleteTarget} onClose={() => setDeleteTarget(null)} width={440}>
        <div style={{ padding: '22px 24px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 14 }}>
            <span style={{ width: 38, height: 38, borderRadius: 11, background: 'rgba(220,80,80,.1)', color: 'var(--danger)', display: 'inline-flex', alignItems: 'center', justifyContent: 'center', flex: 'none' }}>
              <Icon.Trash size={19} />
            </span>
            <div style={{ flex: 1, minWidth: 0 }}>
              <div style={{ fontSize: 16, fontWeight: 700, color: 'var(--ink-900)' }}>删除 MCP 服务</div>
              <div style={{ fontSize: 12.5, color: 'var(--ink-400)', marginTop: 1 }}>
                删除后将同步移除实例配置中的该 MCP Server。
              </div>
            </div>
          </div>
          {deleteTarget && (
            <div style={{ padding: '10px 12px', border: '1px solid var(--line-2)', borderRadius: 12, marginBottom: 14, fontSize: 13, color: 'var(--ink-700)' }}>
              <span style={{ fontWeight: 600 }}>{deleteTarget.name}</span>
              <span style={{ color: 'var(--ink-400)', marginLeft: 8 }}>{deleteTarget.transport}</span>
            </div>
          )}
          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10 }}>
            <Btn variant="quiet" onClick={() => setDeleteTarget(null)}>取消</Btn>
            <Btn variant="primary" onClick={handleDelete} style={{ background: 'var(--danger)', borderColor: 'var(--danger)' }}>确认删除</Btn>
          </div>
        </div>
      </Modal>
    </div>
  )
}

function McpCard({
  s,
  agentId,
  readOnly,
  onToggle,
  onEdit,
  onDelete,
}: {
  s: McpServerInfo
  agentId: string
  readOnly: boolean
  onToggle: () => void
  onEdit: () => void
  onDelete: () => void
}) {
  const { t } = useTranslation()
  const [toggling, setToggling] = useState(false)
  const [toolsOpen, setToolsOpen] = useState(false)
  const [tools, setTools] = useState<McpToolInfo[] | null>(null)
  const [toolsLoading, setToolsLoading] = useState(false)
  const [toolsError, setToolsError] = useState('')
  const [testTool, setTestTool] = useState<McpToolInfo | null>(null)

  const isStdio = s.transport === 'stdio'
  const cmd = isStdio ? s.command : s.url
  const argsText = argsToText(s.args)
  const sourceLabel = SOURCE_LABELS[s.source] || s.source

  const loadTools = async () => {
    setToolsLoading(true)
    setToolsError('')
    try {
      const { data } = await api.get(`/instances/${agentId}/mcp-servers/${s.id}/tools`)
      const list = Array.isArray(data) ? data : (data as { data: McpToolInfo[] }).data ?? []
      setTools(list)
    } catch (e) {
      setToolsError(e instanceof Error ? e.message : t('mcp.tool.loadFailed'))
    } finally {
      setToolsLoading(false)
    }
  }

  const toggleTools = () => {
    const next = !toolsOpen
    setToolsOpen(next)
    if (next && tools === null && !toolsLoading) {
      loadTools()
    }
  }

  const handleToggle = async () => {
    if (toggling) return
    setToggling(true)
    onToggle()
    setToggling(false)
  }

  return (
    <div style={CARD}>
      <span style={{ width: 40, height: 40, borderRadius: 11, background: 'var(--hover)', color: 'var(--ink-700)', display: 'inline-flex', alignItems: 'center', justifyContent: 'center', flex: 'none' }}>
        <Icon.Plugin size={20} />
      </span>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 9, flexWrap: 'wrap' }}>
          <span style={{ fontSize: 14, fontWeight: 600, color: 'var(--ink-900)' }}>{s.name}</span>
          <span style={{ fontSize: 11, color: 'var(--ink-400)', background: 'var(--hover)', border: '1px solid var(--line-2)', borderRadius: 6, padding: '1px 6px' }}>
            {s.transport}
          </span>
          <span style={{ fontSize: 11, color: 'var(--ink-500)' }}>{t('mcp.tab.sourceLabel')}: {sourceLabel}</span>
        </div>
        <div style={{ fontSize: 12, color: 'var(--ink-500)', marginTop: 4 }} className="mono">
          {cmd || '—'}{argsText ? ` ${argsText}` : ''}
        </div>
        {s.env && Object.keys(s.env).length > 0 && (
          <div style={{ fontSize: 11, color: 'var(--ink-400)', marginTop: 3 }}>
            {Object.keys(s.env).join(', ')}
          </div>
        )}
        {s.headers && Object.keys(s.headers).length > 0 && (
          <div style={{ fontSize: 11, color: 'var(--ink-400)', marginTop: 3 }}>
            {Object.keys(s.headers).join(', ')}
          </div>
        )}
        {s.sync_status && (
          <div style={{ fontSize: 11, color: 'var(--ink-400)', marginTop: 3 }}>{s.sync_status}</div>
        )}

        {/* 工具列表面板 */}
        <div style={{ marginTop: 8 }}>
          <button
            onClick={toggleTools}
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: 5,
              border: '1px solid var(--line-2)',
              borderRadius: 8,
              padding: '4px 10px',
              background: 'transparent',
              cursor: 'pointer',
              fontSize: 12,
              fontWeight: 500,
              color: 'var(--ink-600)',
            }}
          >
            <Icon.Chevron size={13} style={{ transition: 'transform .15s', transform: toolsOpen ? 'rotate(180deg)' : 'none' }} />
            {toolsOpen ? t('mcp.tool.hideTools') : t('mcp.tool.viewTools')}
          </button>

          {toolsOpen && (
            <div style={{ marginTop: 8, border: '1px solid var(--line-2)', borderRadius: 10, overflow: 'hidden' }}>
              {toolsLoading ? (
                <div style={{ padding: '16px 12px', textAlign: 'center', fontSize: 12.5, color: 'var(--ink-400)' }}>{t('mcp.tool.loading')}</div>
              ) : toolsError ? (
                <div style={{ padding: '12px', textAlign: 'center' }}>
                  <div style={{ fontSize: 12.5, color: 'var(--danger)', marginBottom: 8 }}>{toolsError}</div>
                  <button onClick={loadTools} style={{ fontSize: 12, color: 'var(--ink-600)', border: '1px solid var(--line-2)', borderRadius: 6, padding: '3px 10px', background: '#fff', cursor: 'pointer' }}>{t('mcp.tool.retry')}</button>
                </div>
              ) : tools && tools.length === 0 ? (
                <div style={{ padding: '16px 12px', textAlign: 'center', fontSize: 12.5, color: 'var(--ink-400)' }}>{t('mcp.tool.empty')}</div>
              ) : tools && tools.length > 0 ? (
                tools.map((tool, i) => {
                  const paramCount = _countParams(tool.input_schema)
                  return (
                    <div
                      key={tool.name}
                      style={{
                        padding: '9px 12px',
                        borderTop: i > 0 ? '1px solid var(--line-2)' : 'none',
                        display: 'flex',
                        alignItems: 'flex-start',
                        gap: 10,
                      }}
                    >
                      <div style={{ flex: 1, minWidth: 0 }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                          <span style={{ fontSize: 13, fontWeight: 600, color: 'var(--ink-900)' }} className="mono">{tool.name}</span>
                          {paramCount > 0 && (
                            <span style={{ fontSize: 10.5, color: 'var(--ink-400)', background: 'var(--hover)', borderRadius: 5, padding: '1px 6px' }}>
                              {t('mcp.tool.paramCount', { count: paramCount })}
                            </span>
                          )}
                        </div>
                        {tool.description && (
                          <div style={{ fontSize: 11.5, color: 'var(--ink-500)', marginTop: 2, lineHeight: 1.45 }}>{tool.description}</div>
                        )}
                      </div>
                      <button
                        onClick={() => setTestTool(tool)}
                        title={t('mcp.tool.test')}
                        style={{
                          flex: 'none',
                          border: '1px solid var(--line-2)',
                          borderRadius: 7,
                          padding: '3px 10px',
                          background: '#fff',
                          cursor: 'pointer',
                          fontSize: 11.5,
                          fontWeight: 500,
                          color: 'var(--ink-600)',
                        }}
                      >
                        {t('mcp.tool.test')}
                      </button>
                    </div>
                  )
                })
              ) : null}
            </div>
          )}
        </div>
      </div>

      <div style={{ display: 'flex', alignItems: 'center', gap: 6, flex: 'none' }}>
        {/* 快速启用/停用 toggle */}
        {!readOnly && (
          <button
            onClick={handleToggle}
            disabled={toggling}
            title={s.is_active ? t('mcp.tab.active') : t('mcp.tab.inactive')}
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: 6,
              border: 'none',
              background: 'transparent',
              cursor: toggling ? 'wait' : 'pointer',
              padding: '4px 8px',
              borderRadius: 8,
              fontSize: 11.5,
              fontWeight: 500,
              color: s.is_active ? 'var(--ok)' : 'var(--ink-400)',
              opacity: toggling ? 0.5 : 1,
            }}
          >
            <span style={{
              width: 14,
              height: 14,
              borderRadius: 4,
              border: '2px solid',
              borderColor: s.is_active ? 'var(--ok)' : 'var(--line-2)',
              background: s.is_active ? 'var(--ok)' : 'transparent',
              display: 'inline-flex',
              alignItems: 'center',
              justifyContent: 'center',
              flex: 'none',
              transition: 'all .15s',
            }}>
              {s.is_active && <Icon.Check size={9} style={{ color: '#fff' }} />}
            </span>
            {s.is_active ? t('mcp.tab.active') : t('mcp.tab.inactive')}
          </button>
        )}
        {/* readOnly 模式下仍显示状态（无交互） */}
        {readOnly && (
          <Badge tone={s.is_active ? 'ok' : 'default'}>{s.is_active ? t('mcp.tab.active') : t('mcp.tab.inactive')}</Badge>
        )}
        {!readOnly && (
          <>
            <button
              onClick={onEdit}
              title={t('mcp.action.edit')}
              style={ICON_BTN}
              onMouseEnter={(e) => { e.currentTarget.style.color = 'var(--ink-900)'; e.currentTarget.style.background = 'var(--hover)' }}
              onMouseLeave={(e) => { e.currentTarget.style.color = 'var(--ink-400)'; e.currentTarget.style.background = 'transparent' }}
            >
              <Icon.Edit size={15} />
            </button>
            <button
              onClick={onDelete}
              title={t('mcp.action.delete')}
              style={ICON_BTN}
              onMouseEnter={(e) => { e.currentTarget.style.color = 'var(--danger)'; e.currentTarget.style.background = 'rgba(220,80,80,.1)' }}
              onMouseLeave={(e) => { e.currentTarget.style.color = 'var(--ink-400)'; e.currentTarget.style.background = 'transparent' }}
            >
              <Icon.Trash size={15} />
            </button>
          </>
        )}
      </div>

      {/* 工具测试弹窗 */}
      {testTool && (
        <McpToolTestModal
          agentId={agentId}
          mcpId={s.id}
          tool={testTool}
          onClose={() => setTestTool(null)}
        />
      )}
    </div>
  )
}

/** 统计 inputSchema 中的参数数量 */
function _countParams(inputSchema: Record<string, unknown> | null): number {
  if (!inputSchema) return 0
  const props = inputSchema.properties
  if (props && typeof props === 'object' && !Array.isArray(props)) {
    return Object.keys(props).length
  }
  return 0
}

/** 工具测试弹窗 — 根据 inputSchema 动态生成参数表单，调用工具并展示结果 */
function McpToolTestModal({
  agentId,
  mcpId,
  tool,
  onClose,
}: {
  agentId: string
  mcpId: string
  tool: McpToolInfo
  onClose: () => void
}) {
  const { t } = useTranslation()
  const schema = tool.input_schema || {}
  const properties = (schema.properties || {}) as Record<string, { type?: string; description?: string; default?: unknown }>
  const requiredList: string[] = Array.isArray(schema.required) ? schema.required : []
  const paramNames = Object.keys(properties)

  const [args, setArgs] = useState<Record<string, unknown>>(() => {
    const init: Record<string, unknown> = {}
    for (const [key, prop] of Object.entries(properties)) {
      if (prop.default !== undefined) init[key] = prop.default
      else if (prop.type === 'boolean') init[key] = false
      else init[key] = ''
    }
    return init
  })
  const [calling, setCalling] = useState(false)
  const [result, setResult] = useState<McpToolTestResult | null>(null)
  const [elapsed, setElapsed] = useState(0)

  const handleCall = async () => {
    // 校验必填参数
    for (const req of requiredList) {
      const val = args[req]
      if (val === '' || val === undefined || val === null) return
    }

    setCalling(true)
    setResult(null)
    setElapsed(0)
    const startTime = Date.now()
    const timer = setInterval(() => setElapsed(Math.floor((Date.now() - startTime) / 1000)), 1)
    try {
      const { data } = await api.post(`/instances/${agentId}/mcp-servers/${mcpId}/tools/${tool.name}/test`, {
        arguments: _serializeArgs(args, properties),
      })
      const res = Array.isArray(data) ? data : (data as { data: McpToolTestResult }).data ?? data
      setResult(res as McpToolTestResult)
    } catch (e) {
      setResult({
        success: false,
        result: null,
        error: e instanceof Error ? e.message : t('mcp.tool.callFailed'),
      })
    } finally {
      clearInterval(timer)
      setCalling(false)
    }
  }

  return (
    <Modal open onClose={onClose} width={520}>
      <div style={{ padding: '22px 24px' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 18 }}>
          <div style={{ flex: 1 }}>
            <div style={{ fontSize: 16, fontWeight: 700, color: 'var(--ink-900)' }}>
              {t('mcp.tool.testTitle', { name: tool.name })}
            </div>
            <div style={{ fontSize: 12.5, color: 'var(--ink-400)', marginTop: 2 }}>
              {t('mcp.tool.testSubtitle')}
            </div>
          </div>
          <button onClick={onClose} style={{ border: 'none', background: 'transparent', color: 'var(--ink-400)', cursor: 'pointer', padding: 6, borderRadius: 8, flex: 'none' }}>
            <Icon.Close size={18} />
          </button>
        </div>

        <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          {paramNames.length === 0 ? (
            <div style={{ fontSize: 12.5, color: 'var(--ink-400)', padding: '8px 0' }}>{t('mcp.tool.noParams')}</div>
          ) : (
            paramNames.map((name) => {
              const prop = properties[name]
              const isRequired = requiredList.includes(name)
              const propType = prop?.type || 'string'
              return (
                <div key={name}>
                  <label style={{ display: 'block', fontSize: 12.5, fontWeight: 600, color: 'var(--ink-600)', marginBottom: 4 }}>
                    {name}{isRequired && <span style={{ color: 'var(--danger)', marginLeft: 2 }}>*</span>}
                  </label>
                  {_renderParamInput(name, propType, prop?.description, args, setArgs)}
                </div>
              )
            })
          )}
        </div>

        {/* 结果展示区 */}
        <div style={{ marginTop: 16 }}>
          <div style={{ fontSize: 12.5, fontWeight: 600, color: 'var(--ink-600)', marginBottom: 6 }}>{t('mcp.tool.result')}</div>
          <div style={{
            border: '1px solid var(--line-2)',
            borderRadius: 10,
            background: 'var(--rail)',
            padding: 12,
            minHeight: 48,
            maxHeight: 240,
            overflow: 'auto',
          }}>
            {calling ? (
              <div style={{ fontSize: 12.5, color: 'var(--ink-400)' }}>
                {t('mcp.tool.testing')}
                {elapsed >= 10 && <span style={{ marginLeft: 8, color: 'var(--warn)' }}>{t('mcp.tool.timeoutHint')}</span>}
              </div>
            ) : result ? (
              <div>
                <div style={{ fontSize: 12, fontWeight: 600, color: result.success ? 'var(--ok)' : 'var(--danger)', marginBottom: 6 }}>
                  {result.success ? t('mcp.tool.callSuccess') : t('mcp.tool.callFailed')}
                </div>
                {result.error && (
                  <pre style={{ fontSize: 12, color: 'var(--danger)', whiteSpace: 'pre-wrap', wordBreak: 'break-all', margin: 0 }}>{result.error}</pre>
                )}
                {result.result != null && (
                  <pre style={{ fontSize: 12, color: 'var(--ink-700)', whiteSpace: 'pre-wrap', wordBreak: 'break-all', margin: 0 }} className="mono">
                    {typeof result.result === 'string' ? result.result : JSON.stringify(result.result, null, 2)}
                  </pre>
                )}
              </div>
            ) : (
              <div style={{ fontSize: 12.5, color: 'var(--ink-400)' }}>{t('mcp.tool.resultEmpty')}</div>
            )}
          </div>
        </div>

        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10, marginTop: 18 }}>
          <Btn variant="quiet" onClick={onClose}>{t('mcp.action.cancel')}</Btn>
          <Btn variant="primary" onClick={handleCall} style={{ opacity: calling ? 0.6 : 1 }}>
            {calling ? t('mcp.tool.testing') : t('mcp.action.call')}
          </Btn>
        </div>
      </div>
    </Modal>
  )
}

/** 根据参数类型渲染输入控件 */
function _renderParamInput(
  name: string,
  type: string,
  description: string | undefined,
  args: Record<string, unknown>,
  setArgs: (fn: (prev: Record<string, unknown>) => Record<string, unknown>) => void,
) {
  const value = args[name]
  const onChange = (val: unknown) => setArgs((prev) => ({ ...prev, [name]: val }))

  if (type === 'boolean') {
    return (
      <>
        <button
          onClick={() => onChange(!value)}
          style={{
            display: 'inline-flex',
            alignItems: 'center',
            gap: 8,
            border: '1px solid var(--line-2)',
            borderRadius: 8,
            padding: '6px 12px',
            background: '#fff',
            cursor: 'pointer',
            fontSize: 13,
            color: 'var(--ink-700)',
          }}
        >
          <span style={{
            width: 16, height: 16, borderRadius: 4, border: '2px solid',
            borderColor: value ? 'var(--ok)' : 'var(--line-2)',
            background: value ? 'var(--ok)' : 'transparent',
            display: 'inline-flex', alignItems: 'center', justifyContent: 'center', flex: 'none',
          }}>
            {!!value && <Icon.Check size={11} style={{ color: '#fff' }} />}
          </span>
          {value ? 'true' : 'false'}
        </button>
        {description && <div style={{ fontSize: 11.5, color: 'var(--ink-400)', marginTop: 4 }}>{description}</div>}
      </>
    )
  }

  if (type === 'number' || type === 'integer') {
    return (
      <>
        <input
          type="number"
          value={value as string | number}
          onChange={(e) => onChange(e.target.value === '' ? '' : Number(e.target.value))}
          style={INPUT}
        />
        {description && <div style={{ fontSize: 11.5, color: 'var(--ink-400)', marginTop: 4 }}>{description}</div>}
      </>
    )
  }

  // string 或其他类型
  return (
    <>
      <input
        value={String(value ?? '')}
        onChange={(e) => onChange(e.target.value)}
        style={INPUT}
      />
      {description && <div style={{ fontSize: 11.5, color: 'var(--ink-400)', marginTop: 4 }}>{description}</div>}
    </>
  )
}

/** 将表单参数序列化为 API 请求格式 */
function _serializeArgs(args: Record<string, unknown>, properties: Record<string, { type?: string }>): Record<string, unknown> {
  const out: Record<string, unknown> = {}
  for (const [key, val] of Object.entries(args)) {
    if (val === '' || val === undefined) continue
    const propType = properties[key]?.type
    if (propType === 'number' || propType === 'integer') {
      const num = Number(val)
      if (!isNaN(num)) out[key] = num
    } else if (propType === 'boolean') {
      out[key] = Boolean(val)
    } else {
      out[key] = val
    }
  }
  return out
}

function McpServerForm({
  agentId,
  editing,
  existingNames,
  onSaved,
  onRefresh,
  onCancel,
}: {
  agentId: string
  editing: McpServerInfo | null
  existingNames: string[]
  onSaved: () => void
  onRefresh: () => void
  onCancel: () => void
}) {
  const isEdit = !!editing
  const [mode, setMode] = useState<FormMode>(
    isEdit ? ((editing!.transport as Transport) in TRANSPORT_LABELS ? (editing!.transport as Transport) : 'stdio') : 'json',
  )
  const [jsonText, setJsonText] = useState('')
  const [name, setName] = useState(editing?.name ?? '')
  const [command, setCommand] = useState(editing?.command ?? '')
  const [url, setUrl] = useState(editing?.url ?? '')
  const [argsText, setArgsText] = useState(argsToText(editing?.args ?? null))
  const [envText, setEnvText] = useState(kvToText(editing?.env ?? null))
  const [headersText, setHeadersText] = useState(kvToText(editing?.headers ?? null))
  const [isActive, setIsActive] = useState(editing?.is_active ?? true)
  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState('')

  const transport: Transport = mode === 'json' ? 'stdio' : mode
  const parsed = useMemo(() => (mode === 'json' ? parseMcpJson(jsonText) : null), [mode, jsonText])
  const duplicated = parsed
    ? parsed.servers.filter((s) => existingNames.includes(s.name)).map((s) => s.name)
    : []

  const saveJson = async () => {
    if (!parsed || parsed.servers.length === 0) {
      setErr(parsed?.errors[0] || '请粘贴 MCP 配置')
      return
    }
    if (parsed.errors.length > 0) {
      setErr('请先修正配置中的问题')
      return
    }
    if (duplicated.length > 0) {
      setErr(`名称已存在：${duplicated.join('、')}`)
      return
    }

    const failed: string[] = []
    let created = 0
    for (const s of parsed.servers) {
      try {
        await api.post(`/instances/${agentId}/mcp-servers`, {
          name: s.name,
          transport: s.transport,
          command: s.command,
          url: s.url,
          args: s.args.length > 0 ? { argv: s.args } : {},
          env: s.env,
          headers: s.headers,
        })
        created += 1
      } catch (e) {
        failed.push(`${s.name}（${e instanceof Error ? e.message : '失败'}）`)
      }
    }
    if (failed.length > 0) {
      if (created > 0) onRefresh()
      setErr(`已添加 ${created} 个，失败 ${failed.length} 个：${failed.join('；')}`)
      return
    }
    onSaved()
  }

  const saveForm = async () => {
    if (!name.trim()) {
      setErr('请输入名称')
      return
    }
    if (!isEdit && existingNames.includes(name.trim())) {
      setErr('该名称已存在')
      return
    }
    if (transport === 'stdio' && !command.trim()) {
      setErr('stdio 传输方式需要填写命令')
      return
    }
    if (transport !== 'stdio' && !url.trim()) {
      setErr(`${transport === 'sse' ? 'SSE' : 'HTTP'} 传输方式需要填写 URL`)
      return
    }

    const body = {
      name: name.trim(),
      transport,
      command: transport === 'stdio' ? command.trim() : null,
      url: transport === 'stdio' ? null : url.trim(),
      args: transport === 'stdio' ? textToArgs(argsText) : {},
      env: transport === 'stdio' ? textToKv(envText) : {},
      headers: transport === 'stdio' ? {} : textToKv(headersText),
      ...(isEdit ? { is_active: isActive } : {}),
    }
    if (isEdit) {
      await api.put(`/instances/${agentId}/mcp-servers/${editing!.id}`, body)
    } else {
      await api.post(`/instances/${agentId}/mcp-servers`, body)
    }
    onSaved()
  }

  const save = async () => {
    if (saving) return
    setSaving(true)
    setErr('')
    try {
      if (mode === 'json') await saveJson()
      else await saveForm()
    } catch (e) {
      setErr(e instanceof Error ? e.message : '保存失败')
    } finally {
      setSaving(false)
    }
  }

  const tabs = isEdit ? MODE_TABS.filter((t) => t.key !== 'json') : MODE_TABS

  return (
    <Modal open onClose={onCancel} width={560}>
      <div style={{ padding: '22px 24px' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 18 }}>
          <div style={{ flex: 1 }}>
            <div style={{ fontSize: 16, fontWeight: 700, color: 'var(--ink-900)' }}>
              {isEdit ? '编辑 MCP 服务' : '添加 MCP 服务'}
            </div>
            <div style={{ fontSize: 12.5, color: 'var(--ink-400)', marginTop: 2 }}>
              {isEdit
                ? '修改 MCP Server 配置，保存后自动同步到实例。'
                : '粘贴现成的 JSON 配置，或按传输方式逐项填写，保存后自动同步到实例。'}
            </div>
          </div>
          <button onClick={onCancel} style={{ border: 'none', background: 'transparent', color: 'var(--ink-400)', cursor: 'pointer', padding: 6, borderRadius: 8, flex: 'none' }}>
            <Icon.Close size={18} />
          </button>
        </div>

        <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
          <Field label="配置方式">
            <div style={{ display: 'inline-flex', gap: 3, padding: 3, borderRadius: 10, background: 'var(--rail)', border: '1px solid var(--line-2)' }}>
              {tabs.map((t) => (
                <button
                  key={t.key}
                  onClick={() => { setMode(t.key); setErr('') }}
                  style={{
                    padding: '6px 14px',
                    borderRadius: 8,
                    border: 'none',
                    cursor: 'pointer',
                    fontSize: 12.5,
                    fontWeight: mode === t.key ? 600 : 500,
                    color: mode === t.key ? 'var(--ink-900)' : 'var(--ink-500)',
                    background: mode === t.key ? '#fff' : 'transparent',
                    boxShadow: mode === t.key ? 'var(--shadow-sm)' : 'none',
                  }}
                >
                  {t.label}
                </button>
              ))}
            </div>
          </Field>

          {mode === 'json' ? (
            <>
              <Field label="JSON 配置" required>
                <textarea
                  value={jsonText}
                  onChange={(e) => { setJsonText(e.target.value); setErr('') }}
                  placeholder={JSON_PLACEHOLDER}
                  rows={11}
                  autoFocus
                  spellCheck={false}
                  style={{ ...INPUT, height: 'auto', padding: 12, lineHeight: 1.55, resize: 'vertical', fontFamily: 'var(--font-mono, monospace)', fontSize: 12.5 }}
                />
              </Field>
              <JsonPreview parsed={parsed!} duplicated={duplicated} />
            </>
          ) : (
            <>
              <Field label="名称" required>
                <input
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="例如 tavily"
                  autoFocus
                  style={INPUT}
                />
              </Field>

              {transport === 'stdio' ? (
                <>
                  <Field label="命令" required>
                    <input
                      value={command}
                      onChange={(e) => setCommand(e.target.value)}
                      placeholder="例如 npx"
                      style={INPUT}
                    />
                  </Field>
                  <Field label="参数">
                    <input
                      value={argsText}
                      onChange={(e) => setArgsText(e.target.value)}
                      placeholder="空格分隔，例如 -y tavily-mcp"
                      style={INPUT}
                    />
                  </Field>
                  <Field label="环境变量">
                    <textarea
                      value={envText}
                      onChange={(e) => setEnvText(e.target.value)}
                      placeholder={'每行一个 KEY=VALUE\nTAVILY_API_KEY=tvly-xxx'}
                      rows={3}
                      style={KV_TEXTAREA}
                    />
                  </Field>
                </>
              ) : (
                <>
                  <Field label="URL" required>
                    <input
                      value={url}
                      onChange={(e) => setUrl(e.target.value)}
                      placeholder={transport === 'sse' ? '例如 https://example.com/sse' : '例如 https://example.com/mcp'}
                      style={INPUT}
                    />
                  </Field>
                  <Field label="请求头">
                    <textarea
                      value={headersText}
                      onChange={(e) => setHeadersText(e.target.value)}
                      placeholder={'Authorization=Bearer sk-xxx\nX-Custom-Header=value'}
                      rows={3}
                      style={KV_TEXTAREA}
                    />
                    <div style={{ fontSize: 11.5, color: 'var(--ink-400)', marginTop: 5 }}>
                      每行一个 Key=Value，鉴权 token 通常放在 Authorization。
                    </div>
                  </Field>
                </>
              )}
            </>
          )}

          {isEdit && (
            <Field label="状态">
              <button
                onClick={() => setIsActive((v) => !v)}
                style={{
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: 8,
                  border: '1px solid var(--line-2)',
                  borderRadius: 8,
                  padding: '6px 12px',
                  background: '#fff',
                  cursor: 'pointer',
                  fontSize: 13,
                  color: 'var(--ink-700)',
                }}
              >
                <span style={{ width: 16, height: 16, borderRadius: 4, border: '2px solid', borderColor: isActive ? 'var(--ok)' : 'var(--line-2)', background: isActive ? 'var(--ok)' : 'transparent', display: 'inline-flex', alignItems: 'center', justifyContent: 'center', flex: 'none' }}>
                  {isActive && <Icon.Check size={11} style={{ color: '#fff' }} />}
                </span>
                {isActive ? '已启用' : '已停用'}
              </button>
            </Field>
          )}
        </div>

        {err && <div style={{ fontSize: 12.5, color: 'var(--danger)', marginTop: 10 }}>{err}</div>}

        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10, marginTop: 18 }}>
          <Btn variant="quiet" onClick={onCancel}>取消</Btn>
          <Btn variant="primary" onClick={save} style={{ opacity: saving ? 0.6 : 1 }}>
            {saving
              ? '保存中…'
              : mode === 'json' && parsed && parsed.servers.length > 1
                ? `添加 ${parsed.servers.length} 个服务`
                : '保存'}
          </Btn>
        </div>
      </div>
    </Modal>
  )
}

/** JSON 模式的解析结果预览：解析出的服务、错误与忽略项。 */
function JsonPreview({ parsed, duplicated }: { parsed: ParseResult; duplicated: string[] }) {
  const { servers, errors, warnings } = parsed
  if (servers.length === 0 && errors.length === 0 && warnings.length === 0) return null

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      {servers.length > 0 && (
        <div style={{ border: '1px solid var(--line-2)', borderRadius: 11, overflow: 'hidden' }}>
          <div style={{ padding: '7px 12px', background: 'var(--rail)', fontSize: 11.5, fontWeight: 600, color: 'var(--ink-600)', borderBottom: '1px solid var(--line-2)' }}>
            解析到 {servers.length} 个服务
          </div>
          {servers.map((s) => {
            const isDup = duplicated.includes(s.name)
            return (
              <div key={s.name} style={{ padding: '8px 12px', borderTop: '1px solid var(--line-2)', display: 'flex', alignItems: 'center', gap: 8 }}>
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 7 }}>
                    <span style={{ fontSize: 13, fontWeight: 600, color: 'var(--ink-900)' }}>{s.name}</span>
                    <span style={{ fontSize: 11, color: 'var(--ink-400)', background: 'var(--hover)', border: '1px solid var(--line-2)', borderRadius: 6, padding: '1px 6px' }}>
                      {s.transport}
                    </span>
                    {isDup && <span style={{ fontSize: 11, color: 'var(--danger)' }}>名称已存在</span>}
                  </div>
                  <div style={{ fontSize: 11.5, color: 'var(--ink-500)', marginTop: 2, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} className="mono">
                    {s.transport === 'stdio' ? [s.command, ...s.args].join(' ') : s.url}
                  </div>
                  {Object.keys(s.headers).length > 0 && (
                    <div style={{ fontSize: 11, color: 'var(--ink-400)', marginTop: 2 }}>
                      请求头: {Object.keys(s.headers).join(', ')}
                    </div>
                  )}
                </div>
              </div>
            )
          })}
        </div>
      )}
      {errors.map((e) => (
        <div key={e} style={{ fontSize: 12, color: 'var(--danger)' }}>{e}</div>
      ))}
      {warnings.map((w) => (
        <div key={w} style={{ fontSize: 12, color: 'var(--ink-400)' }}>{w}</div>
      ))}
    </div>
  )
}

function Field({ label, required, children }: { label: string; required?: boolean; children: React.ReactNode }) {
  return (
    <div>
      <label style={{ display: 'block', fontSize: 12.5, fontWeight: 600, color: 'var(--ink-600)', marginBottom: 5 }}>
        {label}{required && <span style={{ color: 'var(--danger)', marginLeft: 2 }}>*</span>}
      </label>
      {children}
    </div>
  )
}

const CARD: CSSProperties = {
  display: 'flex',
  alignItems: 'flex-start',
  gap: 13,
  padding: 15,
  border: '1px solid var(--line-2)',
  borderRadius: 13,
  background: '#fff',
}

const INPUT: CSSProperties = {
  width: '100%',
  height: 36,
  padding: '0 12px',
  borderRadius: 10,
  border: '1px solid var(--line-2)',
  background: 'var(--rail)',
  fontSize: 13,
  color: 'var(--ink-900)',
  outline: 'none',
  fontFamily: 'var(--font-sans)',
}

const KV_TEXTAREA: CSSProperties = {
  ...INPUT,
  height: 'auto',
  padding: '9px 12px',
  lineHeight: 1.55,
  resize: 'vertical',
  fontFamily: 'var(--font-mono, monospace)',
  fontSize: 12.5,
}

const ICON_BTN: CSSProperties = {
  flex: 'none',
  border: 'none',
  background: 'transparent',
  padding: 5,
  borderRadius: 8,
  cursor: 'pointer',
  color: 'var(--ink-400)',
  display: 'inline-flex',
  transition: 'color .15s, background .15s',
}
