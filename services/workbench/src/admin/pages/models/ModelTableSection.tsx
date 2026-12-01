// ModelTableSection.tsx — Embedding / Rerank 两类模型的共用列表与编辑弹窗。
//
// 这两类在后端是同一个形状：一行一个模型，各自带 name / model / base_url / api_key /
// is_active / skip_ssl_verify，CRUD 与「测试连接」接口一一对应。唯一的差别是 embedding
// 多一个 dimension（rerank 输出打分不是向量，没有维度可言），由 `showDimension` 开关。
//
// 对话模型不走这里：它在后端是 provider 级的（一行一个供应商 + allowed_models 列表 +
// 系统默认模型），交互形态差得远，硬套同一个组件只会两边都别扭。
import { useState } from 'react'
import { Loader2, Trash2, Pencil, Zap, Check, X, type LucideIcon } from 'lucide-react'
import { Btn, Modal } from '@/agentos/primitives'
import {
  Input, FormField, Checkbox, ConfirmDialog, Table, EmptyState, Badge, toast,
  type TableColumn,
} from '../../ui'
import type { Envelope } from '@/lib/api'
import { BUILTIN_MODEL_PREFIX, type EmbeddingModelPayload } from '../../api'

/** 两类模型的公共字段。embedding 的 dimension 是可选的额外项。 */
export interface ModelRow {
  id: string
  name: string
  model: string
  base_url?: string | null
  api_key_masked: string
  is_active: boolean
  skip_ssl_verify: boolean
  dimension?: number | null
}

export interface ModelTestResult {
  ok: boolean
  message: string
  dimension?: number | null
}

/**
 * 一类模型的接口集合。两类的形状相同，所以能共用这一个组件。
 *
 * 用 `Envelope`（而不是自己写 `{ data?: ... }`）让 embeddingModelApi / rerankModelApi
 * 直接结构兼容 —— 它们各自的行类型都能赋给 ModelRow，不必在调用处写类型断言。
 */
export interface ModelApi {
  list: () => Promise<Envelope<ModelRow[]>>
  create: (payload: EmbeddingModelPayload) => Promise<unknown>
  update: (id: string, payload: EmbeddingModelPayload) => Promise<unknown>
  delete: (id: string) => Promise<unknown>
  test: (payload: {
    model: string
    base_url?: string | null
    api_key?: string
    model_id?: string
    skip_ssl_verify?: boolean
  }) => Promise<Envelope<ModelTestResult>>
}

export interface ModelTableSectionProps {
  title: string
  description: string
  icon: LucideIcon
  api: ModelApi
  rows: ModelRow[]
  /** 改完通知容器重新拉数据 —— 列表由容器持有，几类模型共享一次加载。 */
  onChanged: () => void | Promise<void>
  /** 弹窗开关由容器控制，好让「添加模型」那个统一入口能按类型直接拉起对应表单。 */
  dialogOpen: boolean
  onDialogOpenChange: (open: boolean) => void
  showDimension?: boolean
  /** 删除确认里那句「删了会怎样」。两类的后果不同，由调用方给。 */
  deleteConsequence: string
  emptyDescription: string
  modelPlaceholder: string
  namePlaceholder: string
}

const EMPTY_FORM = {
  name: '',
  model: '',
  api_key: '',
  base_url: '',
  dimension: '',
  is_active: true,
  skip_ssl_verify: false,
}

export function ModelTableSection({
  title,
  description,
  icon: Icon,
  api,
  rows,
  onChanged,
  dialogOpen,
  onDialogOpenChange,
  showDimension = false,
  deleteConsequence,
  emptyDescription,
  modelPlaceholder,
  namePlaceholder,
}: ModelTableSectionProps) {
  const [editing, setEditing] = useState<ModelRow | null>(null)
  const [form, setForm] = useState({ ...EMPTY_FORM })
  const [saving, setSaving] = useState(false)
  const [testing, setTesting] = useState(false)
  const [testResult, setTestResult] = useState<{ ok: boolean; message: string } | null>(null)
  const [confirmDelete, setConfirmDelete] = useState<ModelRow | null>(null)

  function openCreate() {
    setEditing(null)
    setForm({ ...EMPTY_FORM })
    setTestResult(null)
    onDialogOpenChange(true)
  }

  function openEdit(row: ModelRow) {
    setEditing(row)
    setForm({
      name: row.name,
      model: row.model,
      // 已存的 Key 不回显，留空即不修改
      api_key: '',
      base_url: row.base_url || '',
      dimension: row.dimension != null ? String(row.dimension) : '',
      is_active: row.is_active,
      skip_ssl_verify: row.skip_ssl_verify,
    })
    setTestResult(null)
    onDialogOpenChange(true)
  }

  function validate(): string {
    if (!form.name.trim()) return '请填写显示名称'
    if (!form.model.trim()) return '请填写模型名'
    if (form.model.trim().startsWith(BUILTIN_MODEL_PREFIX)) {
      return `以「${BUILTIN_MODEL_PREFIX}」开头的名字保留给平台自带的模型，请换一个`
    }
    if (!editing && !form.api_key.trim()) return '请填写 API Key'
    if (showDimension && form.dimension.trim() && !/^\d+$/.test(form.dimension.trim())) {
      return '维度需要是正整数'
    }
    return ''
  }

  async function handleSave() {
    const err = validate()
    if (err) { toast.error(err); return }

    setSaving(true)
    try {
      const payload: EmbeddingModelPayload = {
        name: form.name.trim(),
        model: form.model.trim(),
        base_url: form.base_url.trim() || null,
        skip_ssl_verify: form.skip_ssl_verify,
      }
      if (showDimension) {
        payload.dimension = form.dimension.trim() ? Number(form.dimension.trim()) : null
      }
      // api_key 留空表示不修改，后端据此保留已存密钥；新建时上面已校验过非空
      if (form.api_key.trim()) payload.api_key = form.api_key.trim()

      if (editing) {
        payload.is_active = form.is_active
        await api.update(editing.id, payload)
        toast.success('已保存')
      } else {
        await api.create(payload)
        toast.success('已添加')
      }
      onDialogOpenChange(false)
      await onChanged()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '保存失败')
    } finally {
      setSaving(false)
    }
  }

  async function handleTest() {
    if (!form.model.trim()) { toast.error('请先填写模型名'); return }
    setTesting(true)
    setTestResult(null)
    try {
      const res = await api.test({
        model: form.model.trim(),
        base_url: form.base_url.trim() || null,
        api_key: form.api_key.trim() || undefined,
        model_id: editing?.id,
        skip_ssl_verify: form.skip_ssl_verify,
      })
      const data = res.data
      if (!data) { setTestResult({ ok: false, message: '未收到测试结果' }); return }
      setTestResult({
        ok: data.ok,
        // 维度是这里最有用的一条信息：填错维度会让入库向量与检索对不上
        message: data.ok && data.dimension
          ? `${data.message}，返回 ${data.dimension} 维`
          : data.message,
      })
      // 端点自报的维度直接回填，省得人去翻文档
      if (showDimension && data.ok && data.dimension && !form.dimension.trim()) {
        setForm(prev => ({ ...prev, dimension: String(data.dimension) }))
      }
    } catch (e) {
      setTestResult({ ok: false, message: e instanceof Error ? e.message : '测试失败' })
    } finally {
      setTesting(false)
    }
  }

  async function handleDelete() {
    if (!confirmDelete) return
    try {
      await api.delete(confirmDelete.id)
      toast.success('已删除')
      setConfirmDelete(null)
      await onChanged()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '删除失败')
    }
  }

  const columns: TableColumn<ModelRow>[] = [
    {
      key: 'name',
      title: '名称',
      render: (m) => (
        <div style={{ minWidth: 0 }}>
          <div style={{ fontSize: 13.5, color: 'var(--ink-900)', fontWeight: 500 }}>{m.name}</div>
          <div style={{ fontSize: 11.5, color: 'var(--ink-400)', marginTop: 1 }}>{m.model}</div>
        </div>
      ),
    },
    {
      key: 'base_url',
      title: 'Base URL',
      render: (m) => (
        <span style={{ fontSize: 12.5, color: 'var(--ink-500)', wordBreak: 'break-all' }}>
          {m.base_url || 'https://api.openai.com'}
        </span>
      ),
    },
    ...(showDimension ? [{
      key: 'dimension',
      title: '维度',
      width: 80,
      render: (m: ModelRow) => (
        <span style={{ fontSize: 12.5, color: m.dimension ? 'var(--ink-600)' : 'var(--ink-400)' }}>
          {m.dimension ?? '自动'}
        </span>
      ),
    }] : []),
    {
      key: 'status',
      title: '状态',
      width: 84,
      render: (m) => (
        <Badge tone={m.is_active ? 'ok' : 'default'}>
          {m.is_active ? '启用' : '停用'}
        </Badge>
      ),
    },
    {
      key: 'actions',
      title: '',
      width: 96,
      align: 'right',
      render: (m) => (
        <div style={{ display: 'flex', gap: 4, justifyContent: 'flex-end' }}>
          <Btn variant="ghost" size="sm" onClick={() => openEdit(m)} title="编辑">
            <Pencil size={14} />
          </Btn>
          <Btn variant="ghost" size="sm" onClick={() => setConfirmDelete(m)} title="删除">
            <Trash2 size={14} />
          </Btn>
        </div>
      ),
    },
  ]

  return (
    <section style={{ marginBottom: 28 }}>
      <div style={{ display: 'flex', alignItems: 'flex-start', gap: 10, marginBottom: 10 }}>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 7 }}>
            <Icon size={15} style={{ color: 'var(--ink-600)', flex: 'none' }} />
            <span style={{ fontSize: 14, fontWeight: 600, color: 'var(--ink-900)' }}>{title}</span>
          </div>
          <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 3, lineHeight: 1.65 }}>
            {description}
          </div>
        </div>
        <Btn variant="ghost" size="sm" onClick={openCreate}>添加</Btn>
      </div>

      <Table
        columns={columns}
        data={rows}
        rowKey={(m) => m.id}
        emptyState={
          <EmptyState
            icon={Icon}
            title={`还没有配置${title}`}
            description={emptyDescription}
            action={<Btn variant="primary" size="sm" onClick={openCreate}>添加</Btn>}
          />
        }
      />

      <Modal open={dialogOpen} onClose={() => onDialogOpenChange(false)} width={520}>
        <div style={{ padding: 24 }}>
          <div style={{ fontSize: 15.5, fontWeight: 600, color: 'var(--ink-900)', marginBottom: 4 }}>
            {editing ? `编辑${title}` : `添加${title}`}
          </div>
          <div style={{ fontSize: 12, color: 'var(--ink-400)', marginBottom: 20 }}>
            OpenAI 兼容端点。Xinference、Ollama、vLLM 这类自托管服务都说这套协议。
          </div>

          <div style={{ display: 'flex', flexDirection: 'column' }}>
            <FormField label="显示名称" description="选择模型时显示的名字">
              <Input
                value={form.name}
                onChange={v => setForm(p => ({ ...p, name: v }))}
                placeholder={namePlaceholder}
              />
            </FormField>

            <FormField label="模型名" description="发给端点的 model 参数，要与服务端一致">
              <Input
                value={form.model}
                onChange={v => { setForm(p => ({ ...p, model: v })); setTestResult(null) }}
                placeholder={modelPlaceholder}
              />
            </FormField>

            <FormField
              label="Base URL"
              description="留空则用 https://api.openai.com。已含 /v1 时不会重复追加"
            >
              <Input
                value={form.base_url}
                onChange={v => { setForm(p => ({ ...p, base_url: v })); setTestResult(null) }}
                placeholder="http://10.0.0.8:9997/v1"
              />
            </FormField>

            <FormField
              label="API Key"
              description={editing
                ? '留空则不修改已保存的密钥'
                : '自托管服务通常随便填一个非空值即可'}
            >
              <Input
                type="password"
                value={form.api_key}
                onChange={v => { setForm(p => ({ ...p, api_key: v })); setTestResult(null) }}
                placeholder={editing ? '••••••••' : 'sk-...'}
              />
            </FormField>

            {showDimension && (
              <FormField
                label="维度"
                description="留空则按端点实际返回的向量长度记录。填错会让入库与检索对不上"
              >
                <Input
                  value={form.dimension}
                  onChange={v => setForm(p => ({ ...p, dimension: v }))}
                  placeholder="1024"
                />
              </FormField>
            )}

            <Checkbox
              checked={form.skip_ssl_verify}
              onChange={v => setForm(p => ({ ...p, skip_ssl_verify: v }))}
              label="跳过 SSL 证书校验（内网自签证书时勾选）"
            />

            {editing && (
              <div style={{ marginTop: 10 }}>
                <Checkbox
                  checked={form.is_active}
                  onChange={v => setForm(p => ({ ...p, is_active: v }))}
                  label="启用（停用后不再出现在可选列表里）"
                />
              </div>
            )}

            {testResult && (
              <div style={{
                marginTop: 14, padding: '9px 12px', borderRadius: 8, fontSize: 12.5,
                display: 'flex', alignItems: 'flex-start', gap: 7, lineHeight: 1.6,
                background: testResult.ok ? 'var(--ok-bg)' : 'var(--danger-bg)',
                color: testResult.ok ? 'var(--ok)' : 'var(--danger)',
              }}>
                {testResult.ok ? <Check size={14} style={{ flexShrink: 0, marginTop: 2 }} />
                  : <X size={14} style={{ flexShrink: 0, marginTop: 2 }} />}
                <span style={{ minWidth: 0, wordBreak: 'break-word' }}>{testResult.message}</span>
              </div>
            )}
          </div>

          <div style={{ display: 'flex', gap: 8, marginTop: 22, justifyContent: 'flex-end' }}>
            <Btn variant="ghost" size="sm" onClick={() => void handleTest()} disabled={testing || saving}>
              {testing
                ? <Loader2 size={14} style={{ marginRight: 5, animation: 'ncb-spin .9s linear infinite' }} />
                : <Zap size={14} style={{ marginRight: 5 }} />}
              测试连接
            </Btn>
            <Btn variant="ghost" size="sm" onClick={() => onDialogOpenChange(false)} disabled={saving}>
              取消
            </Btn>
            <Btn variant="primary" size="sm" onClick={() => void handleSave()} disabled={saving}>
              {saving && <Loader2 size={14} style={{ marginRight: 5, animation: 'ncb-spin .9s linear infinite' }} />}
              保存
            </Btn>
          </div>
        </div>
      </Modal>

      <ConfirmDialog
        open={confirmDelete !== null}
        title={`删除${title}`}
        message={
          <>
            确定删除「{confirmDelete?.name}」？
            <br />
            {deleteConsequence}
          </>
        }
        confirmLabel="删除"
        danger
        onConfirm={() => void handleDelete()}
        onCancel={() => setConfirmDelete(null)}
      />
    </section>
  )
}
