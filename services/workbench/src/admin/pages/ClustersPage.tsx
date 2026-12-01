// ClustersPage.tsx — 集群管理页面
// 展示集群列表，支持添加（KubeConfig）、测试连接、重命名、删除。
import { useState, useEffect } from 'react'
import { Server, Container, Plus, Plug, Pencil, Trash2, X, Loader2 } from 'lucide-react'
import { Btn } from '@/agentos/primitives'
import { Modal } from '@/agentos/primitives'
import { Input, Textarea, EmptyState, ConfirmDialog, toast } from '../ui'
import { PageHeader, PageContainer, LoadingState, DegradedNotice } from '../ui/pageUtils'
import { clusterApi, type ClusterInfo } from '../api'

export function ClustersPage() {
  const [loading, setLoading] = useState(true)
  const [clusters, setClusters] = useState<ClusterInfo[]>([])
  const [testingId, setTestingId] = useState<string | null>(null)

  const [showAdd, setShowAdd] = useState(false)
  const [addName, setAddName] = useState('')
  const [addKubeconfig, setAddKubeconfig] = useState('')
  const [addComputeProvider, setAddComputeProvider] = useState<'k8s' | 'docker'>('k8s')
  const [adding, setAdding] = useState(false)

  const [showRename, setShowRename] = useState(false)
  const [renameId, setRenameId] = useState('')
  const [renameName, setRenameName] = useState('')
  const [renaming, setRenaming] = useState(false)

  const [confirmDelete, setConfirmDelete] = useState<ClusterInfo | null>(null)

  useEffect(() => {
    fetchClusters()
  }, [])

  async function fetchClusters() {
    setLoading(true)
    try {
      const res = await clusterApi.list()
      setClusters(res.data ?? [])
    } catch (e) {
      console.error('Failed to fetch clusters', e)
    } finally {
      setLoading(false)
    }
  }

  function selectType(type: 'k8s' | 'docker') {
    setAddComputeProvider(type)
    if (type === 'docker' && !addName) {
      setAddName('local-docker')
    }
    if (type === 'k8s' && addName === 'local-docker') {
      setAddName('')
    }
  }

  function openAddDialog() {
    setAddName('')
    setAddKubeconfig('')
    setAddComputeProvider('k8s')
    setShowAdd(true)
  }

  const addFormValid = addName.trim() && (addComputeProvider === 'docker' || addKubeconfig.trim())

  async function handleAdd() {
    if (!addFormValid) return
    setAdding(true)
    try {
      const payload: { name: string; compute_provider: string; kubeconfig?: string } = {
        name: addName.trim(),
        compute_provider: addComputeProvider,
      }
      if (addComputeProvider === 'k8s') {
        payload.kubeconfig = addKubeconfig.trim()
      }
      const res = await clusterApi.create(payload)
      setClusters(prev => [res.data!, ...prev])
      toast.success('集群添加成功')
      setShowAdd(false)
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '添加集群失败')
    } finally {
      setAdding(false)
    }
  }

  async function handleTest(id: string) {
    setTestingId(id)
    try {
      const res = await clusterApi.testConnection(id)
      const result = res.data
      if (result?.ok) {
        const msg = result.nodes != null
          ? `连接成功 (v${result.version}, ${result.nodes} 节点)`
          : `连接成功 (v${result.version})`
        toast.success(msg)
        setClusters(prev => prev.map(c => c.id === id ? { ...c, status: 'connected' } : c))
      } else {
        toast.error(`连接失败: ${result?.message ?? '未知错误'}`)
      }
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '测试连接失败')
    } finally {
      setTestingId(null)
    }
  }

  async function handleRename() {
    if (!renameName.trim()) return
    setRenaming(true)
    try {
      await clusterApi.update(renameId, { name: renameName.trim() })
      setClusters(prev => prev.map(c => c.id === renameId ? { ...c, name: renameName.trim() } : c))
      toast.success('重命名成功')
      setShowRename(false)
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '重命名失败')
    } finally {
      setRenaming(false)
    }
  }

  async function handleDelete() {
    if (!confirmDelete) return
    try {
      await clusterApi.delete(confirmDelete.id)
      setClusters(prev => prev.filter(c => c.id !== confirmDelete.id))
      toast.success('集群已删除')
      setConfirmDelete(null)
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '删除集群失败')
    }
  }

  const isDocker = (c: ClusterInfo) => c.compute_provider === 'docker'

  return (
    <PageContainer>
      <PageHeader
        icon={<Server size={20} style={{ color: 'var(--ink-600)' }} />}
        title="集群管理"
        description="共享宿主所在的计算资源；装完一般不用再动"
        actions={
          clusters.length > 0 && (
            <Btn variant="primary" size="md" onClick={openAddDialog}>
              <Plus size={16} /> 添加集群
            </Btn>
          )
        }
      />

      <DegradedNotice>
        <b>集群现在是一次性配置，不是日常管理项。</b>智能体默认客居在共享宿主里，
        建智能体时已经不选集群了 —— 只有主动勾了「独占容器」这条例外通道，且这里配了
        不止一个集群时，才会露出集群选择。
        <div style={{ marginTop: 6 }}>
          Docker 单机形态下装完就不用再动这一页；改动只影响之后新建的独占实例，
          <b>不会迁移已经跑起来的容器</b>。
        </div>
      </DegradedNotice>

      {loading ? (
        <LoadingState />
      ) : clusters.length === 0 ? (
        <EmptyState
          icon={Server}
          title="尚未配置集群"
          description="添加一个 K8s 或 Docker 集群以部署和管理 AI 员工实例"
          action={<Btn variant="primary" size="md" onClick={openAddDialog}><Plus size={16} /> 添加集群</Btn>}
        />
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          {clusters.map((cluster) => (
            <div
              key={cluster.id}
              style={{
                display: 'flex', alignItems: 'center', justifyContent: 'space-between',
                padding: 16, borderRadius: 12, border: '1px solid var(--line-2)',
                background: '#fff', transition: 'border-color .15s',
              }}
            >
              <div style={{ display: 'flex', alignItems: 'center', gap: 12, minWidth: 0, flex: 1 }}>
                <div style={{
                  width: 36, height: 36, borderRadius: 9, flex: 'none',
                  background: isDocker(cluster) ? 'var(--info-bg)' : 'var(--hover)',
                  display: 'flex', alignItems: 'center', justifyContent: 'center',
                }}>
                  {isDocker(cluster)
                    ? <Container size={17} style={{ color: 'var(--info)' }} />
                    : <Server size={17} style={{ color: 'var(--ink-600)' }} />}
                </div>
                <div style={{ minWidth: 0 }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                    <span style={{ fontWeight: 500, fontSize: 14 }}>{cluster.name}</span>
                    <span style={{
                      width: 8, height: 8, borderRadius: '50%', flex: 'none',
                      background: cluster.status === 'connected' ? 'var(--ok)' : cluster.status === 'connecting' ? 'var(--run)' : 'var(--danger)',
                    }} />
                  </div>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginTop: 2 }}>
                    <span style={{ fontSize: 12, color: 'var(--ink-400)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {isDocker(cluster) ? 'Docker' : (cluster.api_server_url || '-')}
                    </span>
                    {cluster.k8s_version && !isDocker(cluster) && (
                      <span style={{ fontSize: 11, color: 'var(--ink-400)', flex: 'none' }}>{cluster.k8s_version}</span>
                    )}
                    {cluster.provider && !isDocker(cluster) && (
                      <span style={{ fontSize: 10, padding: '1px 6px', borderRadius: 4, background: 'var(--hover)', color: 'var(--ink-500)', flex: 'none' }}>
                        {cluster.provider}
                      </span>
                    )}
                  </div>
                </div>
              </div>
              <div style={{ display: 'flex', gap: 6, flex: 'none', marginLeft: 12 }}>
                <button onClick={() => handleTest(cluster.id)} disabled={testingId === cluster.id} style={actionBtnStyle} title="测试连接">
                  {testingId === cluster.id
                    ? <Loader2 size={16} style={{ animation: 'ncb-spin .9s linear infinite' }} />
                    : <Plug size={16} />}
                </button>
                {!isDocker(cluster) && (
                  <button onClick={() => { setRenameId(cluster.id); setRenameName(cluster.name); setShowRename(true) }} style={actionBtnStyle} title="重命名">
                    <Pencil size={16} />
                  </button>
                )}
                <button onClick={() => setConfirmDelete(cluster)} style={{ ...actionBtnStyle, color: 'var(--danger)' }} title="删除">
                  <Trash2 size={16} />
                </button>
              </div>
            </div>
          ))}
        </div>
      )}

      {/* 添加集群弹窗 */}
      <Modal open={showAdd} onClose={() => setShowAdd(false)} width={500}>
        <div style={{ padding: 24 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 20 }}>
            <span style={{ fontSize: 16, fontWeight: 600 }}>添加集群</span>
            <button onClick={() => setShowAdd(false)} style={{ border: 'none', background: 'transparent', cursor: 'pointer', color: 'var(--ink-400)' }}><X size={18} /></button>
          </div>

          {/* 类型选择器 */}
          <div style={{ marginBottom: 16 }}>
            <label style={{ fontSize: 13, fontWeight: 500, color: 'var(--ink-700)', marginBottom: 8, display: 'block' }}>集群类型</label>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
              <button
                onClick={() => selectType('k8s')}
                style={{
                  display: 'flex', alignItems: 'center', gap: 10, padding: '12px 14px',
                  borderRadius: 10, border: `2px solid ${addComputeProvider === 'k8s' ? 'var(--accent)' : 'var(--line-2)'}`,
                  background: addComputeProvider === 'k8s' ? 'var(--accent-bg)' : 'transparent',
                  cursor: 'pointer', textAlign: 'left', transition: 'border-color .15s',
                }}
              >
                <div style={{ width: 32, height: 32, borderRadius: 8, flex: 'none', background: 'var(--hover)', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
                  <Server size={15} style={{ color: 'var(--ink-600)' }} />
                </div>
                <div>
                  <div style={{ fontSize: 13, fontWeight: 500 }}>K8s</div>
                  <div style={{ fontSize: 11, color: 'var(--ink-400)' }}>Kubernetes 集群</div>
                </div>
              </button>
              <button
                onClick={() => selectType('docker')}
                style={{
                  display: 'flex', alignItems: 'center', gap: 10, padding: '12px 14px',
                  borderRadius: 10, border: `2px solid ${addComputeProvider === 'docker' ? 'var(--accent)' : 'var(--line-2)'}`,
                  background: addComputeProvider === 'docker' ? 'var(--info-bg)' : 'transparent',
                  cursor: 'pointer', textAlign: 'left', transition: 'border-color .15s',
                }}
              >
                <div style={{ width: 32, height: 32, borderRadius: 8, flex: 'none', background: 'var(--info-bg)', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
                  <Container size={15} style={{ color: 'var(--info)' }} />
                </div>
                <div>
                  <div style={{ fontSize: 13, fontWeight: 500 }}>Docker</div>
                  <div style={{ fontSize: 11, color: 'var(--ink-400)' }}>本地 Docker 引擎</div>
                </div>
              </button>
            </div>
          </div>

          {/* KubeConfig（仅 K8s） */}
          {addComputeProvider === 'k8s' && (
            <div style={{ marginBottom: 16 }}>
              <label style={{ fontSize: 13, fontWeight: 500, color: 'var(--ink-700)', marginBottom: 6, display: 'block' }}>KubeConfig</label>
              <Textarea value={addKubeconfig} onChange={setAddKubeconfig} rows={8} placeholder="粘贴 kubeconfig 内容..." style={{ fontFamily: 'var(--font-mono)', fontSize: 12 }} />
            </div>
          )}
          <div style={{ marginBottom: 16 }}>
            <label style={{ fontSize: 13, fontWeight: 500, color: 'var(--ink-700)', marginBottom: 6, display: 'block' }}>集群名称</label>
            <Input value={addName} onChange={setAddName} placeholder="为集群命名" />
          </div>
          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
            <Btn variant="ghost" size="md" onClick={() => setShowAdd(false)}>取消</Btn>
            <Btn variant="primary" size="md" onClick={handleAdd} disabled={!addFormValid || adding}>
              {adding ? <Loader2 size={16} style={{ animation: 'ncb-spin .9s linear infinite' }} /> : null}
              添加集群
            </Btn>
          </div>
        </div>
      </Modal>

      {/* 重命名弹窗 */}
      <Modal open={showRename} onClose={() => setShowRename(false)} width={380}>
        <div style={{ padding: 24 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16 }}>
            <span style={{ fontSize: 16, fontWeight: 600 }}>重命名集群</span>
            <button onClick={() => setShowRename(false)} style={{ border: 'none', background: 'transparent', cursor: 'pointer', color: 'var(--ink-400)' }}><X size={18} /></button>
          </div>
          <Input value={renameName} onChange={setRenameName} onKeyDown={(e) => { if (e.key === 'Enter') handleRename() }} />
          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 16 }}>
            <Btn variant="ghost" size="md" onClick={() => setShowRename(false)}>取消</Btn>
            <Btn variant="primary" size="md" onClick={handleRename} disabled={!renameName.trim() || renaming}>
              {renaming ? '保存中...' : '确认'}
            </Btn>
          </div>
        </div>
      </Modal>

      <ConfirmDialog
        open={!!confirmDelete}
        title="删除集群"
        danger
        message={<>确定要删除集群 <strong>{confirmDelete?.name}</strong> 吗？此操作不可逆。</>}
        confirmLabel="删除"
        onConfirm={handleDelete}
        onCancel={() => setConfirmDelete(null)}
      />
    </PageContainer>
  )
}

const actionBtnStyle: React.CSSProperties = {
  width: 32, height: 32, borderRadius: 7,
  border: '1px solid var(--line-2)', background: 'transparent',
  cursor: 'pointer', display: 'flex', alignItems: 'center', justifyContent: 'center',
  color: 'var(--ink-500)',
}
