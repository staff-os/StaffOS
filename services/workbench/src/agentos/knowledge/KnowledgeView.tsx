// KnowledgeView.tsx — 知识库列表页：列表卡片 + 新建知识库弹窗 + 外部 API 连接入口。
// 与 portal 的 views/KnowledgeBaseList.vue 功能对齐（内置 RAG / 外部 Dify 两类库）。
import { useCallback, useEffect, useState } from 'react'
import { Icon } from '../icons'
import { Badge, Btn, Modal } from '../primitives'
import * as kbApi from './api'
import { ChunkConfig, defaultParseConfig } from './ChunkConfig'
import { Checkbox, EmptyState, ErrorBar, Field, Hint, Select, TextArea, TextInput, errMsg } from './controls'
import { ExternalApiModal } from './ExternalApiModal'
import { ExternalRetrievalSettings, RetrievalSettings } from './RetrievalSettings'
import {
  defaultRetrievalConfig,
  type AvailableEmbeddingModel,
  type AvailableRerankModel,
  type DifyDatasetInfo,
  type DocumentParseConfig,
  type ExternalKnowledgeApiInfo,
  type KbProvider,
  type KnowledgeBaseListItem,
  type RetrievalConfig,
  type Visibility,
  type WorkspaceBrief,
} from './types'

const VISIBILITY_LABEL: Record<Visibility, string> = {
  private: '仅自己',
  workspaces: '指定办公室',
  global: '组织内公开',
}

export function KnowledgeView({ onOpenKb }: { onOpenKb: (kbId: string) => void }) {
  const [items, setItems] = useState<KnowledgeBaseListItem[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [createOpen, setCreateOpen] = useState(false)
  const [externalOpen, setExternalOpen] = useState(false)

  const reload = useCallback(() => {
    setLoading(true)
    setError('')
    kbApi
      .listKbs()
      .then((list) => { setItems(list); setLoading(false) })
      .catch((e) => { setError(errMsg(e, '加载知识库失败')); setLoading(false) })
  }, [])

  useEffect(() => { reload() }, [reload])

  return (
    <div style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column', background: '#fff' }}>
      <div
        style={{
          flex: 'none',
          display: 'flex',
          alignItems: 'center',
          gap: 12,
          padding: '14px 22px',
          borderBottom: '1px solid var(--line)',
        }}
      >
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ fontSize: 16, fontWeight: 700, color: 'var(--ink-900)' }}>知识库</div>
          <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 2 }}>
            上传企业文档，供 AI 员工检索引用；需在智能体的「知识库」页关联后才会生效。
          </div>
        </div>
        <Btn variant="ghost" onClick={() => setExternalOpen(true)} title="管理外部知识库 API 连接">
          <Icon.Globe size={15} />
          外部连接
        </Btn>
        <Btn variant="ghost" onClick={reload} title="刷新列表">
          <Icon.Refresh size={15} />
          刷新
        </Btn>
        <Btn variant="primary" onClick={() => setCreateOpen(true)}>
          <Icon.Plus size={15} />
          新建知识库
        </Btn>
      </div>

      <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', padding: '20px 22px' }}>
        <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
          {error && <ErrorBar text={error} />}
          {loading ? (
            <Hint text="加载中…" />
          ) : items.length === 0 ? (
            <EmptyState
              title="还没有知识库"
              desc="创建知识库并上传文档后，AI 员工就能在对话中检索其中的内容。"
              action={<Btn variant="primary" onClick={() => setCreateOpen(true)}><Icon.Plus size={15} />新建知识库</Btn>}
            />
          ) : (
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(300px, 1fr))', gap: 12 }}>
              {items.map((kb) => (
                <KbCard key={kb.id} kb={kb} onClick={() => onOpenKb(kb.id)} />
              ))}
            </div>
          )}
        </div>
      </div>

      <CreateKbModal
        open={createOpen}
        onClose={() => setCreateOpen(false)}
        onCreated={(kbId) => { setCreateOpen(false); reload(); onOpenKb(kbId) }}
      />
      <ExternalApiModal
        open={externalOpen}
        onClose={() => setExternalOpen(false)}
        onImported={reload}
      />
    </div>
  )
}

function KbCard({ kb, onClick }: { kb: KnowledgeBaseListItem; onClick: () => void }) {
  const [hover, setHover] = useState(false)
  return (
    <button
      onClick={onClick}
      onMouseEnter={() => setHover(true)}
      onMouseLeave={() => setHover(false)}
      style={{
        display: 'flex',
        flexDirection: 'column',
        gap: 9,
        padding: 15,
        border: '1px solid var(--line-2)',
        borderRadius: 13,
        background: hover ? 'var(--hover)' : '#fff',
        cursor: 'pointer',
        textAlign: 'left',
        transition: 'background .12s',
      }}
    >
      <div style={{ display: 'flex', alignItems: 'center', gap: 9 }}>
        <span
          style={{
            width: 32,
            height: 32,
            borderRadius: 10,
            flex: 'none',
            display: 'inline-flex',
            alignItems: 'center',
            justifyContent: 'center',
            background: 'rgba(47,93,80,.1)',
            color: 'var(--accent)',
          }}
        >
          <Icon.Book size={17} />
        </span>
        <span
          style={{
            flex: 1,
            minWidth: 0,
            fontSize: 14.5,
            fontWeight: 600,
            color: 'var(--ink-900)',
            whiteSpace: 'nowrap',
            overflow: 'hidden',
            textOverflow: 'ellipsis',
          }}
        >
          {kb.name}
        </span>
        <Icon.ChevronR size={15} style={{ color: 'var(--ink-400)', flex: 'none' }} />
      </div>
      <div
        style={{
          fontSize: 12.5,
          color: 'var(--ink-500)',
          lineHeight: 1.6,
          minHeight: 20,
          display: '-webkit-box',
          WebkitLineClamp: 2,
          WebkitBoxOrient: 'vertical',
          overflow: 'hidden',
        }}
      >
        {kb.description || '暂无描述'}
      </div>
      <div style={{ display: 'flex', alignItems: 'center', gap: 7, flexWrap: 'wrap' }}>
        {kb.provider === 'external' && <Badge tone="info">外部</Badge>}
        <Badge>{VISIBILITY_LABEL[kb.visibility]}</Badge>
        <Badge tone="default">{kb.document_count} 个文档</Badge>
        {!kb.can_write && <Badge>只读</Badge>}
      </div>
    </button>
  )
}

function CreateKbModal({
  open,
  onClose,
  onCreated,
}: {
  open: boolean
  onClose: () => void
  onCreated: (kbId: string) => void
}) {
  const [name, setName] = useState('')
  const [desc, setDesc] = useState('')
  const [provider, setProvider] = useState<KbProvider>('local')
  const [visibility, setVisibility] = useState<Visibility>('private')
  const [workspaceIds, setWorkspaceIds] = useState<string[]>([])
  const [embeddingChoice, setEmbeddingChoice] = useState('')
  const [parse, setParse] = useState<DocumentParseConfig>(defaultParseConfig)
  const [retrieval, setRetrieval] = useState<RetrievalConfig>(defaultRetrievalConfig)
  const [externalApiId, setExternalApiId] = useState('')
  const [externalKnowledgeId, setExternalKnowledgeId] = useState('')
  const [datasets, setDatasets] = useState<DifyDatasetInfo[]>([])
  const [datasetsLoading, setDatasetsLoading] = useState(false)

  const [workspaces, setWorkspaces] = useState<WorkspaceBrief[]>([])
  const [embeddingModels, setEmbeddingModels] = useState<AvailableEmbeddingModel[]>([])
  const [rerankModels, setRerankModels] = useState<AvailableRerankModel[]>([])
  const [externalApis, setExternalApis] = useState<ExternalKnowledgeApiInfo[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  // 打开时重置表单并拉取可选项（办公室 / 模型 / 外部连接）
  useEffect(() => {
    if (!open) return
    setName('')
    setDesc('')
    setProvider('local')
    setVisibility('private')
    setWorkspaceIds([])
    setEmbeddingChoice('')
    setParse(defaultParseConfig())
    setRetrieval(defaultRetrievalConfig())
    setExternalApiId('')
    setExternalKnowledgeId('')
    setDatasets([])
    setError('')
    setBusy(false)
    void kbApi.listWorkspaces().then(setWorkspaces).catch(() => setWorkspaces([]))
    void kbApi.listExternalApis().then(setExternalApis).catch(() => setExternalApis([]))
    void kbApi.listEmbeddingModels().then(setEmbeddingModels).catch(() => setEmbeddingModels([]))
    void kbApi.listRerankModels().then(setRerankModels).catch(() => setRerankModels([]))
  }, [open])

  const selectedApi = externalApis.find((a) => a.id === externalApiId)

  // 选中 Dify 连接后拉取其知识库列表，供选择 external_knowledge_id
  const onApiChange = (id: string) => {
    setExternalApiId(id)
    setExternalKnowledgeId('')
    setDatasets([])
    const api = externalApis.find((a) => a.id === id)
    if (!api || api.adapter_type !== 'dify') return
    setDatasetsLoading(true)
    kbApi
      .listDifyDatasets(id)
      .then(setDatasets)
      .catch((e) => setError(errMsg(e, '获取外部知识库列表失败')))
      .finally(() => setDatasetsLoading(false))
  }

  const submit = async () => {
    if (busy) return
    if (!name.trim()) { setError('请填写知识库名称'); return }
    if (visibility === 'workspaces' && workspaceIds.length === 0) {
      setError('指定办公室可见时至少选择一个办公室')
      return
    }
    if (provider === 'external' && (!externalApiId || !externalKnowledgeId.trim())) {
      setError('外部知识库需要选择 API 连接并指定外部知识库 ID')
      return
    }
    setBusy(true)
    setError('')
    try {
      const model = embeddingModels.find((m) => m.id === embeddingChoice)
      const kb = await kbApi.createKb({
        name: name.trim(),
        description: desc,
        visibility,
        workspace_ids: visibility === 'workspaces' ? workspaceIds : [],
        provider,
        ...(provider === 'external'
          ? {
            external_api_id: externalApiId,
            external_knowledge_id: externalKnowledgeId.trim(),
          }
          : {
            embedding_model: model ? model.model : null,
            embedding_dim: model?.dimension ?? null,
            parse_type: parse.parse_type,
            chunk_size: parse.chunk_size,
            chunk_overlap: parse.chunk_overlap,
          }),
        retrieval,
      })
      onCreated(kb.id)
    } catch (e) {
      setError(errMsg(e, '创建失败，请稍后重试'))
      setBusy(false)
    }
  }

  return (
    <Modal open={open} onClose={() => !busy && onClose()} width={580}>
      <div style={{ padding: '20px 22px 14px' }}>
        <div style={{ fontSize: 16, fontWeight: 700, color: 'var(--ink-900)', marginBottom: 16 }}>新建知识库</div>

        <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
          <Field label="名称">
            <TextInput value={name} onChange={setName} placeholder="例如：产品手册" />
          </Field>
          <Field label="描述">
            <TextArea value={desc} onChange={setDesc} placeholder="这个知识库放什么内容，帮助 AI 员工判断何时检索" />
          </Field>

          <Field label="类型">
            <Select
              value={provider}
              onChange={(v) => setProvider(v as KbProvider)}
              options={[
                { value: 'local', label: '内置知识库（上传文档，本地向量化）' },
                { value: 'external', label: '外部知识库（对接 Dify 等外部服务）' },
              ]}
            />
          </Field>

          {provider === 'external' && (
            <>
              <Field label="API 连接" hint={externalApis.length ? undefined : '还没有外部连接，先在列表页「外部连接」中添加'}>
                <Select
                  value={externalApiId}
                  onChange={onApiChange}
                  options={[
                    { value: '', label: '选择 API 连接' },
                    ...externalApis.map((a) => ({ value: a.id, label: `${a.name}（${a.adapter_type === 'dify' ? 'Dify' : '通用'}）` })),
                  ]}
                />
              </Field>
              {selectedApi?.adapter_type === 'dify' ? (
                <Field label="外部知识库" hint={datasetsLoading ? '正在拉取上游知识库…' : undefined}>
                  <Select
                    value={externalKnowledgeId}
                    onChange={setExternalKnowledgeId}
                    options={[
                      { value: '', label: datasets.length ? '选择上游知识库' : '上游暂无可用知识库' },
                      ...datasets.map((d) => ({ value: d.id, label: `${d.name}（${d.document_count} 个文档）` })),
                    ]}
                  />
                </Field>
              ) : (
                <Field label="外部知识库 ID" hint="通用 external_api 规范：填写上游的 knowledge_id">
                  <TextInput value={externalKnowledgeId} onChange={setExternalKnowledgeId} placeholder="knowledge_id" />
                </Field>
              )}
            </>
          )}

          <Field label="可见范围">
            <Select
              value={visibility}
              onChange={(v) => setVisibility(v as Visibility)}
              options={[
                { value: 'private', label: VISIBILITY_LABEL.private },
                { value: 'workspaces', label: VISIBILITY_LABEL.workspaces },
                { value: 'global', label: VISIBILITY_LABEL.global },
              ]}
            />
          </Field>

          {visibility === 'workspaces' && (
            <Field label="可见的办公室">
              <div style={{ maxHeight: 168, overflowY: 'auto', border: '1px solid var(--line-2)', borderRadius: 9, padding: 4 }}>
                {workspaces.length === 0 ? (
                  <div style={{ fontSize: 12.5, color: 'var(--ink-400)', padding: '10px 8px' }}>暂无可选办公室</div>
                ) : (
                  workspaces.map((w) => (
                    <Checkbox
                      key={w.id}
                      checked={workspaceIds.includes(w.id)}
                      label={w.name}
                      onChange={(on) =>
                        setWorkspaceIds((ids) => (on ? [...ids, w.id] : ids.filter((i) => i !== w.id)))
                      }
                    />
                  ))
                )}
              </div>
            </Field>
          )}

          {provider === 'local' && (
            <>
              <Field
                label="嵌入模型"
                hint="不选则用系统自带的向量模型：零配置、不联网，够小型知识库用。文档量大或检索要求高时，在管理端配一个 embedding 模型再选。"
              >
                <Select
                  value={embeddingChoice}
                  onChange={setEmbeddingChoice}
                  options={[
                    { value: '', label: '跟随平台默认' },
                    ...embeddingModels.map((m) => ({
                      value: m.id,
                      label: m.dimension ? `${m.name}（${m.dimension} 维）` : m.name,
                    })),
                  ]}
                />
              </Field>
              <ChunkConfig value={parse} onChange={setParse} />
            </>
          )}

          <div>
            <div style={{ fontSize: 12.5, fontWeight: 500, color: 'var(--ink-700)', marginBottom: 6 }}>检索设置</div>
            {provider === 'external' ? (
              <ExternalRetrievalSettings value={retrieval} onChange={setRetrieval} />
            ) : (
              <RetrievalSettings value={retrieval} onChange={setRetrieval} rerankModels={rerankModels} />
            )}
          </div>

          {error && <ErrorBar text={error} />}
        </div>
      </div>

      <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10, padding: '0 22px 20px' }}>
        <Btn variant="quiet" onClick={() => !busy && onClose()}>取消</Btn>
        <Btn variant="primary" onClick={() => void submit()}>{busy ? '创建中…' : '创建'}</Btn>
      </div>
    </Modal>
  )
}
