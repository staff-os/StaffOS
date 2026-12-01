// McpPane.tsx — 市场页的「MCP 连接」栏。
//
// 这一栏列的是平台上在用的 MCP，不是一份可安装的目录：MCP 只以「某个智能体的一条
// 配置」存在，外部技能源那套协议也只认技能。所以后端把各智能体已配置的 MCP 聚合起来
// （同名同传输同目标算一条），这里照实呈现「有哪些连接、谁在用」。
// 新增 MCP 仍然在「智能体管理 → 编辑 → MCP」里做，那才有归属。
import { useEffect, useState } from 'react'
import { Badge } from '../primitives'
import { Icon } from '../icons'
import { listMcpCatalog, type McpCatalogItem } from './api'
import { ErrorBar, PaneHeader, SearchBox, StateBlock } from './controls'

export function McpPane() {
  const [items, setItems] = useState<McpCatalogItem[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [search, setSearch] = useState('')

  useEffect(() => {
    listMcpCatalog()
      .then((list) => { setItems(list); setLoading(false) })
      .catch((e) => { setError(e instanceof Error ? e.message : '加载 MCP 连接失败'); setLoading(false) })
  }, [])

  const kw = search.trim().toLowerCase()
  const shown = kw
    ? items.filter((m) => m.name.toLowerCase().includes(kw) || m.target.toLowerCase().includes(kw))
    : items

  return (
    <div style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column' }}>
      <PaneHeader
        title="MCP 连接"
        desc="平台上在用的 MCP 服务，按名称与目标归并。新增连接在「智能体管理 → 编辑 → MCP」里做。"
        right={<SearchBox value={search} onChange={setSearch} placeholder="搜索名称或地址" />}
      />

      <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', padding: '16px 22px 24px' }}>
        {error && <ErrorBar text={error} />}
        {loading && <StateBlock text="正在加载 MCP 连接…" />}
        {!loading && shown.length === 0 && (
          <StateBlock
            text={
              kw
                ? '没有匹配的 MCP 连接。'
                : '还没有任何智能体配置 MCP。到「智能体管理 → 编辑 → MCP」里给某位员工接一个外部服务。'
            }
          />
        )}

        {shown.length > 0 && (
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(340px, 1fr))', gap: 12 }}>
            {shown.map((m) => (
              <div
                key={`${m.name}|${m.transport}|${m.target}`}
                style={{
                  padding: 15,
                  border: '1px solid var(--line-2)',
                  borderRadius: 13,
                  background: '#fff',
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                  <span
                    style={{
                      width: 34,
                      height: 34,
                      borderRadius: 10,
                      background: 'var(--hover)',
                      color: 'var(--ink-700)',
                      display: 'inline-flex',
                      alignItems: 'center',
                      justifyContent: 'center',
                      flex: 'none',
                    }}
                  >
                    <Icon.Plugin size={18} />
                  </span>
                  <span style={{ flex: 1, minWidth: 0 }}>
                    <span
                      style={{
                        display: 'block',
                        fontSize: 14,
                        fontWeight: 600,
                        color: 'var(--ink-900)',
                        overflow: 'hidden',
                        textOverflow: 'ellipsis',
                        whiteSpace: 'nowrap',
                      }}
                    >
                      {m.name}
                    </span>
                    <span className="mono" style={{ display: 'block', fontSize: 11, color: 'var(--ink-400)', marginTop: 2 }}>
                      {m.transport}
                    </span>
                  </span>
                  <Badge tone={m.active_count > 0 ? 'ok' : 'default'}>
                    {m.active_count > 0 ? '启用中' : '已停用'}
                  </Badge>
                </div>

                {m.target && (
                  <div
                    className="mono"
                    style={{
                      marginTop: 11,
                      padding: '7px 9px',
                      borderRadius: 8,
                      background: 'var(--rail)',
                      fontSize: 11,
                      color: 'var(--ink-600)',
                      overflow: 'hidden',
                      textOverflow: 'ellipsis',
                      whiteSpace: 'nowrap',
                    }}
                    title={m.target}
                  >
                    {m.target}
                  </div>
                )}

                <div style={{ marginTop: 11, fontSize: 11.5, color: 'var(--ink-500)', lineHeight: 1.7 }}>
                  <span style={{ color: 'var(--ink-400)' }}>使用者　</span>
                  {m.instances.map((i) => i.name).join('、')}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
