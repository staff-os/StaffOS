// RegistryPage.tsx — 镜像仓库页面
// 配置各引擎运行时的镜像仓库 URL、仓库认证用户名和密码。
import { useState, useEffect } from 'react'
import { Package, Save, Plug, Eye, EyeOff, Loader2 } from 'lucide-react'
import { Btn } from '@/agentos/primitives'
import { Card, Input, FormField, toast } from '../ui'
import { PageHeader, PageContainer, LoadingState } from '../ui/pageUtils'
import { settingsApi } from '../api'
import { api } from '@/lib/api'

interface EngineItem {
  runtime_id: string
  display_name: string
  image_registry_key: string
  default_registry_url: string
}

export function RegistryPage() {
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [engines, setEngines] = useState<EngineItem[]>([])
  const [registryUrls, setRegistryUrls] = useState<Record<string, string>>({})
  const [registryUsername, setRegistryUsername] = useState('')
  const [registryPassword, setRegistryPassword] = useState('')
  const [hasPassword, setHasPassword] = useState(false)
  const [showPassword, setShowPassword] = useState(false)
  const [testingEngine, setTestingEngine] = useState<string | null>(null)

  useEffect(() => { loadSettings() }, [])

  async function loadSettings() {
    setLoading(true)
    try {
      const [settingsRes, enginesRes] = await Promise.all([
        settingsApi.getAll(),
        api.get<EngineItem[]>('/engines'),
      ])
      const data = settingsRes.data ?? {}
      setEngines(enginesRes.data ?? [])
      setRegistryUsername(data.registry_username || '')
      setRegistryPassword('')
      setHasPassword(data.registry_password === '******')

      const urls: Record<string, string> = {}
      for (const eng of enginesRes.data ?? []) {
        urls[eng.runtime_id] = data[eng.image_registry_key] || ''
      }
      setRegistryUrls(urls)
    } catch { /* first-time setup */ }
    finally { setLoading(false) }
  }

  async function handleSave() {
    setSaving(true)
    try {
      const entries: Record<string, string | null> = {}
      for (const eng of engines) {
        entries[eng.image_registry_key] = registryUrls[eng.runtime_id]?.trim() || null
      }
      entries.registry_username = registryUsername.trim() || null
      if (registryPassword) entries.registry_password = registryPassword
      await settingsApi.setMany(entries)
      setRegistryPassword('')
      await loadSettings()
      toast.success('镜像仓库配置已保存')
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '保存失败')
    } finally { setSaving(false) }
  }

  async function handleTest(engineId: string) {
    const url = registryUrls[engineId]?.trim()
    if (!url) { toast.error('请先填写仓库地址'); return }
    setTestingEngine(engineId)
    try {
      const res = await api.get<{ tag: string; digest: string | null }[]>(`/registry/tags?registry_url=${encodeURIComponent(url)}`)
      const tags = res.data ?? []
      toast.success(`连接成功，找到 ${tags.length} 个镜像标签`)
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '连接失败')
    } finally { setTestingEngine(null) }
  }

  if (loading) return <PageContainer><LoadingState /></PageContainer>

  return (
    <PageContainer>
      <PageHeader
        icon={<Package size={20} style={{ color: 'var(--ink-600)' }} />}
        title="镜像仓库"
        description="配置各引擎运行时的镜像仓库地址和认证信息"
        actions={
          <Btn variant="primary" size="md" onClick={handleSave} disabled={saving}>
            {saving ? <Loader2 size={16} style={{ animation: 'ncb-spin .9s linear infinite' }} /> : <Save size={16} />}
            保存
          </Btn>
        }
      />

      {/* 引擎仓库 URL */}
      {engines.map((eng) => (
        <Card key={eng.runtime_id} title={eng.display_name} style={{ marginBottom: 16 }}>
          <FormField label="镜像仓库地址" description={eng.default_registry_url ? `默认: ${eng.default_registry_url}` : undefined}>
            <div style={{ display: 'flex', gap: 8 }}>
              <Input
                value={registryUrls[eng.runtime_id] ?? ''}
                onChange={(v) => setRegistryUrls(prev => ({ ...prev, [eng.runtime_id]: v }))}
                placeholder={eng.default_registry_url || 'registry.example.com/namespace'}
              />
              <button
                onClick={() => handleTest(eng.runtime_id)}
                disabled={testingEngine === eng.runtime_id}
                style={{
                  width: 36, height: 36, borderRadius: 9, flex: 'none',
                  border: '1px solid var(--line-2)', background: 'transparent',
                  cursor: 'pointer', display: 'flex', alignItems: 'center', justifyContent: 'center',
                  color: 'var(--ink-500)',
                }}
              >
                {testingEngine === eng.runtime_id
                  ? <Loader2 size={16} style={{ animation: 'ncb-spin .9s linear infinite' }} />
                  : <Plug size={16} />}
              </button>
            </div>
          </FormField>
        </Card>
      ))}

      {/* 仓库认证 */}
      <Card title="仓库认证" description="拉取私有镜像时使用的认证信息">
        <FormField label="用户名">
          <Input value={registryUsername} onChange={setRegistryUsername} placeholder="registry用户名" />
        </FormField>
        <FormField label="密码 / Token" description={hasPassword ? '已配置密码（留空则不修改）' : undefined}>
          <div style={{ position: 'relative' }}>
            <Input
              value={registryPassword}
              onChange={setRegistryPassword}
              placeholder={hasPassword ? '已配置，输入新密码可替换' : '输入密码或 Token'}
              type={showPassword ? 'text' : 'password'}
              style={{ paddingRight: 36 }}
            />
            <button
              onClick={() => setShowPassword(!showPassword)}
              style={{
                position: 'absolute', right: 8, top: '50%', transform: 'translateY(-50%)',
                border: 'none', background: 'transparent', cursor: 'pointer', color: 'var(--ink-400)',
              }}
            >
              {showPassword ? <EyeOff size={16} /> : <Eye size={16} />}
            </button>
          </div>
        </FormField>
      </Card>
    </PageContainer>
  )
}
