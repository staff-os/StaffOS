// EnvironmentsPage.tsx — 托管环境管理页面
// 对标 Managed Agents 的 environments：创建、编辑、归档、删除沙箱规格声明。
//
// 这一页最该被读的是「实际强制范围」那一列：networking 声明里只有 IP / CIDR
// 形态能落进 NetworkPolicy，域名形态收下了但不生效。把它摆在列表上而不是藏进
// 详情，是因为一个以为自己收窄了、实际全放行的环境比没配还危险。
// 字段语义与边界见后端 app/schemas/environment.py。
import { useState, useEffect } from 'react'
import {
  Boxes, Plus, RefreshCw, Loader2, Archive, Trash2, Pencil, ShieldAlert, ShieldCheck, X,
} from 'lucide-react'
import { Btn, Modal } from '@/agentos/primitives'
import { PageHeader, PageContainer, LoadingState, formatDateTime } from '../ui/pageUtils'
import {
  Card, Table, EmptyState, Badge, Input, Textarea, FormField, ConfirmDialog, toast,
  type TableColumn,
} from '../ui'
import { environmentApi, type EnvironmentInfo } from '../api'

const MONO: React.CSSProperties = { fontSize: 12, fontFamily: 'var(--font-mono)' }

/** 新建对话框的初始 config。默认就是官方的默认：cloud + unrestricted。 */
const DEFAULT_CONFIG = `{
  "type": "cloud",
  "compute": {
    "provider": "k8s",
    "spec_key": "medium",
    "storage_gi": 40,
    "isolation": "isolated"
  },
  "networking": {
    "type": "unrestricted"
  }
}`

interface EditorState {
  /** 空 = 新建 */
  id: string | null
  name: string
  description: string
  configText: string
}

const EMPTY_EDITOR: EditorState = {
  id: null, name: '', description: '', configText: DEFAULT_CONFIG,
}

export function EnvironmentsPage() {
  const [loading, setLoading] = useState(false)
  const [items, setItems] = useState<EnvironmentInfo[]>([])
  const [includeArchived, setIncludeArchived] = useState(false)

  const [editor, setEditor] = useState<EditorState | null>(null)
  const [saving, setSaving] = useState(false)
  const [configError, setConfigError] = useState<string | null>(null)

  const [confirmArchive, setConfirmArchive] = useState<EnvironmentInfo | null>(null)
  const [confirmDelete, setConfirmDelete] = useState<EnvironmentInfo | null>(null)

  async function load() {
    setLoading(true)
    try {
      const res = await environmentApi.list(includeArchived)
      setItems(res.data ?? [])
    } catch (e) {
      console.error('Failed to fetch environments', e)
      setItems([])
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    load()
  }, [includeArchived])

  function openCreate() {
    setConfigError(null)
    setEditor({ ...EMPTY_EDITOR })
  }

  function openEdit(env: EnvironmentInfo) {
    setConfigError(null)
    setEditor({
      id: env.id,
      name: env.name,
      description: env.description ?? '',
      configText: JSON.stringify(env.config, null, 2),
    })
  }

  async function handleSave() {
    if (!editor || !editor.name.trim()) return
    let config: Record<string, unknown>
    try {
      config = JSON.parse(editor.configText)
    } catch {
      // JSON 语法错在本地就拦下，不必往返一次服务端。
      // 字段级校验（allowed_hosts 形态、packages 与 allow_package_managers 的联动）
      // 仍由后端负责——那是对外承诺的一部分，前端复制一份迟早分叉。
      setConfigError('config 不是合法的 JSON')
      return
    }
    setConfigError(null)
    setSaving(true)
    try {
      const body = {
        name: editor.name.trim(),
        description: editor.description.trim() || null,
        config,
      }
      if (editor.id) {
        await environmentApi.update(editor.id, body)
        toast.success('环境已更新')
      } else {
        await environmentApi.create(body)
        toast.success('环境已创建')
      }
      setEditor(null)
      load()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '保存失败')
    } finally {
      setSaving(false)
    }
  }

  async function handleArchive(env: EnvironmentInfo) {
    try {
      await environmentApi.archive(env.id)
      toast.success(`已归档 ${env.name}`)
      load()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '归档失败')
    } finally {
      setConfirmArchive(null)
    }
  }

  async function handleDelete(env: EnvironmentInfo) {
    try {
      await environmentApi.remove(env.id)
      toast.success(`已删除 ${env.name}`)
      load()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '删除失败')
    } finally {
      setConfirmDelete(null)
    }
  }

  const columns: TableColumn<EnvironmentInfo>[] = [
    {
      key: 'name', title: '名称', width: 200, render: (e) => (
        <div>
          <div style={{ fontSize: 13, fontWeight: 500 }}>{e.name}</div>
          {e.description && (
            <div style={{ fontSize: 12, color: 'var(--ink-500)', marginTop: 2 }}>{e.description}</div>
          )}
        </div>
      ),
    },
    {
      key: 'type', title: '类型', width: 110, render: (e) => (
        <Badge>{String(e.config?.type) === 'self_hosted' ? '自托管' : '平台托管'}</Badge>
      ),
    },
    {
      key: 'enforcement', title: '出口策略实际强制范围', render: (e) => {
        const enf = e.networking_enforcement
        if (!enf) return <span style={{ fontSize: 12, color: 'var(--ink-400)' }}>配置无法解析</span>
        if (enf.mode === 'unrestricted') {
          return <span style={{ fontSize: 12, color: 'var(--ink-500)' }}>不限制（受平台内网黑名单约束）</span>
        }
        return (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            {enf.enforced_cidrs.length > 0 && (
              <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                <ShieldCheck size={13} style={{ color: 'var(--ink-600)', flexShrink: 0 }} />
                {enf.enforced_cidrs.map((c) => <code key={c} style={MONO}>{c}</code>)}
              </div>
            )}
            {enf.unenforced_hosts.length > 0 && (
              <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                <ShieldAlert size={13} style={{ color: 'var(--warn, #b45309)', flexShrink: 0 }} />
                <span style={{ fontSize: 12, color: 'var(--warn, #b45309)' }}>未生效：</span>
                {enf.unenforced_hosts.map((h) => <code key={h} style={MONO}>{h}</code>)}
              </div>
            )}
            {enf.note && (
              <div style={{ fontSize: 11, color: 'var(--ink-400)' }}>{enf.note}</div>
            )}
          </div>
        )
      },
    },
    {
      key: 'packages', title: '预装包', width: 150, render: (e) => (
        e.packages_manifest.length === 0
          ? <span style={{ fontSize: 12, color: 'var(--ink-400)' }}>无</span>
          : (
            <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
              {e.packages_manifest.map((m) => (
                <Badge key={m.manager}>{m.manager} · {m.packages.length}</Badge>
              ))}
            </div>
          )
      ),
    },
    {
      key: 'refs', title: '引用', width: 80,
      render: (e) => <span style={{ fontSize: 13 }}>{e.instance_count}</span>,
    },
    {
      key: 'status', title: '状态', width: 100,
      render: (e) => <Badge>{e.status === 'archived' ? '已归档' : '启用中'}</Badge>,
    },
    {
      key: 'created_at', title: '创建时间', width: 150,
      render: (e) => <span style={{ fontSize: 12, color: 'var(--ink-500)' }}>{formatDateTime(e.created_at)}</span>,
    },
    {
      key: 'actions', title: '操作', width: 170, render: (e) => (
        <div style={{ display: 'flex', gap: 4 }}>
          <Btn variant="ghost" size="sm" onClick={() => openEdit(e)} disabled={e.status === 'archived'}>
            <Pencil size={14} />编辑
          </Btn>
          <Btn
            variant="ghost" size="sm"
            onClick={() => setConfirmArchive(e)}
            disabled={e.status === 'archived'}
          >
            <Archive size={14} />归档
          </Btn>
          <Btn
            variant="ghost" size="sm"
            onClick={() => setConfirmDelete(e)}
            disabled={e.instance_count > 0}
          >
            <Trash2 size={14} />
          </Btn>
        </div>
      ),
    },
  ]

  return (
    <PageContainer>
      <PageHeader
        icon={<Boxes size={20} style={{ color: 'var(--ink-600)' }} />}
        title="托管环境"
        description="智能体跑在什么沙箱规格与网络策略下。一份环境可被多个智能体复用"
        actions={
          <div style={{ display: 'flex', gap: 8 }}>
            <Btn variant="ghost" size="md" onClick={() => setIncludeArchived((v) => !v)}>
              {includeArchived ? '隐藏已归档' : '显示已归档'}
            </Btn>
            <Btn variant="ghost" size="md" onClick={load} disabled={loading}>
              {loading ? <Loader2 size={16} style={{ animation: 'ncb-spin .9s linear infinite' }} /> : <RefreshCw size={16} />}
              刷新
            </Btn>
            <Btn variant="primary" size="md" onClick={openCreate}>
              <Plus size={16} />新建环境
            </Btn>
          </div>
        }
      />

      {loading ? (
        <LoadingState />
      ) : (
        <Card>
          {items.length === 0 ? (
            <EmptyState
              icon={Boxes}
              title="暂无托管环境"
              description="没有环境时，智能体的规格与出口策略沿用全局配置"
              action={<Btn variant="primary" size="md" onClick={openCreate}><Plus size={16} />新建环境</Btn>}
            />
          ) : (
            <Table columns={columns} data={items} rowKey={(e) => e.id} />
          )}
        </Card>
      )}

      {editor && (
        <Modal open onClose={() => setEditor(null)} width={640}>
          <div style={{ padding: 24 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 20 }}>
              <span style={{ fontSize: 16, fontWeight: 600 }}>
                {editor.id ? '编辑托管环境' : '新建托管环境'}
              </span>
              <button
                onClick={() => setEditor(null)}
                style={{ border: 'none', background: 'transparent', cursor: 'pointer', color: 'var(--ink-400)' }}
              >
                <X size={18} />
              </button>
            </div>

            <FormField label="名称" required>
              <Input
                value={editor.name}
                placeholder="例如 python-dev"
                onChange={(v) => setEditor({ ...editor, name: v })}
              />
            </FormField>

            <FormField label="描述">
              <Input
                value={editor.description}
                placeholder="可选"
                onChange={(v) => setEditor({ ...editor, description: v })}
              />
            </FormField>

            <FormField
              label="config"
              error={configError ?? undefined}
              description="networking 的 allowed_hosts 只有 IP / CIDR 形态会落进 NetworkPolicy；域名形态会被收下但不生效，保存后在列表里可以看到实际强制范围。"
            >
              <Textarea
                rows={16}
                style={MONO}
                value={editor.configText}
                onChange={(v) => setEditor({ ...editor, configText: v })}
              />
            </FormField>

            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <Btn variant="ghost" size="md" onClick={() => setEditor(null)}>取消</Btn>
              <Btn variant="primary" size="md" onClick={handleSave} disabled={saving || !editor.name.trim()}>
                {saving && <Loader2 size={16} style={{ animation: 'ncb-spin .9s linear infinite' }} />}
                保存
              </Btn>
            </div>
          </div>
        </Modal>
      )}

      {confirmArchive && (
        <ConfirmDialog
          open
          title="归档托管环境"
          message={`归档后 ${confirmArchive.name} 变为只读：已在用的智能体继续运行，但不能再编辑，也不能挂给新的智能体。归档不可撤销。`}
          onConfirm={() => handleArchive(confirmArchive)}
          onCancel={() => setConfirmArchive(null)}
        />
      )}

      {confirmDelete && (
        <ConfirmDialog
          open
          danger
          title="删除托管环境"
          message={`确定删除 ${confirmDelete.name}？仍被智能体或会话引用时无法删除，请改用归档。`}
          onConfirm={() => handleDelete(confirmDelete)}
          onCancel={() => setConfirmDelete(null)}
        />
      )}
    </PageContainer>
  )
}
