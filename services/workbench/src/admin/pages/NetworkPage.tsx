// NetworkPage.tsx — 网络路由页面
// 配置 Ingress 域名、TLS、网络策略（入站/出站）。
import { useState, useEffect } from 'react'
import { Network, Save, ShieldCheck, ShieldOff, Loader2 } from 'lucide-react'
import { Btn } from '@/agentos/primitives'
import { Card, Input, Switch, FormField, toast } from '../ui'
import { PageHeader, PageContainer, LoadingState } from '../ui/pageUtils'
import { settingsApi } from '../api'

export function NetworkPage() {
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [savingIngress, setSavingIngress] = useState(false)
  const [savingEgress, setSavingEgress] = useState(false)

  const [ingressEnabled, setIngressEnabled] = useState(true)
  const [egressEnabled, setEgressEnabled] = useState(true)

  const [form, setForm] = useState({
    ingress_base_domain: '',
    ingress_subdomain_suffix: '',
    tls_secret_name: '',
    ingress_tls_enabled: true,
  })

  const [ingressForm, setIngressForm] = useState({ ingress_allow_cidrs: '' })
  const [egressForm, setEgressForm] = useState({ egress_deny_cidrs: '', egress_allow_ports: '' })

  useEffect(() => { loadSettings() }, [])

  async function loadSettings() {
    setLoading(true)
    try {
      const res = await settingsApi.getAll()
      const data = res.data ?? {}
      setForm({
        ingress_base_domain: data.ingress_base_domain || '',
        ingress_subdomain_suffix: data.ingress_subdomain_suffix || '',
        tls_secret_name: data.tls_secret_name || '',
        ingress_tls_enabled: data.ingress_tls_enabled !== 'false',
      })
      setIngressEnabled(data.network_policy_ingress_enabled !== 'false')
      setEgressEnabled(data.network_policy_egress_enabled !== 'false')
      setIngressForm({ ingress_allow_cidrs: data.ingress_allow_cidrs ?? '' })
      setEgressForm({
        egress_deny_cidrs: data.egress_deny_cidrs ?? '',
        egress_allow_ports: data.egress_allow_ports ?? '',
      })
    } catch { /* first-time */ }
    finally { setLoading(false) }
  }

  async function handleSaveDomain() {
    setSaving(true)
    try {
      await settingsApi.setMany({
        ingress_base_domain: form.ingress_base_domain.trim() || null,
        ingress_subdomain_suffix: form.ingress_subdomain_suffix.trim() || null,
        tls_secret_name: form.tls_secret_name.trim() || null,
        ingress_tls_enabled: form.ingress_tls_enabled ? 'true' : 'false',
      })
      toast.success('域名配置已保存')
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '保存失败')
    } finally { setSaving(false) }
  }

  async function toggleIngress(val: boolean) {
    try {
      await settingsApi.set('network_policy_ingress_enabled', val ? 'true' : 'false')
      toast.success(val ? '入站策略已启用' : '入站策略已禁用')
    } catch (e) {
      setIngressEnabled(!val)
      toast.error(e instanceof Error ? e.message : '操作失败')
    }
  }

  async function toggleEgress(val: boolean) {
    try {
      await settingsApi.set('network_policy_egress_enabled', val ? 'true' : 'false')
      toast.success(val ? '出站策略已启用' : '出站策略已禁用')
    } catch (e) {
      setEgressEnabled(!val)
      toast.error(e instanceof Error ? e.message : '操作失败')
    }
  }

  async function handleSaveIngress() {
    setSavingIngress(true)
    try {
      await settingsApi.set('ingress_allow_cidrs', ingressForm.ingress_allow_cidrs.trim())
      toast.success('入站规则已保存')
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '保存失败')
    } finally { setSavingIngress(false) }
  }

  async function handleSaveEgress() {
    setSavingEgress(true)
    try {
      await Promise.all([
        settingsApi.set('egress_deny_cidrs', egressForm.egress_deny_cidrs.trim()),
        settingsApi.set('egress_allow_ports', egressForm.egress_allow_ports.trim()),
      ])
      toast.success('出站规则已保存')
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '保存失败')
    } finally { setSavingEgress(false) }
  }

  if (loading) return <PageContainer><LoadingState /></PageContainer>

  const previewProtocol = form.ingress_tls_enabled ? 'https' : 'http'
  const previewUrl = form.ingress_base_domain
    ? `${previewProtocol}://<instance-name>${form.ingress_subdomain_suffix ? '-' + form.ingress_subdomain_suffix : ''}.${form.ingress_base_domain}`
    : ''

  return (
    <PageContainer>
      <PageHeader
        icon={<Network size={20} style={{ color: 'var(--ink-600)' }} />}
        title="网络路由"
        description="配置实例的访问域名、TLS 证书和网络策略"
      />

      {/* 域名配置 */}
      <Card title="域名配置" style={{ marginBottom: 16 }}
        actions={<Btn variant="primary" size="sm" onClick={handleSaveDomain} disabled={saving}>
          {saving ? <Loader2 size={14} style={{ animation: 'ncb-spin .9s linear infinite' }} /> : <Save size={14} />} 保存
        </Btn>}
      >
        <FormField label="基础域名" description="实例访问的根域名">
          <Input value={form.ingress_base_domain} onChange={(v) => setForm({ ...form, ingress_base_domain: v })} placeholder="example.com" />
        </FormField>
        <FormField label="子域名后缀" description="可选，实例 URL 中子域名和基础域名之间的后缀">
          <Input value={form.ingress_subdomain_suffix} onChange={(v) => setForm({ ...form, ingress_subdomain_suffix: v })} placeholder="如 staging" />
        </FormField>
        <FormField label="TLS Secret 名称" description="存放 TLS 证书的 Kubernetes Secret 名称">
          <Input value={form.tls_secret_name} onChange={(v) => setForm({ ...form, tls_secret_name: v })} placeholder="tls-secret" style={{ fontFamily: 'var(--font-mono)', fontSize: 12 }} />
        </FormField>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 8 }}>
          <Switch checked={form.ingress_tls_enabled} onChange={(v) => setForm({ ...form, ingress_tls_enabled: v })} />
          <span style={{ fontSize: 13, color: 'var(--ink-700)' }}>启用 TLS（HTTPS）</span>
        </div>
        {previewUrl && (
          <div style={{ padding: '8px 12px', background: 'var(--hover)', borderRadius: 8, fontSize: 12, fontFamily: 'var(--font-mono)', color: 'var(--ink-500)' }}>
            预览: {previewUrl}
          </div>
        )}
      </Card>

      {/* 网络策略 */}
      <Card title="网络策略" style={{ marginBottom: 16 }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '8px 0' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            {ingressEnabled ? <ShieldCheck size={16} style={{ color: 'var(--ok)' }} /> : <ShieldOff size={16} style={{ color: 'var(--danger)' }} />}
            <span style={{ fontSize: 13.5, fontWeight: 500 }}>入站策略</span>
            <span style={{ fontSize: 12, color: 'var(--ink-400)' }}>控制外部访问实例的 CIDR 白名单</span>
          </div>
          <Switch checked={ingressEnabled} onChange={toggleIngress} />
        </div>
        {ingressEnabled && (
          <div style={{ marginTop: 8 }}>
            <FormField label="允许的 CIDR" description="逗号分隔的 CIDR 列表，留空表示允许所有">
              <Input value={ingressForm.ingress_allow_cidrs} onChange={(v) => setIngressForm({ ingress_allow_cidrs: v })} placeholder="10.0.0.0/8,192.168.0.0/16" style={{ fontFamily: 'var(--font-mono)', fontSize: 12 }} />
            </FormField>
            <Btn variant="subtle" size="sm" onClick={handleSaveIngress} disabled={savingIngress}>
              {savingIngress ? '保存中...' : '保存入站规则'}
            </Btn>
          </div>
        )}
      </Card>

      <Card title="出站策略">
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '8px 0' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            {egressEnabled ? <ShieldCheck size={16} style={{ color: 'var(--ok)' }} /> : <ShieldOff size={16} style={{ color: 'var(--danger)' }} />}
            <span style={{ fontSize: 13.5, fontWeight: 500 }}>出站策略</span>
            <span style={{ fontSize: 12, color: 'var(--ink-400)' }}>控制实例访问外部网络的规则</span>
          </div>
          <Switch checked={egressEnabled} onChange={toggleEgress} />
        </div>
        {egressEnabled && (
          <div style={{ marginTop: 8 }}>
            <FormField label="拒绝的 CIDR" description="逗号分隔的 CIDR 列表，匹配的出站流量将被拒绝">
              <Input value={egressForm.egress_deny_cidrs} onChange={(v) => setEgressForm({ ...egressForm, egress_deny_cidrs: v })} placeholder="10.0.0.0/8" style={{ fontFamily: 'var(--font-mono)', fontSize: 12 }} />
            </FormField>
            <FormField label="允许的端口" description="逗号分隔的端口列表，仅允许出站访问这些端口">
              <Input value={egressForm.egress_allow_ports} onChange={(v) => setEgressForm({ ...egressForm, egress_allow_ports: v })} placeholder="443,80" style={{ fontFamily: 'var(--font-mono)', fontSize: 12 }} />
            </FormField>
            <Btn variant="subtle" size="sm" onClick={handleSaveEgress} disabled={savingEgress}>
              {savingEgress ? '保存中...' : '保存出站规则'}
            </Btn>
          </div>
        )}
      </Card>
    </PageContainer>
  )
}
