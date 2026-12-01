// WebhooksTab.tsx — 出站事件推送订阅：接 /instances/{id}/webhooks 的 CRUD + test。
//
// 这条通道的三条约束要在界面上讲清楚，否则用户会按「完整事件流」去用它：
// 只推 type + id（拿 id 回查）、不保证顺序（收到通知再查当前状态）、不是持久日志
// （失败重试几次就丢）。实现见 app/services/webhook_delivery.py。
import { useCallback, useEffect, useState } from 'react'
import { Icon } from '../icons'
import { Badge, Btn, Modal } from '../primitives'
import { api } from '@/lib/api'

interface WebhookInfo {
  id: string
  name: string
  url: string
  event_types: string[]
  is_active: boolean
  consecutive_failures: number
  last_delivery_at: string | null
  last_error: string | null
  created_at: string
}

interface CreatedWebhook extends WebhookInfo {
  secret: string
}

const EVENT_LABEL: Record<string, string> = {
  'schedule.failed': '定时任务失败',
  'schedule.paused': '定时任务被自动暂停',
  'run.requires_action': '会话停下来等人',
  'run.budget_reached': '撞了 token 预算',
}

function formatDate(iso: string | null): string {
  if (!iso) return '-'
  try {
    return new Date(iso).toLocaleString('zh-CN', { hour12: false })
  } catch {
    return iso
  }
}

export function WebhooksTab({ agentId, readOnly }: { agentId: string; readOnly: boolean }) {
  const [hooks, setHooks] = useState<WebhookInfo[]>([])
  const [eventTypes, setEventTypes] = useState<string[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [createOpen, setCreateOpen] = useState(false)
  const [creating, setCreating] = useState(false)
  const [name, setName] = useState('')
  const [url, setUrl] = useState('')
  const [selected, setSelected] = useState<string[]>([])
  const [created, setCreated] = useState<CreatedWebhook | null>(null)
  const [deleteTarget, setDeleteTarget] = useState<WebhookInfo | null>(null)
  const [testing, setTesting] = useState<string | null>(null)
  const [testResult, setTestResult] = useState<Record<string, string>>({})

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const [listRes, typesRes] = await Promise.all([
        api.get<WebhookInfo[]>(`/instances/${agentId}/webhooks`),
        api.get<string[]>(`/instances/${agentId}/webhook-events`),
      ])
      setHooks(listRes.data ?? [])
      setEventTypes(typesRes.data ?? [])
    } catch (e) {
      setError(e instanceof Error ? e.message : '加载失败')
    } finally {
      setLoading(false)
    }
  }, [agentId])

  useEffect(() => {
    void load()
  }, [load])

  const handleCreate = async () => {
    if (creating || !name.trim() || !url.trim()) return
    setCreating(true)
    setError('')
    try {
      const { data } = await api.post<CreatedWebhook>(`/instances/${agentId}/webhooks`, {
        name: name.trim(),
        url: url.trim(),
        event_types: selected,
      })
      setCreated(data ?? null)
      setName('')
      setUrl('')
      setSelected([])
      await load()
    } catch (e) {
      setError(e instanceof Error ? e.message : '创建失败')
    } finally {
      setCreating(false)
    }
  }

  const handleDelete = async () => {
    if (!deleteTarget) return
    try {
      await api.delete(`/instances/${agentId}/webhooks/${deleteTarget.id}`)
      setDeleteTarget(null)
      await load()
    } catch (e) {
      setError(e instanceof Error ? e.message : '删除失败')
    }
  }

  const handleToggle = async (h: WebhookInfo) => {
    try {
      await api.put(`/instances/${agentId}/webhooks/${h.id}`, { is_active: !h.is_active })
      await load()
    } catch (e) {
      setError(e instanceof Error ? e.message : '切换失败')
    }
  }

  const handleTest = async (h: WebhookInfo) => {
    setTesting(h.id)
    try {
      const { data } = await api.post<{ ok: boolean; detail: string }>(
        `/instances/${agentId}/webhooks/${h.id}/test`,
      )
      setTestResult((p) => ({
        ...p,
        [h.id]: data?.ok ? `成功 ${data.detail}` : `失败：${data?.detail ?? '未知'}`,
      }))
    } catch (e) {
      setTestResult((p) => ({
        ...p,
        [h.id]: e instanceof Error ? e.message : '测试失败',
      }))
    } finally {
      setTesting(null)
      await load()
    }
  }

  return (
    <div>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 16 }}>
        <div>
          <div style={{ fontSize: 16, fontWeight: 700, color: 'var(--ink-900)' }}>事件推送</div>
          <div style={{ fontSize: 12.5, color: 'var(--ink-400)', marginTop: 4, maxWidth: 620, lineHeight: 1.6 }}>
            把「定时任务失败」「会话停下来等人」这类事件推给外部系统。
          </div>
        </div>
        {!readOnly && (
          <Btn variant="primary" onClick={() => { setCreateOpen(true); setCreated(null); setError('') }}>
            <Icon.Plus size={15} />
            添加地址
          </Btn>
        )}
      </div>

      {/* 三条约束。不讲清楚的话用户会按「完整事件流」去用它。 */}
      <div style={{
        marginBottom: 16, padding: '12px 14px', borderRadius: 10,
        background: 'var(--hover)', fontSize: 12.5, lineHeight: 1.7,
        color: 'var(--ink-500)',
      }}>
        <div style={{ fontWeight: 600, color: 'var(--ink-700)', marginBottom: 4 }}>
          这条通道能做什么、不能做什么
        </div>
        <div>· 推送里<strong>只有事件类型和对象 id</strong>，没有业务内容——拿 id 回查 API</div>
        <div>· <strong>不保证顺序</strong>：正确用法是「收到通知 → 查当前状态」，不是按顺序重放</div>
        <div>· <strong>不是持久日志</strong>：失败重试三次就丢弃。需要完整观测请用 API 对账</div>
        <div>· 请求带 <code>X-StaffOS-Signature</code>（HMAC-SHA256），用创建时给的 secret 校验</div>
      </div>

      {error && (
        <div style={{ fontSize: 12.5, color: 'var(--danger)', marginBottom: 12, padding: '8px 12px', background: 'rgba(220,53,69,.06)', borderRadius: 8 }}>
          {error}
        </div>
      )}

      {loading ? (
        <div style={{ padding: '40px 0', textAlign: 'center', color: 'var(--ink-400)', fontSize: 13 }}>加载中…</div>
      ) : hooks.length === 0 ? (
        <div style={{
          padding: '48px 0', textAlign: 'center',
          border: '1px dashed var(--line-2)', borderRadius: 12, color: 'var(--ink-400)',
        }}>
          <Icon.Globe size={32} style={{ color: 'var(--ink-300)', marginBottom: 12 }} />
          <div style={{ fontSize: 14, color: 'var(--ink-500)' }}>还没有推送地址</div>
          <div style={{ fontSize: 12.5, marginTop: 6 }}>添加后，订阅的事件会以 POST 推到这个地址</div>
        </div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          {hooks.map((h) => (
            <div key={h.id} style={{
              padding: '12px 14px', border: '1px solid var(--line)',
              borderRadius: 10, background: 'var(--paper)',
            }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <span style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-800)' }}>{h.name}</span>
                {h.is_active
                  ? <Badge tone="ok">启用</Badge>
                  : <Badge tone={h.consecutive_failures >= 10 ? 'danger' : 'default'}>
                      {h.consecutive_failures >= 10 ? '连续失败已停用' : '已停用'}
                    </Badge>}
                <span style={{ flex: 1 }} />
                {!readOnly && (
                  <>
                    <Btn onClick={() => handleTest(h)} disabled={testing === h.id}>
                      {testing === h.id ? '测试中…' : '测试'}
                    </Btn>
                    <Btn onClick={() => handleToggle(h)}>{h.is_active ? '停用' : '启用'}</Btn>
                    <Btn onClick={() => setDeleteTarget(h)}>
                      <Icon.Trash size={14} />
                    </Btn>
                  </>
                )}
              </div>
              <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 6, wordBreak: 'break-all' }}>
                {h.url}
              </div>
              <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 4 }}>
                订阅：{h.event_types.length === 0
                  ? '全部事件'
                  : h.event_types.map((t) => EVENT_LABEL[t] ?? t).join('、')}
              </div>
              <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 4 }}>
                最后投递：{formatDate(h.last_delivery_at)}
                {h.consecutive_failures > 0 && (
                  <span style={{ color: 'var(--danger)', marginLeft: 8 }}>
                    连续失败 {h.consecutive_failures} 次
                    {h.last_error ? `（${h.last_error}）` : ''}
                  </span>
                )}
              </div>
              {testResult[h.id] && (
                <div style={{ fontSize: 12, marginTop: 6, color: 'var(--ink-600)' }}>
                  测试结果：{testResult[h.id]}
                </div>
              )}
            </div>
          ))}
        </div>
      )}

      <Modal
        open={createOpen}
        onClose={() => { if (!creating) { setCreateOpen(false); setCreated(null) } }}
        width={520}
      >
        <div style={{ padding: '22px 24px' }}>
        <div style={{ fontSize: 15, fontWeight: 700, color: 'var(--ink-900)', marginBottom: 16 }}>
          {created ? '地址已创建' : '添加推送地址'}
        </div>
        {created ? (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            <div style={{ fontSize: 13, color: 'var(--ink-600)', lineHeight: 1.7 }}>
              下面这个 secret <strong>只显示这一次</strong>。订阅方用它校验
              <code> X-StaffOS-Signature</code>：对请求体做 HMAC-SHA256，与
              <code> sha256=</code> 后面的值比对。
            </div>
            <code style={{
              display: 'block', padding: '10px 12px', borderRadius: 8,
              background: 'var(--hover)', fontSize: 12.5, wordBreak: 'break-all',
            }}>
              {created.secret}
            </code>
            <Btn variant="primary" onClick={() => { setCreateOpen(false); setCreated(null) }}>
              我已保存
            </Btn>
          </div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            <label style={{ fontSize: 13, color: 'var(--ink-600)' }}>
              名称
              <input
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="例如：ERP 集成"
                style={{
                  width: '100%', marginTop: 6, padding: '8px 10px',
                  border: '1px solid var(--line)', borderRadius: 8, fontSize: 13,
                }}
              />
            </label>
            <label style={{ fontSize: 13, color: 'var(--ink-600)' }}>
              推送地址
              <input
                value={url}
                onChange={(e) => setUrl(e.target.value)}
                placeholder="https://example.com/hooks/staffos"
                style={{
                  width: '100%', marginTop: 6, padding: '8px 10px',
                  border: '1px solid var(--line)', borderRadius: 8, fontSize: 13,
                }}
              />
            </label>
            <div style={{ fontSize: 13, color: 'var(--ink-600)' }}>
              订阅事件
              <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 2 }}>
                一个都不勾 = 订阅全部
              </div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 6, marginTop: 8 }}>
                {eventTypes.map((t) => (
                  <label key={t} style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12.5 }}>
                    <input
                      type="checkbox"
                      checked={selected.includes(t)}
                      onChange={(e) => setSelected((prev) =>
                        e.target.checked ? [...prev, t] : prev.filter((x) => x !== t),
                      )}
                    />
                    <span>{EVENT_LABEL[t] ?? t}</span>
                    <code style={{ fontSize: 11.5, color: 'var(--ink-400)' }}>{t}</code>
                  </label>
                ))}
              </div>
            </div>
            <Btn variant="primary" onClick={handleCreate} disabled={creating || !name.trim() || !url.trim()}>
              {creating ? '创建中…' : '创建'}
            </Btn>
          </div>
        )}
        </div>
      </Modal>

      <Modal open={!!deleteTarget} onClose={() => setDeleteTarget(null)} width={440}>
        <div style={{ padding: '22px 24px', display: 'flex', flexDirection: 'column', gap: 12 }}>
          <div style={{ fontSize: 15, fontWeight: 700, color: 'var(--ink-900)' }}>删除推送地址</div>
          <div style={{ fontSize: 13, color: 'var(--ink-600)' }}>
            确定删除「{deleteTarget?.name}」？删除后不再向该地址推送任何事件。
          </div>
          <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end' }}>
            <Btn onClick={() => setDeleteTarget(null)}>取消</Btn>
            <Btn variant="primary" onClick={handleDelete}>删除</Btn>
          </div>
        </div>
      </Modal>
    </div>
  )
}
