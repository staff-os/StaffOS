// PermissionsTab.tsx — 只读视图：这个 AI 员工**被允许做什么**。
//
// 与「历史上被授予过什么」（TrustPolicy）的区别是这个页面存在的全部理由：审计问
// 的是前者，而授予记录只答得出后者——一个从没被触发过的高危工具在授予记录里什么
// 都不会留下。数据走 GET /instances/{id}/permissions。
import { useCallback, useEffect, useState } from 'react'
import { Icon } from '../icons'
import { Badge } from '../primitives'
import { api } from '@/lib/api'

interface McpServerPerm {
  name: string
  transport: string
  is_active: boolean
  config: string
}

interface OverridePerm {
  tool_name: string
  config: string
  granted_always: boolean
}

interface PermissionsData {
  instance_id: string
  builtin: { default: string; note: string }
  mcp: { default: string; servers: McpServerPerm[]; note: string }
  overrides: OverridePerm[]
  granted_always: string[]
  enforced: {
    active: boolean
    note: string
    /** 平台侧 approval-channel 有没有加载。 */
    platform_chain?: boolean
    /** 策略有没有下发给引擎自己执行（dataagent）。 */
    engine?: boolean
  }
}

function ConfigBadge({ config }: { config: string }) {
  return config === 'always_allow'
    ? <Badge tone="ok">自动放行</Badge>
    : <Badge tone="info">每次询问</Badge>
}

export function PermissionsTab({ agentId }: { agentId: string }) {
  const [data, setData] = useState<PermissionsData | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const res = await api.get<PermissionsData>(`/instances/${agentId}/permissions`)
      setData(res.data ?? null)
    } catch (e) {
      setError(e instanceof Error ? e.message : '加载失败')
    } finally {
      setLoading(false)
    }
  }, [agentId])

  useEffect(() => { void load() }, [load])

  if (loading) {
    return <div style={{ padding: '40px 0', textAlign: 'center', color: 'var(--ink-400)', fontSize: 13 }}>加载中…</div>
  }
  if (error || !data) {
    return (
      <div style={{ fontSize: 12.5, color: 'var(--danger)', padding: '8px 12px', background: 'rgba(220,53,69,.06)', borderRadius: 8 }}>
        {error || '没有数据'}
      </div>
    )
  }

  const sectionStyle = {
    padding: '14px 16px', border: '1px solid var(--line)',
    borderRadius: 10, background: 'var(--paper)', marginBottom: 12,
  } as const

  return (
    <div>
      <div style={{ marginBottom: 16 }}>
        <div style={{ fontSize: 16, fontWeight: 700, color: 'var(--ink-900)' }}>工具权限</div>
        <div style={{ fontSize: 12.5, color: 'var(--ink-400)', marginTop: 4, maxWidth: 620, lineHeight: 1.6 }}>
          这个 AI 员工调用工具前要不要先问人。策略在模板里声明，这里是只读视图。
        </div>
      </div>

      {/* 有没有人执行、以及是谁在执行。把一份没人执行的策略显示成「已生效」是这个
          页面最容易造成的误解；反过来，执行中也要说清是哪条路 —— 平台链拦不住引擎
          内部发起的调用，引擎那条路才管得住。 */}
      <div style={{
        marginBottom: 16, padding: '12px 14px', borderRadius: 10,
        background: data.enforced.active
          ? 'color-mix(in srgb, var(--ink-400) 8%, transparent)'
          : 'color-mix(in srgb, var(--warning, #b8860b) 10%, transparent)',
        fontSize: 12.5, lineHeight: 1.7, color: 'var(--ink-600)',
        display: 'flex', gap: 10, alignItems: 'flex-start',
      }}>
        <Icon.Shield size={16} style={{ flex: 'none', marginTop: 2 }} />
        <div>
          <div style={{ fontWeight: 600, color: 'var(--ink-800)' }}>
            {data.enforced.active ? '策略正在被执行' : '当前只是声明，不拦截调用'}
          </div>
          <div>{data.enforced.note}</div>
        </div>
      </div>

      <div style={sectionStyle}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          <span style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-800)' }}>内置工具</span>
          <ConfigBadge config={data.builtin.default} />
        </div>
        <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 6, lineHeight: 1.6 }}>
          {data.builtin.note}
        </div>
      </div>

      <div style={sectionStyle}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          <span style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-800)' }}>MCP 工具</span>
          <ConfigBadge config={data.mcp.default} />
        </div>
        <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 6, lineHeight: 1.6 }}>
          MCP server 是外部进程，它单方面多报一个工具就等于自己给自己发了执行权，
          所以这一档默认要问。{data.mcp.note}
        </div>
        {data.mcp.servers.length > 0 && (
          <div style={{ marginTop: 10, display: 'flex', flexDirection: 'column', gap: 6 }}>
            {data.mcp.servers.map((s) => (
              <div key={s.name} style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12.5 }}>
                <span style={{ color: 'var(--ink-700)' }}>{s.name}</span>
                <span style={{ color: 'var(--ink-400)', fontSize: 11.5 }}>{s.transport}</span>
                {!s.is_active && <Badge>已停用</Badge>}
                <span style={{ flex: 1 }} />
                <ConfigBadge config={s.config} />
              </div>
            ))}
          </div>
        )}
      </div>

      {data.overrides.length > 0 && (
        <div style={sectionStyle}>
          <div style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-800)', marginBottom: 8 }}>
            逐条覆盖
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            {data.overrides.map((o) => (
              <div key={o.tool_name} style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12.5 }}>
                <code style={{ color: 'var(--ink-700)' }}>{o.tool_name}</code>
                <span style={{ flex: 1 }} />
                {o.granted_always && <Badge tone="ok">已一直允许</Badge>}
                <ConfigBadge config={o.config} />
              </div>
            ))}
          </div>
        </div>
      )}

      <div style={sectionStyle}>
        <div style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-800)' }}>已授予「一直允许」</div>
        <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 6, lineHeight: 1.6 }}>
          用户在审批弹窗里点过「一直允许」的工具。这是<strong>历史记录</strong>，
          与上面的策略配合：策略说要问，这里记住谁已经答应过。
        </div>
        {data.granted_always.length === 0 ? (
          <div style={{ fontSize: 12.5, color: 'var(--ink-400)', marginTop: 8 }}>还没有</div>
        ) : (
          <div style={{ marginTop: 8, display: 'flex', flexWrap: 'wrap', gap: 6 }}>
            {data.granted_always.map((t) => (
              <code key={t} style={{
                fontSize: 11.5, padding: '2px 8px', borderRadius: 6,
                background: 'var(--hover)', color: 'var(--ink-600)',
              }}>{t}</code>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
