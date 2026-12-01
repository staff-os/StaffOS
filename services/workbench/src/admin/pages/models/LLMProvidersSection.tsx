// LLMProvidersSection.tsx — 对话模型（供应商 + 可选模型）的配置分区。
//
// 它是「模型服务」页（ModelsPage.tsx）里的一块，与 Embedding、Rerank
// 并列。没有并进那两类共用的 ModelTableSection：对话模型在后端是 **provider 级** 的
// —— 一行一个供应商，带 allowed_models 列表和系统默认模型 —— 交互形态与「一行一个
// 模型」差得远，硬套同一个组件只会两边都别扭。
//
// 配置各供应商的 API Key / Base URL，限定成员可选用的模型（allowed_models），
// 并指定组织默认模型（is_default + default_model）。
// 默认模型在三处生效：新建智能体预置、工作台模型下拉默认选中、平台内部推理兜底。
// provider 清单与工作台共用 @/agentos/newAgent/llmProviders，避免两处 slug 漂移。
import { useState, useEffect, useMemo, useRef } from 'react'
import { Boxes, Loader2, Plus, RefreshCw, Trash2, Zap, ChevronRight, Check, Star } from 'lucide-react'
import { Btn, Modal } from '@/agentos/primitives'
import { Input, FormField, Checkbox, ConfirmDialog, Select, toast } from '../../ui'
import { LoadingState } from '../../ui/pageUtils'
import { llmKeyApi, type ModelProviderConfig, type ModelProviderPayload } from '../../api'
import { api } from '@/lib/api'
import { ProviderIcon } from '@/agentos/newAgent/providerIcons'
import {
  PROVIDERS, PROVIDER_LABELS, PROVIDER_BRAND, PROVIDER_DEFAULT_URLS,
  ALL_KNOWN_PROVIDERS, isCodexProvider, stripProtocol, type ModelItem,
} from '@/agentos/newAgent/llmProviders'

// Codex 仅支持个人配置，后端 create/update 会直接拒绝，不在系统配置页展示。
const ORG_PROVIDERS = PROVIDERS.filter((p) => !isCodexProvider(p))

const API_TYPES = [
  { value: 'openai-completions', label: 'OpenAI Completions' },
  { value: 'anthropic-messages', label: 'Anthropic Messages' },
] as const

export function LLMProvidersSection({ addSignal = 0 }: { addSignal?: number }) {
  const [loading, setLoading] = useState(true)
  const [providers, setProviders] = useState<ModelProviderConfig[]>([])

  const [showDialog, setShowDialog] = useState(false)
  const [dialogProvider, setDialogProvider] = useState('')
  const [editing, setEditing] = useState<ModelProviderConfig | null>(null)
  const [saving, setSaving] = useState(false)

  const [form, setForm] = useState({
    api_key: '',
    base_url: '',
    is_active: true,
    allowed_models: [] as string[],
  })

  // 自定义供应商：内置清单之外的自建 / 私有部署模型服务。
  // 这个入口原先长在智能体那边（成员自己加 + 个人 Key），随个人 Key 一起收到管理端 ——
  // 凭据统一由团队维护，成员只挑供应商和模型。见 docs/统一宿主承载全部智能体方案.md §2.3。
  const [customMode, setCustomMode] = useState(false)
  const [customSlug, setCustomSlug] = useState('')
  const [customLabel, setCustomLabel] = useState('')
  const [customApiType, setCustomApiType] = useState<string>(API_TYPES[0].value)
  const [customErr, setCustomErr] = useState('')

  const [catalog, setCatalog] = useState<{ loading: boolean; models: ModelItem[]; error: string }>({ loading: false, models: [], error: '' })
  const [testing, setTesting] = useState(false)
  const [testResult, setTestResult] = useState<{ ok: boolean; message: string } | null>(null)

  const [confirmDelete, setConfirmDelete] = useState<ModelProviderConfig | null>(null)
  const [savingDefault, setSavingDefault] = useState(false)

  useEffect(() => {
    fetchProviders()
  }, [])

  // 「添加模型 → 对话模型」把人送到这里。不直接弹表单：对话模型得先挑供应商，
  // 弹一个空表单让人填 provider slug 反而更绕。
  const sectionRef = useRef<HTMLElement>(null)
  useEffect(() => {
    if (addSignal > 0) {
      sectionRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    }
  }, [addSignal])

  async function fetchProviders() {
    setLoading(true)
    try {
      const res = await llmKeyApi.list()
      setProviders(res.data ?? [])
    } catch (e) {
      console.error('Failed to fetch LLM providers', e)
    } finally {
      setLoading(false)
    }
  }

  function openCustom() {
    setTestResult(null)
    setCatalog({ loading: false, models: [], error: '' })
    setCustomMode(true)
    setCustomSlug(''); setCustomLabel(''); setCustomApiType(API_TYPES[0].value); setCustomErr('')
    setDialogProvider('')
    setEditing(null)
    setForm({ api_key: '', base_url: '', is_active: true, allowed_models: [] })
    setShowDialog(true)
  }

  function openConfigure(providerName: string, existing?: ModelProviderConfig) {
    setTestResult(null)
    setCatalog({ loading: false, models: [], error: '' })
    setCustomMode(false)
    setCustomErr('')
    setDialogProvider(providerName)
    setEditing(existing ?? null)
    setForm({
      api_key: '',
      base_url: existing?.base_url || '',
      is_active: existing?.is_active ?? true,
      allowed_models: existing?.allowed_models ?? [],
    })
    setShowDialog(true)
    // 已配置的供应商直接把目录拉出来：否则弹窗打开是一片空白，
    // 已保存的勾选看不见，容易被误判成「没保存上」。
    // api_key 显式传空：已存的 Key 由后端按 org_id 解析，不能带上一次弹窗的残留值。
    if (existing) void loadModels(providerName, existing.base_url || '', '')
  }

  async function handleSave() {
    let provider = dialogProvider
    if (customMode) {
      provider = customSlug.trim()
      if (!/^[a-z][a-z0-9-]*[a-z0-9]$/.test(provider) || provider.length < 2 || provider.length > 32) {
        setCustomErr('标识需为 2-32 位小写字母 / 数字 / 连字符，且以字母开头')
        return
      }
      if (ALL_KNOWN_PROVIDERS.has(provider) || providers.some(p => p.provider === provider)) {
        setCustomErr('该标识已存在')
        return
      }
      if (!form.base_url.trim()) {
        setCustomErr('自定义供应商必须填写 Base URL')
        return
      }
      setCustomErr('')
    }
    setSaving(true)
    try {
      if (customMode) {
        const created = await llmKeyApi.create({
          provider,
          label: customLabel.trim() || null,
          api_key: form.api_key,
          base_url: form.base_url,
          api_type: customApiType,
        })
        if (form.allowed_models.length > 0 && created.data?.id) {
          await llmKeyApi.update(created.data.id, { allowed_models: form.allowed_models })
        }
        toast.success('自定义供应商已添加')
      } else if (editing) {
        const payload: ModelProviderPayload = {
          is_active: form.is_active,
          base_url: form.base_url || null,
          allowed_models: form.allowed_models.length > 0 ? form.allowed_models : null,
        }
        if (form.api_key) payload.api_key = form.api_key
        await llmKeyApi.update(editing.id, payload)
        toast.success('配置已更新')
      } else {
        const created = await llmKeyApi.create({
          provider: dialogProvider,
          api_key: form.api_key,
          base_url: form.base_url || undefined,
        })
        // allowed_models 只在 PATCH 上开放，新建后补一次。
        if (form.allowed_models.length > 0 && created.data?.id) {
          await llmKeyApi.update(created.data.id, { allowed_models: form.allowed_models })
        }
        toast.success('配置已创建')
      }
      setShowDialog(false)
      await fetchProviders()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '保存失败')
    } finally {
      setSaving(false)
    }
  }

  async function handleDelete() {
    if (!confirmDelete) return
    try {
      await llmKeyApi.delete(confirmDelete.id)
      toast.success('配置已删除')
      setConfirmDelete(null)
      await fetchProviders()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '删除失败')
    }
  }

  async function handleTest() {
    setTesting(true)
    setTestResult(null)
    try {
      const payload: Record<string, unknown> = {
        provider: customMode ? customSlug.trim() : dialogProvider,
        base_url: form.base_url || undefined,
      }
      // 自定义供应商还没落库，后端不认这个 slug，得把协议一并带上
      if (customMode) payload.api_type = customApiType
      // 不传 api_key 时后端回落到已保存的系统 Key
      if (form.api_key) payload.api_key = form.api_key

      const res = await api.post<{ ok: boolean; message: string }>('/llm/test-connection', payload)
      setTestResult({ ok: res.data.ok, message: res.data.message })
    } catch (e) {
      setTestResult({ ok: false, message: e instanceof Error ? e.message : '连接失败' })
    } finally {
      setTesting(false)
    }
  }

  /** 拉该供应商的模型目录，供勾选白名单。未保存的新 Key 用表单里的值试。
   *  openConfigure 会在 setState 生效前调用，所以 provider / baseUrl 支持显式传入。 */
  async function loadModels(
    provider = customMode ? customSlug.trim() : dialogProvider,
    baseUrl = form.base_url,
    apiKey = form.api_key,
  ) {
    if (!provider) { setCatalog({ loading: false, models: [], error: '请先填写供应商标识' }); return }
    setCatalog({ loading: true, models: [], error: '' })
    const qs = new URLSearchParams()
    if (apiKey) qs.set('api_key', apiKey)
    if (baseUrl) qs.set('base_url', baseUrl)
    // 自定义供应商尚未落库，后端从 slug 推不出协议
    if (customMode) qs.set('api_type', customApiType)
    try {
      const { data } = await api.get<{ models: ModelItem[] }>(`/llm/providers/${provider}/models?${qs.toString()}`)
      setCatalog({ loading: false, models: data?.models ?? [], error: '' })
    } catch (e) {
      setCatalog({ loading: false, models: [], error: e instanceof Error ? e.message : '获取模型失败' })
    }
  }

  function toggleAllowed(id: string) {
    setForm(prev => ({
      ...prev,
      allowed_models: prev.allowed_models.includes(id)
        ? prev.allowed_models.filter(m => m !== id)
        : [...prev.allowed_models, id],
    }))
  }

  // 内置清单 + 组织里已存在但不在清单内的自定义 provider
  // （含已下线的 minimax-anthropic，保证存量配置仍可见可删）。
  const extras = providers.filter(p => !ALL_KNOWN_PROVIDERS.has(p.provider)).map(p => p.provider)
  const visibleProviders = [...ORG_PROVIDERS, ...extras]
  const configuredCount = providers.length

  // 弹窗里要勾的模型 = 目录 ∪ 已保存的白名单。目录没加载或加载失败时，
  // 已保存的选择也必须看得见，否则会被误认为「没保存上」。
  const modelRows = useMemo<ModelItem[]>(() => {
    const known = new Set(catalog.models.map(m => m.id))
    const orphans = form.allowed_models.filter(id => !known.has(id)).map(id => ({ id, name: id }))
    return [...catalog.models, ...orphans]
  }, [catalog.models, form.allowed_models])

  // 默认模型候选：已启用供应商 × 其可选模型。没限定可选模型的供应商给不出候选，
  // 提示管理员先去该供应商勾模型。
  const defaultOptions = useMemo(
    () => providers
      .filter(p => p.is_active)
      .flatMap(p => (p.allowed_models ?? []).map(m => ({
        value: `${p.provider}::${m}`,
        label: `${PROVIDER_LABELS[p.provider] || p.provider} · ${m}`,
      }))),
    [providers],
  )
  const defaultProvider = providers.find(p => p.is_default && p.default_model)
  const defaultValue = defaultProvider ? `${defaultProvider.provider}::${defaultProvider.default_model}` : ''
  const unlimitedProviders = providers.filter(p => p.is_active && !p.allowed_models?.length)

  async function handleSetDefault(value: string) {
    if (!value) return
    const sep = value.indexOf('::')
    setSavingDefault(true)
    try {
      await llmKeyApi.setDefaultModel({
        provider: value.slice(0, sep),
        model: value.slice(sep + 2),
      })
      toast.success('已设为系统默认模型')
      await fetchProviders()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '设置失败')
    } finally {
      setSavingDefault(false)
    }
  }

  async function handleClearDefault() {
    setSavingDefault(true)
    try {
      await llmKeyApi.clearDefaultModel()
      toast.success('已清除系统默认模型')
      await fetchProviders()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '清除失败')
    } finally {
      setSavingDefault(false)
    }
  }

  if (loading) return <LoadingState />

  return (
    <section ref={sectionRef} style={{ marginBottom: 28 }}>
      <div style={{ marginBottom: 10 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 7 }}>
          <Boxes size={15} style={{ color: 'var(--ink-600)', flex: 'none' }} />
          <span style={{ fontSize: 14, fontWeight: 600, color: 'var(--ink-900)' }}>对话模型</span>
        </div>
        <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 3, lineHeight: 1.65 }}>
          AI 员工用来思考和回话的模型。按供应商配置，一份凭据下可勾选多个模型供成员选用。
        </div>
      </div>

      {configuredCount === 0 && (
        <div style={{
          marginBottom: 16, padding: '10px 14px', borderRadius: 10,
          background: 'var(--info-bg)', color: 'var(--info)', fontSize: 12.5,
        }}>
          尚未配置任何供应商。点击下方卡片添加 API Key，成员即可在智能体里选用团队 Key。
        </div>
      )}

      {/* ── 组织默认模型 ──
          成员不主动选模型时就用它：新建智能体会预置，工作台模型下拉默认选中，
          平台内部推理也优先走它。不设则回落到「第一个有模型的供应商」。 */}
      {configuredCount > 0 && (
        <div style={{
          marginBottom: 16, padding: '14px 16px', borderRadius: 12,
          border: '1px solid var(--line-2)', background: '#fff',
        }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 7, marginBottom: 3 }}>
            <Star size={14} style={{ color: 'var(--ink-600)' }} />
            <span style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-900)' }}>组织默认模型</span>
          </div>
          <div style={{ fontSize: 12, color: 'var(--ink-400)', marginBottom: 10 }}>
            成员新建智能体时自动预置，工作台模型下拉默认选中它。不设置则由系统挑第一个可用模型。
          </div>

          {defaultOptions.length === 0 ? (
            <div style={{ fontSize: 12.5, color: 'var(--ink-500)' }}>
              还没有可选模型。先打开下方任一供应商，在「可选模型」里勾几个，再回来设默认。
            </div>
          ) : (
            <>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <div style={{ flex: 1, minWidth: 0, maxWidth: 420 }}>
                  <Select
                    value={defaultValue}
                    onChange={v => void handleSetDefault(v)}
                    options={defaultOptions}
                    placeholder="选择一个模型作为组织默认"
                    disabled={savingDefault}
                  />
                </div>
                {savingDefault && <Loader2 size={15} style={{ animation: 'ncb-spin .9s linear infinite', color: 'var(--ink-400)' }} />}
                {defaultValue && !savingDefault && (
                  <Btn variant="ghost" size="sm" onClick={() => void handleClearDefault()}>清除</Btn>
                )}
              </div>
              {unlimitedProviders.length > 0 && (
                <div style={{ fontSize: 11.5, color: 'var(--ink-400)', marginTop: 8 }}>
                  {unlimitedProviders.map(p => PROVIDER_LABELS[p.provider] || p.provider).join('、')}
                  {' '}未限定可选模型，其模型不在上面的候选里；如需选用，先在该供应商里勾选模型。
                </div>
              )}
            </>
          )}
        </div>
      )}

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(268px, 1fr))', gap: 12 }}>
        {visibleProviders.map(providerName => {
          const configured = providers.find(p => p.provider === providerName)
          return (
            <ProviderCard
              key={providerName}
              provider={providerName}
              configured={configured}
              onClick={() => openConfigure(providerName, configured)}
              onDelete={configured ? () => setConfirmDelete(configured) : undefined}
            />
          )
        })}
        <button
          onClick={openCustom}
          style={{
            display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 7,
            minHeight: 68, padding: '13px 12px', borderRadius: 12,
            border: '1px dashed var(--line-2)', background: 'transparent',
            fontSize: 13, color: 'var(--ink-500)', cursor: 'pointer',
          }}
        >
          <Plus size={15} />
          自定义供应商
        </button>
      </div>
      <div style={{ fontSize: 11.5, color: 'var(--ink-400)', marginTop: 10, lineHeight: 1.7 }}>
        自建或私有部署的模型服务从这里接入。成员在智能体里只能选用这里配好的供应商，
        不再自行填写个人 Key —— 智能体共用一个容器，各人各填一份凭据会互相覆盖。
      </div>

      {/* 配置弹窗 */}
      <Modal open={showDialog} onClose={() => setShowDialog(false)} width={500}>
        <div style={{ padding: 24 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 11, marginBottom: 20 }}>
            <ProviderIcon provider={customMode ? (customSlug || 'custom') : dialogProvider} size={36} />
            <div style={{ flex: 1, minWidth: 0 }}>
              <div style={{ fontSize: 15.5, fontWeight: 600, color: 'var(--ink-900)' }}>
                {customMode
                  ? (customLabel.trim() || customSlug || '自定义供应商')
                  : (PROVIDER_LABELS[dialogProvider] || dialogProvider)}
              </div>
              <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 1 }}>
                {customMode ? '接入自建 / 私有部署的模型服务' : editing ? '编辑配置' : '添加配置'}
                {!customMode && PROVIDER_BRAND[dialogProvider] ? ` · ${PROVIDER_BRAND[dialogProvider].blurb}` : ''}
              </div>
            </div>
          </div>

          <div style={{ display: 'flex', flexDirection: 'column' }}>
            {customMode && (
              <>
                <FormField label="供应商标识" description="2-32 位小写字母 / 数字 / 连字符，落库后不可改，如 my-llm">
                  <Input value={customSlug} onChange={v => { setCustomSlug(v); setCustomErr('') }} placeholder="my-llm" />
                </FormField>
                <FormField label="显示名称" description="可选，成员看到的名字；留空则显示标识">
                  <Input value={customLabel} onChange={setCustomLabel} placeholder="内部大模型" />
                </FormField>
                <FormField label="接口协议" description="上游按哪套 API 说话，填错会一直报格式错误">
                  <Select
                    value={customApiType}
                    onChange={setCustomApiType}
                    options={API_TYPES.map(t => ({ value: t.value, label: t.label }))}
                  />
                </FormField>
              </>
            )}

            <FormField label="API Key" description={editing ? `已配置 ${editing.api_key_masked}，留空则保持不变` : undefined}>
              <Input
                value={form.api_key}
                onChange={v => setForm(prev => ({ ...prev, api_key: v }))}
                placeholder="sk-..."
                type="password"
              />
            </FormField>

            <FormField
              label="Base URL"
              description={customMode
                ? '必填，自定义供应商没有默认地址'
                : `可选，默认 ${stripProtocol(PROVIDER_DEFAULT_URLS[dialogProvider] || '') || '供应商官方地址'}`}
            >
              <Input
                value={form.base_url}
                onChange={v => setForm(prev => ({ ...prev, base_url: v }))}
                placeholder="https://api.example.com/v1"
              />
            </FormField>

            {/* 可选模型白名单 —— 工作台的模型下拉会按它过滤 */}
            <FormField
              label="可选模型"
              description={form.allowed_models.length === 0 ? '留空表示不限制，成员可选该供应商的全部模型' : `已限定 ${form.allowed_models.length} 个模型`}
            >
              <div style={{ border: '1px solid var(--line-2)', borderRadius: 8, maxHeight: 190, overflowY: 'auto' }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '7px 10px', borderBottom: '1px solid var(--line)' }}>
                  <span style={{ fontSize: 12, color: 'var(--ink-400)', flex: 1 }}>
                    {catalog.loading
                      ? '正在加载模型目录'
                      : catalog.models.length > 0
                        ? `共 ${catalog.models.length} 个模型`
                        : form.allowed_models.length > 0
                          ? `目录未加载，下方为已保存的 ${form.allowed_models.length} 个模型`
                          : '尚未加载模型目录'}
                  </span>
                  <button
                    onClick={() => void loadModels()}
                    disabled={catalog.loading}
                    style={{
                      display: 'flex', alignItems: 'center', gap: 4, border: 'none', background: 'transparent',
                      color: 'var(--ink-600)', fontSize: 12, cursor: catalog.loading ? 'default' : 'pointer', padding: 0,
                    }}
                  >
                    <RefreshCw size={12} style={catalog.loading ? { animation: 'ncb-spin .9s linear infinite' } : undefined} />
                    {catalog.loading ? '加载中' : '加载模型'}
                  </button>
                </div>
                {/* 目录拉取失败只是提示，不吞掉已保存的选择 —— 它们仍渲染在下面。 */}
                {catalog.error && (
                  <div style={{ padding: '8px 12px', fontSize: 12, color: 'var(--danger)' }}>{catalog.error}</div>
                )}
                {modelRows.length === 0 ? (
                  !catalog.error && (
                    <div style={{ padding: 12, fontSize: 12, color: 'var(--ink-400)', textAlign: 'center' }}>
                      点「加载模型」拉取该供应商的可用模型
                    </div>
                  )
                ) : (
                  modelRows.map(m => (
                    <div key={m.id} style={{ padding: '6px 10px' }}>
                      <Checkbox
                        checked={form.allowed_models.includes(m.id)}
                        onChange={() => toggleAllowed(m.id)}
                        label={m.name || m.id}
                      />
                    </div>
                  ))
                )}
              </div>
            </FormField>

            {editing && (
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 16 }}>
                <Checkbox
                  checked={form.is_active}
                  onChange={v => setForm(prev => ({ ...prev, is_active: v }))}
                  label="启用此配置"
                />
              </div>
            )}

            {customErr && (
              <div style={{
                padding: 10, borderRadius: 8, fontSize: 13, marginBottom: 16,
                background: 'var(--danger-bg)', color: 'var(--danger)',
              }}>
                {customErr}
              </div>
            )}

            {testResult && (
              <div style={{
                padding: 10, borderRadius: 8, fontSize: 13, marginBottom: 16,
                background: testResult.ok ? 'var(--ok-bg)' : 'var(--danger-bg)',
                color: testResult.ok ? 'var(--ok)' : 'var(--danger)',
              }}>
                {testResult.message}
              </div>
            )}
          </div>

          <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, marginTop: 8 }}>
            <Btn
              variant="ghost"
              size="md"
              onClick={handleTest}
              disabled={(!form.api_key && !editing) || testing || (customMode && !customSlug.trim())}
            >
              {testing
                ? <Loader2 size={15} style={{ animation: 'ncb-spin .9s linear infinite' }} />
                : <Zap size={15} />}
              测试连接
            </Btn>

            <div style={{ display: 'flex', gap: 8 }}>
              <Btn variant="ghost" size="md" onClick={() => setShowDialog(false)}>取消</Btn>
              <Btn variant="primary" size="md" onClick={handleSave} disabled={(!form.api_key && !editing) || saving}>
                {saving ? <Loader2 size={15} style={{ animation: 'ncb-spin .9s linear infinite' }} /> : null}
                保存
              </Btn>
            </div>
          </div>
        </div>
      </Modal>

      <ConfirmDialog
        open={!!confirmDelete}
        title="删除配置"
        danger
        message={<>
          确定要删除 <strong>{PROVIDER_LABELS[confirmDelete?.provider ?? ''] || confirmDelete?.provider}</strong> 的配置吗？使用团队 Key 的智能体将无法调用该供应商。
          {confirmDelete?.is_default && '它同时是组织默认模型，删除后组织将没有默认模型。'}
        </>}
        confirmLabel="删除"
        onConfirm={handleDelete}
        onCancel={() => setConfirmDelete(null)}
      />
    </section>
  )
}

function ProviderCard({
  provider, configured, onClick, onDelete,
}: {
  provider: string
  configured?: ModelProviderConfig
  onClick: () => void
  onDelete?: () => void
}) {
  const [hover, setHover] = useState(false)

  let status: string
  let tone: string
  if (!configured) {
    status = '未配置'
    tone = 'var(--ink-400)'
  } else if (!configured.is_active) {
    status = '已禁用'
    tone = 'var(--run)'
  } else {
    const limited = configured.allowed_models?.length
    status = `已连接 · ${configured.api_key_masked}${limited ? ` · 限 ${limited} 个模型` : ''}`
    tone = 'var(--ok)'
  }

  return (
    <div
      onMouseEnter={() => setHover(true)}
      onMouseLeave={() => setHover(false)}
      style={{
        display: 'flex', alignItems: 'center', gap: 11,
        padding: '13px 12px', borderRadius: 12,
        border: `1px solid ${configured ? 'var(--ink-300)' : 'var(--line-2)'}`,
        background: hover ? 'var(--hover)' : '#fff',
        transition: 'background .14s, border-color .14s',
      }}
    >
      <button
        onClick={onClick}
        style={{
          display: 'flex', alignItems: 'center', gap: 11, flex: 1, minWidth: 0,
          border: 'none', background: 'transparent', padding: 0, cursor: 'pointer', textAlign: 'left',
        }}
      >
        <ProviderIcon provider={provider} size={32} />
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ fontSize: 13.5, fontWeight: 500, color: 'var(--ink-900)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            {PROVIDER_LABELS[provider] || configured?.label || provider}
          </div>
          <div style={{
            display: 'flex', alignItems: 'center', gap: 4, marginTop: 2,
            fontSize: 11.5, color: tone, fontFamily: configured?.is_active ? 'var(--font-mono)' : undefined,
          }}>
            {configured?.is_active && <Check size={11} strokeWidth={2.6} />}
            <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{status}</span>
          </div>
          {configured?.is_default && configured.default_model && (
            <div style={{
              display: 'flex', alignItems: 'center', gap: 4, marginTop: 3,
              fontSize: 11, color: 'var(--ok)',
            }}>
              <Star size={10} strokeWidth={2.4} />
              <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                默认 · {configured.default_model}
              </span>
            </div>
          )}
          {configured && configured.usage_total_tokens > 0 && (
            <div style={{ fontSize: 11, color: 'var(--ink-400)', marginTop: 2 }}>
              已用 {configured.usage_total_tokens.toLocaleString('zh-CN')} tokens
            </div>
          )}
        </div>
      </button>
      {onDelete ? (
        <button
          onClick={onDelete}
          title="删除配置"
          style={{ border: 'none', background: 'transparent', color: 'var(--ink-400)', cursor: 'pointer', display: 'flex', padding: 4, flex: 'none' }}
        >
          <Trash2 size={15} />
        </button>
      ) : (
        <ChevronRight size={16} style={{ color: 'var(--ink-300)', flex: 'none' }} />
      )}
    </div>
  )
}
