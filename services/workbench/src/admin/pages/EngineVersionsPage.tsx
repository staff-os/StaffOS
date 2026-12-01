// EngineVersionsPage.tsx — 引擎版本管理页面
// 按运行时展示版本列表，支持发布新版本、设为默认、废弃、删除。
import { useState, useEffect } from 'react'
import { GitBranch, Plus, Star, Trash2, Ban, Loader2, X, RefreshCw, ChevronDown } from 'lucide-react'
import { Btn } from '@/agentos/primitives'
import { Modal } from '@/agentos/primitives'
import { Input, Select, Textarea, EmptyState, ConfirmDialog, Badge, toast } from '../ui'
import { PageHeader, PageContainer, LoadingState, DegradedNotice, formatDate } from '../ui/pageUtils'
import { engineVersionApi, type EngineVersion } from '../api'
import { api } from '@/lib/api'

interface RuntimeOption {
  runtime_id: string
  display_name: string
}

export function EngineVersionsPage() {
  const [loading, setLoading] = useState(false)
  const [versions, setVersions] = useState<EngineVersion[]>([])
  const [selectedRuntime, setSelectedRuntime] = useState('qwenpaw')
  const [runtimeOptions, setRuntimeOptions] = useState<RuntimeOption[]>([])

  const [showPublish, setShowPublish] = useState(false)
  const [pubVersion, setPubVersion] = useState('')
  const [pubImageTag, setPubImageTag] = useState('')
  const [pubReleaseNotes, setPubReleaseNotes] = useState('')
  const [publishing, setPublishing] = useState(false)
  const [registryTags, setRegistryTags] = useState<string[]>([])
  const [loadingTags, setLoadingTags] = useState(false)
  const [tagDropdownOpen, setTagDropdownOpen] = useState(false)

  const [confirmDelete, setConfirmDelete] = useState<EngineVersion | null>(null)

  useEffect(() => {
    ;(async () => {
      try {
        const res = await api.get<RuntimeOption[]>('/engines')
        const opts = res.data ?? []
        setRuntimeOptions(opts)
        if (opts.length > 0 && !opts.some(r => r.runtime_id === selectedRuntime)) {
          setSelectedRuntime(opts[0].runtime_id)
        }
      } catch { /* ignore */ }
    })()
  }, [])

  useEffect(() => {
    fetchVersions()
  }, [selectedRuntime])

  async function fetchVersions() {
    setLoading(true)
    try {
      const res = await engineVersionApi.list(selectedRuntime)
      setVersions(res.data ?? [])
    } catch { setVersions([]) }
    finally { setLoading(false) }
  }

  async function fetchRegistryTags() {
    setLoadingTags(true)
    const runtime = selectedRuntime
    try {
      const res = await api.get<{ tag: string; digest: string | null }[]>(`/registry/tags?runtime=${encodeURIComponent(runtime)}`)
      const tags = res.data ?? []
      if (runtime === selectedRuntime) {
        setRegistryTags(tags.map(t => t.tag))
      }
    } catch {
      if (runtime === selectedRuntime) {
        setRegistryTags([])
      }
    } finally {
      if (runtime === selectedRuntime) {
        setLoadingTags(false)
      }
    }
  }

  function openPublishDialog() {
    setPubVersion('')
    setPubImageTag('')
    setPubReleaseNotes('')
    setRegistryTags([])
    setTagDropdownOpen(false)
    setShowPublish(true)
    fetchRegistryTags()
  }

  function selectTag(tag: string) {
    setPubImageTag(tag)
    setPubVersion(tag.replace(/^v/, ''))
    setTagDropdownOpen(false)
  }

  async function handlePublish() {
    if (!pubVersion.trim() || !pubImageTag.trim()) return
    setPublishing(true)
    try {
      const res = await engineVersionApi.create({
        runtime: selectedRuntime,
        version: pubVersion.trim(),
        image_tag: pubImageTag.trim(),
        release_notes: pubReleaseNotes.trim() || null,
      })
      setVersions(prev => [res.data!, ...prev])
      toast.success('版本发布成功')
      setShowPublish(false)
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '发布失败')
    } finally { setPublishing(false) }
  }

  async function handleSetDefault(v: EngineVersion) {
    try {
      await engineVersionApi.setDefault(v.id)
      setVersions(prev => prev.map(x => ({ ...x, is_default: x.id === v.id })))
      toast.success(`已将 ${v.version} 设为默认版本`)
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '设置失败')
    }
  }

  async function handleDeprecate(v: EngineVersion) {
    try {
      await engineVersionApi.deprecate(v.id)
      setVersions(prev => prev.map(x => x.id === v.id ? { ...x, status: 'deprecated' } : x))
      toast.success(`已废弃 ${v.version}`)
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '操作失败')
    }
  }

  async function handleDelete() {
    if (!confirmDelete) return
    try {
      await engineVersionApi.delete(confirmDelete.id)
      setVersions(prev => prev.filter(x => x.id !== confirmDelete.id))
      toast.success('版本已删除')
      setConfirmDelete(null)
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '删除失败')
    }
  }

  return (
    <PageContainer>
      <PageHeader
        icon={<GitBranch size={20} style={{ color: 'var(--ink-600)' }} />}
        title="引擎版本"
        description="宿主容器的引擎版本；智能体不再各自选版本"
        actions={
          <Btn variant="primary" size="md" onClick={openPublishDialog}>
            <Plus size={16} /> 发布版本
          </Btn>
        }
      />

      <DegradedNotice>
        <b>版本已经收到宿主级。</b>智能体客居在共享宿主里，跑的是宿主容器那一个引擎，
        建智能体时不再逐个选版本 —— 这里的「默认版本」如今是给宿主和「独占容器」这条
        例外通道用的。
        <div style={{ marginTop: 6 }}>
          Docker 形态下宿主由 <code>docker-compose.yml</code> 托管，实际用哪个镜像由 compose 的
          <code> SHARED_HOST_IMAGE</code> 决定，<b>在这里设默认不会让宿主换版本</b>；
          升级方式是改那个变量后执行 <code>docker compose up -d shared-host</code>。
        </div>
      </DegradedNotice>

      {/* 运行时选择 */}
      {runtimeOptions.length > 0 && (
        <div style={{ marginBottom: 16, width: 240 }}>
          <Select
            value={selectedRuntime}
            onChange={setSelectedRuntime}
            options={runtimeOptions.map(r => ({ value: r.runtime_id, label: r.display_name }))}
          />
        </div>
      )}

      {loading ? (
        <LoadingState />
      ) : versions.length === 0 ? (
        <EmptyState icon={GitBranch} title="暂无版本" description="点击「发布版本」添加引擎版本" />
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          {versions.map((v) => (
            <div key={v.id} style={{
              display: 'flex', alignItems: 'center', justifyContent: 'space-between',
              padding: '12px 16px', borderRadius: 10, border: '1px solid var(--line-2)', background: '#fff',
            }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 10, minWidth: 0 }}>
                <span style={{ fontSize: 13, fontFamily: 'var(--font-mono)', fontWeight: 500 }}>{v.image_tag}</span>
                {v.is_default && <Badge tone="ok">默认</Badge>}
                {v.status === 'deprecated' && <Badge tone="danger">已废弃</Badge>}
                {v.release_notes && (
                  <span style={{ fontSize: 12, color: 'var(--ink-400)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', maxWidth: 200 }}>
                    {v.release_notes}
                  </span>
                )}
              </div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
                <span style={{ fontSize: 12, color: 'var(--ink-400)' }}>{formatDate(v.created_at)}</span>
                <div style={{ display: 'flex', gap: 4 }}>
                  {!v.is_default && v.status !== 'deprecated' && (
                    <button onClick={() => handleSetDefault(v)} style={actionBtnStyle} title="设为默认">
                      <Star size={15} />
                    </button>
                  )}
                  {v.status !== 'deprecated' && (
                    <button onClick={() => handleDeprecate(v)} style={actionBtnStyle} title="废弃">
                      <Ban size={15} />
                    </button>
                  )}
                  <button onClick={() => setConfirmDelete(v)} style={{ ...actionBtnStyle, color: 'var(--danger)' }} title="删除">
                    <Trash2 size={15} />
                  </button>
                </div>
              </div>
            </div>
          ))}
        </div>
      )}

      {/* 发布弹窗 */}
      <Modal open={showPublish} onClose={() => setShowPublish(false)} width={460}>
        <div style={{ padding: 24 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 20 }}>
            <span style={{ fontSize: 16, fontWeight: 600 }}>发布版本</span>
            <button onClick={() => setShowPublish(false)} style={{ border: 'none', background: 'transparent', cursor: 'pointer', color: 'var(--ink-400)' }}><X size={18} /></button>
          </div>

          {/* 镜像标签选择 */}
          <div style={{ marginBottom: 16 }}>
            <label style={{ fontSize: 13, fontWeight: 500, color: 'var(--ink-700)', marginBottom: 6, display: 'block' }}>镜像标签</label>
            <div style={{ position: 'relative' }}>
              <button
                onClick={() => setTagDropdownOpen(!tagDropdownOpen)}
                style={{
                  width: '100%', display: 'flex', alignItems: 'center', justifyContent: 'space-between',
                  padding: '8px 12px', borderRadius: 9, border: '1px solid var(--line-2)',
                  background: '#fff', cursor: 'pointer', fontSize: 12, fontFamily: 'var(--font-mono)',
                  color: pubImageTag ? 'var(--ink-900)' : 'var(--ink-400)',
                }}
              >
                <span>{pubImageTag || '选择镜像标签...'}</span>
                {loadingTags
                  ? <RefreshCw size={14} style={{ animation: 'ncb-spin .9s linear infinite', color: 'var(--ink-400)' }} />
                  : <ChevronDown size={14} style={{ color: 'var(--ink-400)' }} />}
              </button>
              {tagDropdownOpen && registryTags.length > 0 && (
                <div style={{
                  position: 'absolute', zIndex: 10, marginTop: 4, width: '100%',
                  maxHeight: 192, overflowY: 'auto',
                  borderRadius: 9, border: '1px solid var(--line-2)', background: '#fff',
                  boxShadow: '0 4px 12px rgba(0,0,0,.08)',
                }}>
                  {registryTags.map(tag => (
                    <button
                      key={tag}
                      onClick={() => selectTag(tag)}
                      style={{
                        width: '100%', padding: '6px 12px', textAlign: 'left',
                        border: 'none', background: 'transparent', cursor: 'pointer',
                        fontSize: 12, fontFamily: 'var(--font-mono)', color: 'var(--ink-700)',
                      }}
                      onMouseEnter={(e) => { e.currentTarget.style.background = 'var(--hover)' }}
                      onMouseLeave={(e) => { e.currentTarget.style.background = 'transparent' }}
                    >
                      {tag}
                    </button>
                  ))}
                </div>
              )}
            </div>
          </div>

          <div style={{ marginBottom: 16 }}>
            <label style={{ fontSize: 13, fontWeight: 500, color: 'var(--ink-700)', marginBottom: 6, display: 'block' }}>版本号</label>
            <Input value={pubVersion} onChange={setPubVersion} placeholder="如 1.2.0" />
          </div>
          <div style={{ marginBottom: 16 }}>
            <label style={{ fontSize: 13, fontWeight: 500, color: 'var(--ink-700)', marginBottom: 6, display: 'block' }}>发布说明</label>
            <Textarea value={pubReleaseNotes} onChange={setPubReleaseNotes} rows={3} placeholder="可选，描述本次版本的变更内容" />
          </div>
          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
            <Btn variant="ghost" size="md" onClick={() => setShowPublish(false)}>取消</Btn>
            <Btn variant="primary" size="md" onClick={handlePublish} disabled={!pubVersion.trim() || !pubImageTag.trim() || publishing}>
              {publishing ? <Loader2 size={16} style={{ animation: 'ncb-spin .9s linear infinite' }} /> : null}
              发布
            </Btn>
          </div>
        </div>
      </Modal>

      <ConfirmDialog
        open={!!confirmDelete}
        title="删除版本"
        danger
        message={<>确定要删除版本 <strong>{confirmDelete?.version}</strong> 吗？</>}
        confirmLabel="删除"
        onConfirm={handleDelete}
        onCancel={() => setConfirmDelete(null)}
      />
    </PageContainer>
  )
}

const actionBtnStyle: React.CSSProperties = {
  width: 30, height: 30, borderRadius: 7,
  border: '1px solid var(--line-2)', background: 'transparent',
  cursor: 'pointer', display: 'flex', alignItems: 'center', justifyContent: 'center',
  color: 'var(--ink-500)',
}
