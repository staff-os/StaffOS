// KnowledgeDetail.tsx — 知识库详情外壳：顶部信息栏 + 左侧竖向导航 + 右侧内容，
// 结构与 agentEdit/AgentEditPanel 对齐。本地库的文档 tab 可增删改，外部库（Dify 等）
// 只读展示上游文档列表。
import { useCallback, useEffect, useState } from 'react'
import { Icon } from '../icons'
import type { IconName } from '../icons'
import { Badge, Btn } from '../primitives'
import * as kbApi from './api'
import { DocumentsTab } from './DocumentsTab'
import { RetrievalTab } from './RetrievalTab'
import { SettingsTab } from './SettingsTab'
import { EmptyState, ErrorBar, Hint, errMsg } from './controls'
import type { DifyDocumentInfo, KnowledgeBaseInfo } from './types'

type Tab = 'documents' | 'retrieval' | 'settings'

const NAV: { id: Tab; label: string; icon: IconName }[] = [
  { id: 'documents', label: '文档', icon: 'Doc' },
  { id: 'retrieval', label: '检索测试', icon: 'Search' },
  { id: 'settings', label: '设置', icon: 'Sliders' },
]

const VISIBILITY_LABEL: Record<string, string> = {
  private: '仅自己',
  workspaces: '指定办公室',
  global: '组织内公开',
}

export function KnowledgeDetail({ kbId, onBack }: { kbId: string; onBack: () => void }) {
  const [kb, setKb] = useState<KnowledgeBaseInfo | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [tab, setTab] = useState<Tab>('documents')

  useEffect(() => {
    setLoading(true)
    setError('')
    kbApi
      .getKb(kbId)
      .then((info) => { setKb(info); setLoading(false) })
      .catch((e) => { setError(errMsg(e, '加载知识库失败')); setLoading(false) })
  }, [kbId])

  if (loading) return <Shell onBack={onBack}><Hint text="加载中…" /></Shell>
  if (error || !kb) {
    return (
      <Shell onBack={onBack}>
        <ErrorBar text={error || '知识库不存在或无权访问'} />
      </Shell>
    )
  }

  const isExternal = kb.provider === 'external'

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
        <span
          style={{
            width: 40,
            height: 40,
            borderRadius: 12,
            flex: 'none',
            display: 'inline-flex',
            alignItems: 'center',
            justifyContent: 'center',
            background: 'var(--hover)',
            color: 'var(--ink-600)',
          }}
        >
          <Icon.Book size={20} />
        </span>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <span
              style={{ fontSize: 16, fontWeight: 700, color: 'var(--ink-900)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}
            >
              {kb.name}
            </span>
            {isExternal && <Badge tone="info">外部 · {kb.external_api_name || 'Dify'}</Badge>}
            {!kb.can_write && <Badge>只读</Badge>}
            <Badge>{VISIBILITY_LABEL[kb.visibility] ?? kb.visibility}</Badge>
          </div>
          <div
            style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 2, lineHeight: 1.5, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}
          >
            {kb.description || '暂无描述'}
          </div>
        </div>
      </div>

      {/* body: nav + content */}
      <div style={{ flex: 1, minHeight: 0, display: 'flex' }}>
        <nav
          style={{
            flex: 'none',
            width: 184,
            borderRight: '1px solid var(--line)',
            padding: '16px 14px',
            display: 'flex',
            flexDirection: 'column',
            gap: 3,
          }}
        >
          {NAV.map((n) => {
            const G = Icon[n.icon]
            const on = tab === n.id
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
              </button>
            )
          })}
        </nav>

        {/* 检索测试自带左右两栏与各自滚动，铺满内容区；其余 tab 走统一的滚动容器 */}
        <div style={{ flex: 1, minWidth: 0, minHeight: 0, display: 'flex', flexDirection: 'column' }}>
          {tab === 'retrieval' ? (
            <RetrievalTab kb={kb} />
          ) : (
            <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', padding: '22px 26px 32px' }}>
              <div style={{ maxWidth: 940 }}>
                {tab === 'documents' && (
                  isExternal ? <ExternalDocuments kb={kb} /> : <DocumentsTab kb={kb} />
                )}
                {tab === 'settings' && (
                  <SettingsTab kb={kb} onUpdated={setKb} onDeleted={onBack} />
                )}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}

function Shell({ children, onBack }: { children: React.ReactNode; onBack: () => void }) {
  return (
    <div style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column', background: '#fff' }}>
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
      </div>
      <div style={{ padding: '22px 26px' }}>{children}</div>
    </div>
  )
}

/** 外部知识库的文档由上游系统维护，这里只做只读展示。 */
function ExternalDocuments({ kb }: { kb: KnowledgeBaseInfo }) {
  const [docs, setDocs] = useState<DifyDocumentInfo[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const load = useCallback(() => {
    setError('')
    kbApi
      .listExternalDocuments(kb.id, 1, 100)
      .then(({ items, total: n }) => { setDocs(items); setTotal(n); setLoading(false) })
      .catch((e) => { setError(errMsg(e, '加载外部文档失败')); setLoading(false) })
  }, [kb.id])

  useEffect(() => { setLoading(true); load() }, [load])

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-900)' }}>
            文档 · {total || docs.length}
          </div>
          <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 3, lineHeight: 1.6 }}>
            本库的文档由 {kb.external_api_name || '外部系统'} 维护，请在上游平台增删，这里只读展示。
          </div>
        </div>
        <Btn variant="ghost" onClick={load} title="刷新">
          <Icon.Refresh size={15} />
          刷新
        </Btn>
      </div>

      {error && <ErrorBar text={error} />}

      {loading ? (
        <Hint text="加载中…" />
      ) : docs.length === 0 ? (
        <EmptyState title="上游暂无文档" desc="在外部平台上传文档后，刷新即可看到。" />
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          {docs.map((d) => (
            <div key={d.id} style={{ border: '1px solid var(--line-2)', borderRadius: 11, padding: '11px 13px', display: 'flex', alignItems: 'center', gap: 10 }}>
              <Icon.Doc size={16} style={{ color: 'var(--ink-400)', flex: 'none' }} />
              <div style={{ flex: 1, minWidth: 0 }}>
                <div
                  style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-900)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}
                >
                  {d.name}
                </div>
                <div className="mono" style={{ fontSize: 11, color: 'var(--ink-400)', marginTop: 3 }}>
                  {d.extension || d.mime_type} · {d.word_count} 字
                </div>
              </div>
              <Badge tone={d.indexing_status === 'completed' ? 'ok' : 'run'}>
                {d.display_status || d.indexing_status}
              </Badge>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
