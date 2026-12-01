// SpecsPage.tsx — 规格预设页面
// 配置实例规格预设（轻量/标准/高性能），各档 CPU、内存、存储。
import { useState, useEffect } from 'react'
import { SlidersHorizontal, Save, RotateCcw, Loader2 } from 'lucide-react'
import { Btn } from '@/agentos/primitives'
import { Card, Input, toast } from '../ui'
import { PageHeader, PageContainer, LoadingState, DegradedNotice } from '../ui/pageUtils'
import { settingsApi } from '../api'
import { api } from '@/lib/api'

interface SpecPreset {
  key: string
  label: string
  desc: string
  cpu: number
  memory: number
  storage: number
}

const DEFAULT_PRESETS: SpecPreset[] = [
  { key: 'small', label: '轻量', desc: '写周报、查资料、日常问答', cpu: 2, memory: 4, storage: 20 },
  { key: 'medium', label: '标准', desc: '代码审查、文档生成、会议纪要', cpu: 4, memory: 8, storage: 40 },
  { key: 'large', label: '高性能', desc: '浏览器自动化、代码开发、数据分析', cpu: 8, memory: 16, storage: 80 },
]

export function SpecsPage() {
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [presets, setPresets] = useState<SpecPreset[]>(JSON.parse(JSON.stringify(DEFAULT_PRESETS)))

  useEffect(() => { loadPresets() }, [])

  async function loadPresets() {
    setLoading(true)
    try {
      const res = await api.get<SpecPreset[]>('/spec-presets')
      const items = res.data
      if (Array.isArray(items) && items.length > 0) {
        setPresets(items.map((p: SpecPreset) => ({
          key: p.key, label: p.label, desc: p.desc ?? '',
          cpu: p.cpu, memory: p.memory, storage: p.storage,
        })))
      }
    } catch { /* keep defaults */ }
    finally { setLoading(false) }
  }

  function updatePreset(idx: number, field: keyof SpecPreset, value: string | number) {
    setPresets(prev => prev.map((p, i) => i === idx ? { ...p, [field]: value } : p))
  }

  async function handleSave() {
    for (const p of presets) {
      if (p.cpu < 0.25 || p.memory < 0.5 || p.storage < 20) {
        toast.error('规格校验失败：CPU 最小 0.25，内存最小 0.5 Gi，存储最小 20 Gi')
        return
      }
    }
    setSaving(true)
    try {
      await settingsApi.set('instance_spec_presets', JSON.stringify(presets))
      toast.success('规格预设已保存')
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '保存失败')
    } finally { setSaving(false) }
  }

  function restoreDefaults() {
    setPresets(JSON.parse(JSON.stringify(DEFAULT_PRESETS)))
    toast.info('已恢复默认预设，点击保存以生效')
  }

  if (loading) return <PageContainer><LoadingState /></PageContainer>

  return (
    <PageContainer>
      <PageHeader
        icon={<SlidersHorizontal size={20} style={{ color: 'var(--ink-600)' }} />}
        title="规格预设"
        description="宿主容器的资源档位；per-instance 规格已随统一宿主退役"
        actions={
          <div style={{ display: 'flex', gap: 8 }}>
            <Btn variant="ghost" size="md" onClick={restoreDefaults}>
              <RotateCcw size={16} /> 恢复默认
            </Btn>
            <Btn variant="primary" size="md" onClick={handleSave} disabled={saving}>
              {saving ? <Loader2 size={16} style={{ animation: 'ncb-spin .9s linear infinite' }} /> : <Save size={16} />}
              保存
            </Btn>
          </div>
        }
      />

      <DegradedNotice>
        <b>这一页已从左侧导航下线，只能直链访问。</b>智能体现在客居在共享宿主容器里，
        不占独立的 CPU / 内存 / 存储，建实例时也不再选规格 —— 这套档位如今只剩一个
        消费者：<b>宿主自己</b>。用哪一档由后端的 <code>BUILTIN_AGENTS_HOST_SPEC</code> 指定。
        <div style={{ marginTop: 6 }}>
          Docker 形态下宿主由 <code>docker-compose.yml</code> 托管，规格直接读 compose 的
          <code> SHARED_HOST_MEM_LIMIT</code> / <code>SHARED_HOST_CPUS</code>，<b>改这里不生效</b>；
          这里的档位只对 K8s 形态和「认领不到 compose 容器、后端自建」那条回落路径起作用。
        </div>
      </DegradedNotice>

      {presets.map((preset, idx) => (
        <Card key={preset.key} title={preset.label} description={preset.desc} style={{ marginBottom: 16 }}>
          <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap' }}>
            <div style={{ flex: '1 1 120px' }}>
              <label style={{ fontSize: 12, color: 'var(--ink-500)', marginBottom: 4, display: 'block' }}>CPU（核）</label>
              <Input
                value={String(preset.cpu)}
                onChange={(v) => updatePreset(idx, 'cpu', parseFloat(v) || 0)}
                type="number"
                style={{ height: 32 }}
              />
            </div>
            <div style={{ flex: '1 1 120px' }}>
              <label style={{ fontSize: 12, color: 'var(--ink-500)', marginBottom: 4, display: 'block' }}>内存（Gi）</label>
              <Input
                value={String(preset.memory)}
                onChange={(v) => updatePreset(idx, 'memory', parseFloat(v) || 0)}
                type="number"
                style={{ height: 32 }}
              />
            </div>
            <div style={{ flex: '1 1 120px' }}>
              <label style={{ fontSize: 12, color: 'var(--ink-500)', marginBottom: 4, display: 'block' }}>存储（Gi）</label>
              <Input
                value={String(preset.storage)}
                onChange={(v) => updatePreset(idx, 'storage', parseFloat(v) || 0)}
                type="number"
                style={{ height: 32 }}
              />
            </div>
          </div>
        </Card>
      ))}
    </PageContainer>
  )
}
