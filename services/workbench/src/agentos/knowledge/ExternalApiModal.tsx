// ExternalApiModal.tsx — 外部知识库 API 连接管理：列表 / 新建 / 编辑 / 删除，
// 以及 Dify 连接的知识库批量导入。对齐 portal 的 ExternalApiManageModal.vue。
import { useCallback, useEffect, useState } from 'react'
import { Icon } from '../icons'
import { Badge, Btn, Modal } from '../primitives'
import * as kbApi from './api'
import { Checkbox, ErrorBar, Field, Hint, Select, TextInput, errMsg } from './controls'
import type { DifyDatasetInfo, ExternalApiAdapterType, ExternalKnowledgeApiInfo } from './types'

type Pane =
  | { mode: 'list' }
  | { mode: 'form'; api: ExternalKnowledgeApiInfo | null }
  | { mode: 'import'; apiId: string; apiName: string }

export function ExternalApiModal({
  open,
  onClose,
  onImported,
}: {
  open: boolean
  onClose: () => void
  onImported: () => void
}) {
  const [apis, setApis] = useState<ExternalKnowledgeApiInfo[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [pane, setPane] = useState<Pane>({ mode: 'list' })
  const [confirmDelete, setConfirmDelete] = useState<ExternalKnowledgeApiInfo | null>(null)

  const reload = useCallback(() => {
    setLoading(true)
    setError('')
    kbApi
      .listExternalApis()
      .then((list) => { setApis(list); setLoading(false) })
      .catch((e) => { setError(errMsg(e, '加载外部连接失败')); setLoading(false) })
  }, [])

  useEffect(() => {
    if (!open) return
    setPane({ mode: 'list' })
    setConfirmDelete(null)
    reload()
  }, [open, reload])

  const doDelete = async () => {
    if (!confirmDelete) return
    try {
      await kbApi.deleteExternalApi(confirmDelete.id)
      setConfirmDelete(null)
      reload()
    } catch (e) {
      setError(errMsg(e, '删除失败'))
      setConfirmDelete(null)
    }
  }

  return (
    <>
      <Modal open={open} onClose={onClose} width={600}>
        <div style={{ padding: '20px 22px 16px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 14 }}>
            {pane.mode !== 'list' && (
              <Btn variant="quiet" size="sm" onClick={() => setPane({ mode: 'list' })}>
                <Icon.ChevronR size={14} style={{ transform: 'rotate(180deg)' }} />
                返回
              </Btn>
            )}
            <div style={{ flex: 1, minWidth: 0, fontSize: 16, fontWeight: 700, color: 'var(--ink-900)' }}>
              {pane.mode === 'form'
                ? (pane.api ? '编辑连接' : '新建连接')
                : pane.mode === 'import'
                  ? `从「${pane.apiName}」导入`
                  : '外部知识库连接'}
            </div>
            {pane.mode === 'list' && (
              <Btn variant="primary" size="sm" onClick={() => setPane({ mode: 'form', api: null })}>
                <Icon.Plus size={14} />
                新建连接
              </Btn>
            )}
          </div>

          {error && <div style={{ marginBottom: 12 }}><ErrorBar text={error} /></div>}

          {pane.mode === 'list' && (
            loading ? (
              <Hint text="加载中…" />
            ) : apis.length === 0 ? (
              <Hint text="还没有外部连接。新建后即可把 Dify 等外部知识库接入。" />
            ) : (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                {apis.map((a) => (
                  <div
                    key={a.id}
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      gap: 10,
                      padding: '11px 12px',
                      border: '1px solid var(--line-2)',
                      borderRadius: 11,
                    }}
                  >
                    <Icon.Globe size={16} style={{ color: 'var(--ink-500)', flex: 'none' }} />
                    <div style={{ flex: 1, minWidth: 0 }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 7 }}>
                        <span style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-900)' }}>{a.name}</span>
                        <Badge tone={a.adapter_type === 'dify' ? 'info' : 'default'}>
                          {a.adapter_type === 'dify' ? 'Dify' : '通用'}
                        </Badge>
                        <Badge>{a.kb_count} 个知识库</Badge>
                      </div>
                      <div
                        className="mono"
                        style={{ fontSize: 11, color: 'var(--ink-400)', marginTop: 2, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}
                      >
                        {a.endpoint} · {a.api_key_masked}
                      </div>
                    </div>
                    {a.adapter_type === 'dify' && (
                      <Btn variant="ghost" size="sm" onClick={() => setPane({ mode: 'import', apiId: a.id, apiName: a.name })}>
                        <Icon.Download size={14} />
                        导入
                      </Btn>
                    )}
                    {a.can_write && (
                      <>
                        <Btn variant="quiet" size="sm" onClick={() => setPane({ mode: 'form', api: a })} title="编辑">
                          <Icon.Edit size={14} />
                        </Btn>
                        <Btn variant="quiet" size="sm" onClick={() => setConfirmDelete(a)} title="删除">
                          <Icon.Trash size={14} style={{ color: 'var(--danger)' }} />
                        </Btn>
                      </>
                    )}
                  </div>
                ))}
              </div>
            )
          )}

          {pane.mode === 'form' && (
            <ApiForm
              api={pane.api}
              onCancel={() => setPane({ mode: 'list' })}
              onSaved={(created) => {
                reload()
                // 新建 Dify 连接后直接进入导入，省一次手动跳转
                if (created && created.adapter_type === 'dify') {
                  setPane({ mode: 'import', apiId: created.id, apiName: created.name })
                } else {
                  setPane({ mode: 'list' })
                }
              }}
            />
          )}

          {pane.mode === 'import' && (
            <ImportPane
              apiId={pane.apiId}
              onImported={() => { onImported(); reload() }}
            />
          )}
        </div>
      </Modal>

      <Modal open={!!confirmDelete} onClose={() => setConfirmDelete(null)} width={400}>
        <div style={{ padding: '22px 24px 16px' }}>
          <div style={{ fontSize: 15, fontWeight: 600, color: 'var(--ink-900)', marginBottom: 8 }}>删除外部连接</div>
          <div style={{ fontSize: 13, color: 'var(--ink-500)', lineHeight: 1.65 }}>
            确定删除「{confirmDelete?.name}」？使用该连接的知识库将无法再检索。
          </div>
        </div>
        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, padding: '0 24px 20px' }}>
          <Btn variant="quiet" size="sm" onClick={() => setConfirmDelete(null)}>取消</Btn>
          <Btn
            variant="primary"
            size="sm"
            onClick={() => void doDelete()}
            style={{ background: 'var(--danger)', borderColor: 'var(--danger)' }}
          >
            删除
          </Btn>
        </div>
      </Modal>
    </>
  )
}

function ApiForm({
  api,
  onCancel,
  onSaved,
}: {
  api: ExternalKnowledgeApiInfo | null
  onCancel: () => void
  onSaved: (created: ExternalKnowledgeApiInfo | null) => void
}) {
  const [name, setName] = useState(api?.name ?? '')
  const [endpoint, setEndpoint] = useState(api?.endpoint ?? '')
  const [apiKey, setApiKey] = useState('')
  const [adapterType, setAdapterType] = useState<ExternalApiAdapterType>(api?.adapter_type ?? 'external_api')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const submit = async () => {
    if (busy) return
    if (!name.trim() || !endpoint.trim()) { setError('名称与地址均为必填'); return }
    if (!api && !apiKey.trim()) { setError('新建连接必须填写 API Key'); return }
    setBusy(true)
    setError('')
    try {
      if (api) {
        // api_key 留空表示不修改
        await kbApi.updateExternalApi(api.id, {
          name: name.trim(),
          endpoint: endpoint.trim(),
          ...(apiKey.trim() ? { api_key: apiKey.trim() } : {}),
        })
        onSaved(null)
      } else {
        const created = await kbApi.createExternalApi({
          name: name.trim(),
          endpoint: endpoint.trim(),
          api_key: apiKey.trim(),
          adapter_type: adapterType,
        })
        onSaved(created)
      }
    } catch (e) {
      setError(errMsg(e, '保存失败，请稍后重试'))
      setBusy(false)
    }
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <Field label="名称">
        <TextInput value={name} onChange={setName} placeholder="例如：内部 Dify" />
      </Field>
      <Field label="服务地址" hint="Dify 填到 /v1，通用规范填 retrieval 端点所在的基础地址">
        <TextInput value={endpoint} onChange={setEndpoint} placeholder="https://dify.example.com/v1" />
      </Field>
      <Field label="API Key" hint={api ? '留空表示不修改现有 Key' : undefined}>
        <TextInput type="password" value={apiKey} onChange={setApiKey} placeholder={api ? '••••••••' : 'dataset-xxxxxxxx'} />
      </Field>
      {!api && (
        <Field label="连接类型" hint="Dify 类型支持拉取上游知识库列表并批量导入">
          <Select
            value={adapterType}
            onChange={(v) => setAdapterType(v as ExternalApiAdapterType)}
            options={[
              { value: 'external_api', label: '通用外部知识库 API' },
              { value: 'dify', label: 'Dify' },
            ]}
          />
        </Field>
      )}
      {error && <ErrorBar text={error} />}
      <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10 }}>
        <Btn variant="quiet" onClick={() => !busy && onCancel()}>取消</Btn>
        <Btn variant="primary" onClick={() => void submit()}>{busy ? '保存中…' : '保存'}</Btn>
      </div>
    </div>
  )
}

function ImportPane({ apiId, onImported }: { apiId: string; onImported: () => void }) {
  const [datasets, setDatasets] = useState<DifyDatasetInfo[]>([])
  const [loading, setLoading] = useState(true)
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [imported, setImported] = useState<Set<string>>(new Set())
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [note, setNote] = useState('')

  useEffect(() => {
    setLoading(true)
    setError('')
    kbApi
      .listDifyDatasets(apiId)
      .then((list) => { setDatasets(list); setLoading(false) })
      .catch((e) => { setError(errMsg(e, '拉取上游知识库失败')); setLoading(false) })
  }, [apiId])

  const toggle = (id: string) => {
    if (imported.has(id)) return
    setSelected((s) => {
      const next = new Set(s)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  const submit = async () => {
    if (busy || selected.size === 0) return
    setBusy(true)
    setError('')
    setNote('')
    try {
      const payload = datasets
        .filter((d) => selected.has(d.id))
        .map((d) => ({ dataset_id: d.id, name: d.name, description: d.description }))
      const result = await kbApi.importDifyDatasets(apiId, payload)
      setImported((s) => new Set([...s, ...selected]))
      setSelected(new Set())
      const parts: string[] = []
      if (result.imported.length) parts.push(`已导入 ${result.imported.length} 个`)
      if (result.skipped_count) parts.push(`跳过 ${result.skipped_count} 个已存在的`)
      setNote(parts.join('，') || '没有需要导入的知识库')
      if (result.imported.length) onImported()
    } catch (e) {
      setError(errMsg(e, '导入失败'))
    } finally {
      setBusy(false)
    }
  }

  if (loading) return <Hint text="正在拉取上游知识库…" />

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      {error && <ErrorBar text={error} />}
      {note && <div style={{ fontSize: 12.5, color: 'var(--ok)' }}>{note}</div>}
      {datasets.length === 0 ? (
        <Hint text="上游没有可导入的知识库。" />
      ) : (
        <>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <span style={{ flex: 1, fontSize: 12.5, color: 'var(--ink-400)' }}>
              已选 {selected.size} / {datasets.length - imported.size} 个
            </span>
            <Btn
              variant="quiet"
              size="sm"
              onClick={() => setSelected(new Set(datasets.filter((d) => !imported.has(d.id)).map((d) => d.id)))}
            >
              全选
            </Btn>
            <Btn variant="quiet" size="sm" onClick={() => setSelected(new Set())}>清空</Btn>
          </div>
          <div style={{ maxHeight: 300, overflowY: 'auto', border: '1px solid var(--line-2)', borderRadius: 11, padding: 4 }}>
            {datasets.map((d) => (
              <Checkbox
                key={d.id}
                checked={selected.has(d.id) || imported.has(d.id)}
                disabled={imported.has(d.id)}
                onChange={() => toggle(d.id)}
                label={
                  <span style={{ display: 'flex', alignItems: 'center', gap: 7 }}>
                    <span style={{ flex: 1, minWidth: 0, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                      {d.name}
                    </span>
                    <span className="mono" style={{ fontSize: 10.5, color: 'var(--ink-400)', flex: 'none' }}>
                      {d.document_count} 文档
                    </span>
                    {imported.has(d.id) && <Badge tone="ok">已导入</Badge>}
                  </span>
                }
              />
            ))}
          </div>
          <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
            <Btn variant="primary" onClick={() => void submit()}>
              <Icon.Download size={15} />
              {busy ? '导入中…' : `导入所选（${selected.size}）`}
            </Btn>
          </div>
        </>
      )}
    </div>
  )
}
