// SettingsTab.tsx — 知识库设置：基础信息、可见性、嵌入模型、默认分段、检索配置，
// 以及删除知识库。外部知识库隐藏本地专属项（嵌入模型、分段配置）。
import { useEffect, useState } from 'react'
import { Icon } from '../icons'
import { Badge, Btn, Modal } from '../primitives'
import * as kbApi from './api'
import { ChunkConfig } from './ChunkConfig'
import { ExternalRetrievalSettings, RetrievalSettings } from './RetrievalSettings'
import {
  Checkbox,
  ErrorBar,
  Field,
  Section,
  Select,
  TextArea,
  TextInput,
  errMsg,
} from './controls'
import type {
  AvailableEmbeddingModel,
  AvailableRerankModel,
  DocumentParseConfig,
  KnowledgeBaseInfo,
  RetrievalConfig,
  Visibility,
  WorkspaceBrief,
} from './types'

const VISIBILITY_OPTIONS: { value: Visibility; label: string }[] = [
  { value: 'private', label: '私有 · 仅自己可见' },
  { value: 'workspaces', label: '指定办公室可见' },
  { value: 'global', label: '组织内全员可见' },
]

export function SettingsTab({
  kb,
  onUpdated,
  onDeleted,
}: {
  kb: KnowledgeBaseInfo
  onUpdated: (kb: KnowledgeBaseInfo) => void
  onDeleted: () => void
}) {
  const isExternal = kb.provider === 'external'
  const readOnly = !kb.can_write

  const [name, setName] = useState(kb.name)
  const [description, setDescription] = useState(kb.description)
  const [visibility, setVisibility] = useState<Visibility>(kb.visibility)
  const [workspaceIds, setWorkspaceIds] = useState<string[]>(kb.workspace_ids)
  const [embeddingModel, setEmbeddingModel] = useState(kb.embedding_model || '')
  const [parseConfig, setParseConfig] = useState<DocumentParseConfig>({
    parse_type: kb.parse_type,
    chunk_size: kb.chunk_size,
    chunk_overlap: kb.chunk_overlap,
  })
  const [retrieval, setRetrieval] = useState<RetrievalConfig>(kb.retrieval)

  const [workspaces, setWorkspaces] = useState<WorkspaceBrief[]>([])
  const [embeddingModels, setEmbeddingModels] = useState<AvailableEmbeddingModel[]>([])
  const [rerankModels, setRerankModels] = useState<AvailableRerankModel[]>([])

  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [note, setNote] = useState('')
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [deleteInput, setDeleteInput] = useState('')

  useEffect(() => {
    let alive = true
    kbApi.listWorkspaces()
      .then((ws) => { if (alive) setWorkspaces(ws) })
      .catch(() => { /* 办公室列表拉不到时只影响 workspaces 可见性一项 */ })
    void (async () => {
      const [emb, rer] = await Promise.all([
        kbApi.listEmbeddingModels().catch(() => []),
        kbApi.listRerankModels().catch(() => []),
      ])
      if (!alive) return
      setEmbeddingModels(emb)
      setRerankModels(rer)
    })()
    return () => { alive = false }
  }, [])

  const save = async () => {
    if (saving || readOnly) return
    if (!name.trim()) { setError('知识库名称不能为空'); return }
    setSaving(true)
    setError('')
    setNote('')
    try {
      const dim = embeddingModels.find((m) => m.model === embeddingModel)?.dimension ?? null
      const updated = await kbApi.updateKb(kb.id, {
        name: name.trim(),
        description: description.trim(),
        visibility,
        workspace_ids: visibility === 'workspaces' ? workspaceIds : [],
        retrieval,
        ...(isExternal ? {} : {
          embedding_model: embeddingModel || null,
          embedding_dim: dim,
          parse_type: parseConfig.parse_type,
          chunk_size: parseConfig.chunk_size,
          chunk_overlap: parseConfig.chunk_overlap,
        }),
      })
      onUpdated(updated)
      setNote('已保存')
      window.setTimeout(() => setNote(''), 3000)
    } catch (e) {
      setError(errMsg(e, '保存失败'))
    } finally {
      setSaving(false)
    }
  }

  const doDelete = async () => {
    try {
      await kbApi.deleteKb(kb.id)
      onDeleted()
    } catch (e) {
      setConfirmDelete(false)
      setError(errMsg(e, '删除知识库失败'))
    }
  }

  const toggleWorkspace = (id: string) => {
    setWorkspaceIds((prev) => (
      prev.includes(id) ? prev.filter((w) => w !== id) : [...prev, id]
    ))
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 24, maxWidth: 620 }}>
      {readOnly && (
        <div style={{ fontSize: 12.5, color: 'var(--ink-400)' }}>
          你对该知识库只有只读权限，设置不可修改。
        </div>
      )}

      <Section title="基础信息">
        <Field label="名称">
          <TextInput value={name} onChange={setName} disabled={readOnly} placeholder="知识库名称" />
        </Field>
        <Field label="描述" hint="描述会作为知识库用途的说明展示给 AI 员工">
          <TextArea value={description} onChange={setDescription} rows={3} disabled={readOnly} />
        </Field>
      </Section>

      <Section title="可见性" desc="决定哪些成员能在自己的知识库列表里看到它。">
        <Select
          value={visibility}
          onChange={(v) => setVisibility(v as Visibility)}
          options={VISIBILITY_OPTIONS}
          disabled={readOnly}
        />
        {visibility === 'workspaces' && (
          <div style={{ border: '1px solid var(--line-2)', borderRadius: 10, padding: 6, maxHeight: 190, overflowY: 'auto' }}>
            {workspaces.length === 0 ? (
              <div style={{ padding: '10px 8px', fontSize: 12.5, color: 'var(--ink-400)' }}>暂无可选办公室</div>
            ) : (
              workspaces.map((w) => (
                <Checkbox
                  key={w.id}
                  checked={workspaceIds.includes(w.id)}
                  onChange={() => toggleWorkspace(w.id)}
                  label={w.name}
                  disabled={readOnly}
                />
              ))
            )}
          </div>
        )}
        <div style={{ fontSize: 11.5, color: 'var(--ink-400)', lineHeight: 1.6 }}>
          可见性只影响成员能否看到与管理这个库。AI 员工的检索范围另行判定 —— 只有在智能体详情的「知识库」标签里显式关联，它才能检索到本库。
        </div>
      </Section>

      {!isExternal && (
        <>
          <Section title="嵌入模型" desc="更换模型后新文档按新模型向量化；已入库文档的向量维度对不上，会被检索跳过，需重新分段才会更新。">
            <Select
              value={embeddingModel}
              onChange={setEmbeddingModel}
              options={[
                { value: '', label: '跟随平台默认' },
                ...embeddingModels.map((m) => ({
                  value: m.model,
                  label: m.dimension ? `${m.name}（${m.dimension} 维）` : m.name,
                })),
              ]}
              disabled={readOnly}
            />
          </Section>

          <Section title="默认分段" desc="新上传的文档若未单独指定分段设置，就采用这里的配置。">
            <ChunkConfig value={parseConfig} onChange={setParseConfig} disabled={readOnly} />
          </Section>
        </>
      )}

      <Section title="检索设置" desc="AI 员工检索本库时使用的默认参数。">
        {isExternal ? (
          <ExternalRetrievalSettings value={retrieval} onChange={setRetrieval} disabled={readOnly} />
        ) : (
          <RetrievalSettings
            value={retrieval}
            onChange={setRetrieval}
            rerankModels={rerankModels}
            disabled={readOnly}
          />
        )}
      </Section>

      {error && <ErrorBar text={error} />}

      {!readOnly && (
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <Btn variant="primary" onClick={() => void save()}>{saving ? '保存中…' : '保存设置'}</Btn>
          {note && <span style={{ fontSize: 12.5, color: 'var(--ok)' }}>{note}</span>}
        </div>
      )}

      {kb.can_write && (
        <Section title="危险操作">
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: 12,
              border: '1px solid rgba(220,60,60,.2)',
              borderRadius: 11,
              padding: '12px 14px',
            }}
          >
            <div style={{ flex: 1, minWidth: 0 }}>
              <div style={{ fontSize: 13, fontWeight: 600, color: 'var(--ink-900)' }}>删除知识库</div>
              <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 3, lineHeight: 1.6 }}>
                删除后本库的全部文档与分段都不再参与检索，已关联的 AI 员工会失去这部分知识。
              </div>
            </div>
            <Btn
              variant="ghost"
              onClick={() => { setDeleteInput(''); setConfirmDelete(true) }}
              style={{ flex: 'none', color: 'var(--danger)', borderColor: 'rgba(220,60,60,.3)' }}
            >
              <Icon.Trash size={15} />
              删除
            </Btn>
          </div>
        </Section>
      )}

      <Modal open={confirmDelete} onClose={() => setConfirmDelete(false)} width={420}>
        <div style={{ padding: '22px 24px 16px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 10 }}>
            <span style={{ fontSize: 15, fontWeight: 600, color: 'var(--ink-900)' }}>删除知识库</span>
            <Badge>不可撤销</Badge>
          </div>
          <div style={{ fontSize: 13, color: 'var(--ink-500)', lineHeight: 1.7, marginBottom: 12 }}>
            即将删除「{kb.name}」及其全部文档。请输入知识库名称以确认。
          </div>
          <TextInput value={deleteInput} onChange={setDeleteInput} placeholder={kb.name} />
        </div>
        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, padding: '0 24px 20px' }}>
          <Btn variant="quiet" size="sm" onClick={() => setConfirmDelete(false)}>取消</Btn>
          <Btn
            variant="primary"
            size="sm"
            onClick={() => { if (deleteInput.trim() === kb.name) void doDelete() }}
            style={{
              background: 'var(--danger)',
              borderColor: 'var(--danger)',
              opacity: deleteInput.trim() === kb.name ? 1 : 0.5,
              cursor: deleteInput.trim() === kb.name ? 'pointer' : 'default',
            }}
          >
            确认删除
          </Btn>
        </div>
      </Modal>
    </div>
  )
}
