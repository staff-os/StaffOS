// ApiAccessTab.tsx — API Key 管理：接 GET/POST/DELETE /instances/{id}/api-keys
// 展示已有 Key 列表（名称、前缀、最后使用、状态），创建新 Key（弹窗，仅一次展示完整 Key + curl 示例），吊销 Key（二次确认）。
import { useCallback, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Icon } from '../icons'
import { Btn, Modal, Badge } from '../primitives'
import { api } from '@/lib/api'

interface ApiKeyInfo {
  id: string
  name: string
  key_prefix: string
  is_active: boolean
  last_used_at: string | null
  expires_at: string | null
  created_at: string
}

interface CreateApiKeyResponse {
  id: string
  name: string
  key: string
  key_prefix: string
  created_at: string
}

function formatDate(iso: string | null): string {
  if (!iso) return '-'
  try {
    const d = new Date(iso)
    return d.toLocaleString('zh-CN', { hour12: false })
  } catch {
    return iso
  }
}

export function ApiAccessTab({ agentId, readOnly }: { agentId: string; readOnly: boolean }) {
  const { t } = useTranslation()
  const [keys, setKeys] = useState<ApiKeyInfo[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [createOpen, setCreateOpen] = useState(false)
  const [creating, setCreating] = useState(false)
  const [newKeyName, setNewKeyName] = useState('')
  const [createdKey, setCreatedKey] = useState<CreateApiKeyResponse | null>(null)
  const [copied, setCopied] = useState(false)
  const [revokeTarget, setRevokeTarget] = useState<ApiKeyInfo | null>(null)
  const [revoking, setRevoking] = useState(false)

  const fetchKeys = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const { data } = await api.get<ApiKeyInfo[]>(`/instances/${agentId}/api-keys`)
      setKeys(data ?? [])
    } catch (e) {
      setError(e instanceof Error ? e.message : t('apiAccess.loadFailed'))
    } finally {
      setLoading(false)
    }
  }, [agentId, t])

  useEffect(() => {
    fetchKeys()
  }, [fetchKeys])

  const handleCreate = async () => {
    if (creating || !newKeyName.trim()) return
    setCreating(true)
    setError('')
    try {
      const { data } = await api.post<CreateApiKeyResponse>(
        `/instances/${agentId}/api-keys`,
        { name: newKeyName.trim() },
      )
      setCreatedKey(data)
      setNewKeyName('')
      await fetchKeys()
    } catch (e) {
      setError(e instanceof Error ? e.message : t('apiAccess.createFailed'))
    } finally {
      setCreating(false)
    }
  }

  const handleRevoke = async () => {
    if (!revokeTarget || revoking) return
    setRevoking(true)
    try {
      await api.delete(`/instances/${agentId}/api-keys/${revokeTarget.id}`)
      setRevokeTarget(null)
      await fetchKeys()
    } catch (e) {
      setError(e instanceof Error ? e.message : t('apiAccess.revokeFailed'))
    } finally {
      setRevoking(false)
    }
  }

  const handleCopy = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text)
      setCopied(true)
      setTimeout(() => setCopied(false), 2000)
    } catch {
      // fallback for non-secure contexts
      const ta = document.createElement('textarea')
      ta.value = text
      document.body.appendChild(ta)
      ta.select()
      document.execCommand('copy')
      document.body.removeChild(ta)
      setCopied(true)
      setTimeout(() => setCopied(false), 2000)
    }
  }

  const curlExample = createdKey
    ? `curl -X POST ${window.location.origin}/api/v1/external/chat-messages \\
  -H "Authorization: Bearer ${createdKey.key}" \\
  -H "Content-Type: application/json" \\
  -d '{
    "query": "你好",
    "user": "test-user",
    "response_mode": "streaming"
  }'`
    : ''

  return (
    <div>
      {/* header */}
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 16 }}>
        <div>
          <div style={{ fontSize: 16, fontWeight: 700, color: 'var(--ink-900)' }}>
            {t('apiAccess.title')}
          </div>
          <div style={{ fontSize: 12.5, color: 'var(--ink-400)', marginTop: 4, maxWidth: 600, lineHeight: 1.6 }}>
            {t('apiAccess.subtitle')}
          </div>
        </div>
        {!readOnly && (
          <Btn variant="primary" onClick={() => { setCreateOpen(true); setCreatedKey(null); setError('') }}>
            <Icon.Plus size={15} />
            {t('apiAccess.createKey')}
          </Btn>
        )}
      </div>

      {error && (
        <div style={{ fontSize: 12.5, color: 'var(--danger)', marginBottom: 12, padding: '8px 12px', background: 'rgba(220,53,69,.06)', borderRadius: 8 }}>
          {error}
        </div>
      )}

      {/* key list */}
      {loading ? (
        <div style={{ padding: '40px 0', textAlign: 'center', color: 'var(--ink-400)', fontSize: 13 }}>
          {t('apiAccess.loading')}
        </div>
      ) : keys.length === 0 ? (
        <div style={{
          padding: '48px 0',
          textAlign: 'center',
          border: '1px dashed var(--line-2)',
          borderRadius: 12,
          color: 'var(--ink-400)',
        }}>
          <Icon.Code size={32} style={{ color: 'var(--ink-300)', marginBottom: 12 }} />
          <div style={{ fontSize: 14, color: 'var(--ink-500)' }}>{t('apiAccess.empty')}</div>
          <div style={{ fontSize: 12.5, color: 'var(--ink-400)', marginTop: 6 }}>
            {t('apiAccess.emptyHint')}
          </div>
        </div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          {keys.map((k) => (
            <div
              key={k.id}
              style={{
                display: 'flex',
                alignItems: 'center',
                gap: 14,
                padding: '14px 16px',
                border: '1px solid var(--line)',
                borderRadius: 12,
                background: 'var(--bg)',
              }}
            >
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 4 }}>
                  <span style={{ fontSize: 14, fontWeight: 600, color: 'var(--ink-900)' }}>{k.name}</span>
                  {k.is_active ? (
                    <Badge tone="ok">{t('apiAccess.active')}</Badge>
                  ) : (
                    <Badge tone="default">{t('apiAccess.inactive')}</Badge>
                  )}
                </div>
                <div className="mono" style={{ fontSize: 11.5, color: 'var(--ink-400)', display: 'flex', gap: 16, flexWrap: 'wrap' }}>
                  <span>{k.key_prefix}...</span>
                  <span>{t('apiAccess.lastUsed')}: {formatDate(k.last_used_at)}</span>
                  <span>{t('apiAccess.createdAt')}: {formatDate(k.created_at)}</span>
                  {k.expires_at && (
                    <span style={{ color: new Date(k.expires_at) <= new Date() ? 'var(--danger)' : 'var(--ink-400)' }}>
                      {t('apiAccess.expiresAt')}: {formatDate(k.expires_at)}
                    </span>
                  )}
                </div>
              </div>
              {!readOnly && (
                <Btn
                  variant="quiet"
                  onClick={() => setRevokeTarget(k)}
                  style={{ color: 'var(--danger)', flexShrink: 0 }}
                >
                  <Icon.Trash size={14} />
                  {t('apiAccess.revoke')}
                </Btn>
              )}
            </div>
          ))}
        </div>
      )}

      {/* create modal */}
      <Modal
        open={createOpen}
        onClose={() => { if (!creating) { setCreateOpen(false); setCreatedKey(null); setNewKeyName(''); setError('') } }}
        width={520}
      >
        <div style={{ padding: '22px 24px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 18 }}>
            <span style={{
              width: 38, height: 38, borderRadius: 11,
              background: 'rgba(67,97,238,.1)', color: 'var(--primary, #4361ee)',
              display: 'inline-flex', alignItems: 'center', justifyContent: 'center', flex: 'none',
            }}>
              <Icon.Code size={19} />
            </span>
            <div>
              <div style={{ fontSize: 16, fontWeight: 700, color: 'var(--ink-900)' }}>
                {createdKey ? t('apiAccess.keyCreated') : t('apiAccess.createKey')}
              </div>
              <div style={{ fontSize: 12.5, color: 'var(--ink-400)', marginTop: 1 }}>
                {createdKey ? t('apiAccess.keyCreatedHint') : t('apiAccess.createKeyHint')}
              </div>
            </div>
          </div>

          {createdKey ? (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
              {/* full key display */}
              <div>
                <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--ink-600)', marginBottom: 6, display: 'block' }}>
                  {t('apiAccess.apiKey')}
                </label>
                <div style={{
                  display: 'flex', alignItems: 'center', gap: 8,
                  padding: '10px 12px',
                  background: 'var(--hover)', border: '1px solid var(--line-2)',
                  borderRadius: 10,
                }}>
                  <code className="mono" style={{ flex: 1, fontSize: 12.5, wordBreak: 'break-all', color: 'var(--ink-800)' }}>
                    {createdKey.key}
                  </code>
                  <Btn variant="ghost" onClick={() => handleCopy(createdKey.key)} style={{ flexShrink: 0 }}>
                    <Icon.Copy size={14} />
                    {copied ? t('apiAccess.copied') : t('apiAccess.copy')}
                  </Btn>
                </div>
              </div>

              {/* curl example */}
              <div>
                <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--ink-600)', marginBottom: 6, display: 'block' }}>
                  {t('apiAccess.curlExample')}
                </label>
                <pre style={{
                  margin: 0, padding: '12px 14px',
                  background: '#1a1a2e', borderRadius: 10,
                  fontSize: 11.5, lineHeight: 1.6, color: '#e0e0e0',
                  overflowX: 'auto', fontFamily: 'monospace',
                }}>
                  {curlExample}
                </pre>
              </div>

              <div style={{
                padding: '10px 12px',
                background: 'rgba(220,150,40,.08)',
                border: '1px solid rgba(220,150,40,.2)',
                borderRadius: 10,
                fontSize: 12.5, color: 'var(--warn, #d8861f)', lineHeight: 1.6,
              }}>
                {t('apiAccess.keyWarning')}
              </div>

              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10 }}>
                <Btn variant="primary" onClick={() => { setCreateOpen(false); setCreatedKey(null); setNewKeyName('') }}>
                  {t('apiAccess.done')}
                </Btn>
              </div>
            </div>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
              <div>
                <label style={{ fontSize: 12, fontWeight: 600, color: 'var(--ink-600)', marginBottom: 6, display: 'block' }}>
                  {t('apiAccess.keyName')}
                </label>
                <input
                  type="text"
                  value={newKeyName}
                  onChange={(e) => setNewKeyName(e.target.value)}
                  placeholder={t('apiAccess.keyNamePlaceholder')}
                  maxLength={64}
                  autoFocus
                  onKeyDown={(e) => { if (e.key === 'Enter') handleCreate() }}
                  style={{
                    width: '100%', padding: '10px 12px',
                    border: '1px solid var(--line-2)', borderRadius: 10,
                    fontSize: 13.5, color: 'var(--ink-900)',
                    background: '#fff', outline: 'none',
                  }}
                />
              </div>

              {error && (
                <div style={{ fontSize: 12.5, color: 'var(--danger)' }}>{error}</div>
              )}

              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10 }}>
                <Btn variant="quiet" onClick={() => { setCreateOpen(false); setNewKeyName(''); setError('') }}>
                  {t('apiAccess.cancel')}
                </Btn>
                <Btn variant="primary" onClick={handleCreate} disabled={!newKeyName.trim() || creating}>
                  {creating ? t('apiAccess.creating') : t('apiAccess.create')}
                </Btn>
              </div>
            </div>
          )}
        </div>
      </Modal>

      {/* revoke confirmation */}
      <Modal
        open={!!revokeTarget}
        onClose={() => { if (!revoking) setRevokeTarget(null) }}
        width={440}
      >
        <div style={{ padding: '22px 24px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 14 }}>
            <span style={{
              width: 38, height: 38, borderRadius: 11,
              background: 'rgba(220,53,69,.1)', color: 'var(--danger)',
              display: 'inline-flex', alignItems: 'center', justifyContent: 'center', flex: 'none',
            }}>
              <Icon.Trash size={19} />
            </span>
            <div>
              <div style={{ fontSize: 16, fontWeight: 700, color: 'var(--ink-900)' }}>
                {t('apiAccess.revokeKey')}
              </div>
              <div style={{ fontSize: 12.5, color: 'var(--ink-400)', marginTop: 1 }}>
                {t('apiAccess.revokeHint')}
              </div>
            </div>
          </div>

          <div style={{
            padding: '10px 12px', border: '1px solid var(--line-2)', borderRadius: 10,
            display: 'flex', alignItems: 'center', gap: 10, marginBottom: 14,
          }}>
            <div style={{ minWidth: 0 }}>
              <div style={{ fontSize: 14, fontWeight: 600, color: 'var(--ink-900)' }}>
                {revokeTarget?.name}
              </div>
              <div className="mono" style={{ fontSize: 11.5, color: 'var(--ink-400)' }}>
                {revokeTarget?.key_prefix}...
              </div>
            </div>
          </div>

          <div style={{ fontSize: 13, lineHeight: 1.65, color: 'var(--ink-600)', marginBottom: 16 }}>
            {t('apiAccess.revokeConfirm')}
          </div>

          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10 }}>
            <Btn variant="quiet" onClick={() => { if (!revoking) setRevokeTarget(null) }}>
              {t('apiAccess.cancel')}
            </Btn>
            <Btn variant="primary" onClick={handleRevoke} disabled={revoking}>
              <Icon.Trash size={15} />
              {revoking ? t('apiAccess.revoking') : t('apiAccess.revoke')}
            </Btn>
          </div>
        </div>
      </Modal>
    </div>
  )
}
