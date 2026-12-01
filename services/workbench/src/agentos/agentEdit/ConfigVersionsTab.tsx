// ConfigVersionsTab.tsx — 智能体的配置版本历史（只读）。
//
// 数据走 GET /instances/{id}/config-versions。这些版本是**归因记录**：会话创建时
// 会把当时的版本号钉在会话上，事后能回答「那次任务跑在什么配置上」。它不影响
// 运行，也不能回滚——配置烘在容器里，不是每轮下发的。
//
// 归档（POST .../archive）只把某条版本从默认列表里隐去，不删除：已经钉住它的
// 会话仍要查得到，否则归因链就断在这里。
import { useCallback, useEffect, useState } from 'react'
import { Icon } from '../icons'
import { Btn } from '../primitives'
import { api } from '@/lib/api'

interface ConfigVersion {
  version: number
  created_at: string
  archived: boolean
  snapshot_hash: string
  snapshot?: Record<string, unknown> | null
}

interface VersionListPayload {
  versions: ConfigVersion[]
  current_version: number | null
  covers: { included: string[]; excluded: string[] }
}

function formatTime(iso: string): string {
  if (!iso) return '-'
  return new Date(iso).toLocaleString('zh-CN', {
    year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit',
  })
}

export function ConfigVersionsTab({
  agentId, readOnly,
}: {
  agentId: string
  readOnly?: boolean
}) {
  const [payload, setPayload] = useState<VersionListPayload | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [includeArchived, setIncludeArchived] = useState(false)
  const [openVersion, setOpenVersion] = useState<number | null>(null)
  const [snapshot, setSnapshot] = useState<ConfigVersion | null>(null)
  const [busy, setBusy] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const { data } = await api.get<VersionListPayload>(
        `/instances/${agentId}/config-versions?include_archived=${includeArchived}`,
      )
      setPayload(data)
    } catch (e) {
      setError(e instanceof Error ? e.message : '加载配置版本失败')
    } finally {
      setLoading(false)
    }
  }, [agentId, includeArchived])

  useEffect(() => { void load() }, [load])

  const openSnapshot = async (version: number) => {
    if (openVersion === version) {
      setOpenVersion(null)
      setSnapshot(null)
      return
    }
    setOpenVersion(version)
    setSnapshot(null)
    try {
      const { data } = await api.get<ConfigVersion>(
        `/instances/${agentId}/config-versions/${version}`,
      )
      setSnapshot(data)
    } catch (e) {
      setError(e instanceof Error ? e.message : '加载快照失败')
    }
  }

  const archive = async (version: number) => {
    if (busy) return
    setBusy(true)
    setError('')
    try {
      await api.post(`/instances/${agentId}/config-versions/${version}/archive`)
      await load()
    } catch (e) {
      setError(e instanceof Error ? e.message : '归档失败')
    } finally {
      setBusy(false)
    }
  }

  if (loading && !payload) {
    return (
      <div style={{ padding: '40px 8px', textAlign: 'center', fontSize: 13, color: 'var(--ink-400)' }}>
        加载中…
      </div>
    )
  }

  const versions = payload?.versions ?? []
  const current = payload?.current_version ?? null

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 7, fontSize: 13, fontWeight: 600, color: 'var(--ink-700)' }}>
          <Icon.Clock size={15} />
          配置版本
        </div>
        <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 4, lineHeight: 1.6 }}>
          配置有实质改动时记一条。会话创建时会钉住当时的版本，用于事后回答「那次任务
          跑在什么配置上」。这是记录，不是开关——不能用它回滚或指定运行版本。
        </div>
      </div>

      {payload?.covers && (
        <div style={{ padding: '10px 14px', border: '1px dashed var(--line-2)', borderRadius: 12, fontSize: 11.5, color: 'var(--ink-400)', lineHeight: 1.7 }}>
          <div>
            <b style={{ color: 'var(--ink-700)' }}>覆盖</b>：{payload.covers.included.join('、')}
          </div>
          <div style={{ marginTop: 2 }}>
            <b style={{ color: 'var(--ink-700)' }}>不覆盖</b>：{payload.covers.excluded.join('、')}
            （密钥类字段刻意排除；人设文件写在容器里，不在数据库）
          </div>
        </div>
      )}

      <label style={{ display: 'flex', alignItems: 'center', gap: 7, fontSize: 12.5, color: 'var(--ink-700)', cursor: 'pointer' }}>
        <input
          type="checkbox"
          checked={includeArchived}
          onChange={(e) => setIncludeArchived(e.target.checked)}
        />
        显示已归档的版本
      </label>

      {error && <div style={{ fontSize: 12.5, color: 'var(--danger)' }}>{error}</div>}

      {versions.length === 0 ? (
        <div style={{ fontSize: 12.5, color: 'var(--ink-400)' }}>
          还没有配置版本。第一次有人和这位智能体开会话时会记下第一条。
        </div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          {versions.map((v) => {
            const isCurrent = v.version === current
            const open = openVersion === v.version
            return (
              <div
                key={v.version}
                style={{
                  border: '1px solid',
                  borderColor: open ? 'var(--accent)' : 'var(--line-2)',
                  borderRadius: 11,
                  background: '#fff',
                  opacity: v.archived ? 0.6 : 1,
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: 12, padding: '10px 12px' }}>
                  <button
                    onClick={() => void openSnapshot(v.version)}
                    style={{ flex: 1, minWidth: 0, textAlign: 'left', background: 'none', border: 'none', cursor: 'pointer', padding: 0 }}
                  >
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                      <span style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-900)' }}>
                        v{v.version}
                      </span>
                      {isCurrent && <Tag text="当前" accent />}
                      {v.archived && <Tag text="已归档" />}
                    </div>
                    <div style={{ fontSize: 11.5, color: 'var(--ink-400)', marginTop: 3 }}>
                      {formatTime(v.created_at)} · {v.snapshot_hash.slice(0, 12)}
                    </div>
                  </button>
                  {!readOnly && !isCurrent && !v.archived && (
                    <Btn variant="quiet" onClick={() => void archive(v.version)} disabled={busy}>
                      归档
                    </Btn>
                  )}
                </div>
                {open && (
                  <pre
                    className="mono"
                    style={{
                      margin: 0,
                      padding: '10px 12px',
                      borderTop: '1px solid var(--line-2)',
                      fontSize: 11.5,
                      lineHeight: 1.6,
                      color: 'var(--ink-700)',
                      whiteSpace: 'pre-wrap',
                      wordBreak: 'break-word',
                      maxHeight: 360,
                      overflow: 'auto',
                    }}
                  >
                    {snapshot?.snapshot
                      ? JSON.stringify(snapshot.snapshot, null, 2)
                      : '加载中…'}
                  </pre>
                )}
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}

function Tag({ text, accent }: { text: string; accent?: boolean }) {
  return (
    <span
      style={{
        fontSize: 10,
        fontWeight: 600,
        padding: '1px 6px',
        borderRadius: 6,
        color: accent ? 'var(--accent)' : 'var(--ink-400)',
        background: accent ? 'var(--ok-bg)' : 'var(--line)',
      }}
    >
      {text}
    </span>
  )
}
