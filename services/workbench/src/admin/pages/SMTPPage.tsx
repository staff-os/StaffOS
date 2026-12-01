// SMTPPage.tsx — 邮件配置页面
import { useState, useEffect } from 'react'
import { Mail, Save, Send, Loader2, Eye, EyeOff } from 'lucide-react'
import { Btn } from '@/agentos/primitives'
import { Card, Input, FormField, Switch, toast } from '../ui'
import { PageHeader, PageContainer, LoadingState } from '../ui/pageUtils'
import { settingsApi } from '../api'
import { api } from '@/lib/api'

export function SMTPPage() {
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [testing, setTesting] = useState(false)

  const [form, setForm] = useState({
    smtp_server: '',
    smtp_port: '587',
    smtp_username: '',
    smtp_password: '',
    smtp_from: '',
    smtp_use_tls: true,
  })

  const [hasPassword, setHasPassword] = useState(false)
  const [showPassword, setShowPassword] = useState(false)
  const [testEmail, setTestEmail] = useState('')

  useEffect(() => { loadSettings() }, [])

  async function loadSettings() {
    setLoading(true)
    try {
      const res = await settingsApi.getAll()
      const data = res.data ?? {}
      setForm({
        smtp_server: data.smtp_server || '',
        smtp_port: data.smtp_port || '587',
        smtp_username: data.smtp_username || '',
        smtp_password: '',
        smtp_from: data.smtp_from || '',
        smtp_use_tls: data.smtp_use_tls !== 'false',
      })
      setHasPassword(data.smtp_password === '******')
    } catch { /* ignore */ }
    finally { setLoading(false) }
  }

  async function handleSave() {
    setSaving(true)
    try {
      const entries: Record<string, string | null> = {
        smtp_server: form.smtp_server.trim() || null,
        smtp_port: form.smtp_port.trim() || '587',
        smtp_username: form.smtp_username.trim() || null,
        smtp_from: form.smtp_from.trim() || null,
        smtp_use_tls: form.smtp_use_tls ? 'true' : 'false',
      }
      if (form.smtp_password) entries.smtp_password = form.smtp_password
      await settingsApi.setMany(entries)
      setForm(prev => ({ ...prev, smtp_password: '' }))
      await loadSettings()
      toast.success('邮件配置已保存')
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '保存失败')
    } finally { setSaving(false) }
  }

  async function handleTest() {
    if (!testEmail.trim()) {
      toast.error('请输入测试收件人邮箱')
      return
    }
    setTesting(true)
    try {
      await api.post('/settings/smtp/test', { recipient_email: testEmail.trim() })
      toast.success('测试邮件已发送')
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '发送失败')
    } finally { setTesting(false) }
  }

  if (loading) return <PageContainer><LoadingState /></PageContainer>

  return (
    <PageContainer>
      <PageHeader
        icon={<Mail size={20} style={{ color: 'var(--ink-600)' }} />}
        title="邮件配置"
        description="配置 SMTP 服务器用于发送通知邮件"
        actions={
          <Btn variant="primary" size="md" onClick={handleSave} disabled={saving}>
            {saving ? <Loader2 size={16} style={{ animation: 'ncb-spin .9s linear infinite' }} /> : <Save size={16} />}
            保存
          </Btn>
        }
      />

      <Card title="SMTP 服务器" style={{ marginBottom: 16 }}>
        <FormField label="服务器地址">
          <Input value={form.smtp_server} onChange={v => setForm(prev => ({ ...prev, smtp_server: v }))} placeholder="smtp.example.com" />
        </FormField>
        <FormField label="端口">
          <Input
            value={form.smtp_port}
            onChange={v => setForm(prev => ({ ...prev, smtp_port: v }))}
            type="number"
            placeholder="587"
          />
        </FormField>
      </Card>

      <Card title="认证信息" style={{ marginBottom: 16 }}>
        <FormField label="用户名">
          <Input value={form.smtp_username} onChange={v => setForm(prev => ({ ...prev, smtp_username: v }))} placeholder="user@example.com" />
        </FormField>
        <FormField label="密码" description={hasPassword ? '已配置密码（留空则不修改）' : undefined}>
          <div style={{ position: 'relative' }}>
            <Input
              value={form.smtp_password}
              onChange={v => setForm(prev => ({ ...prev, smtp_password: v }))}
              placeholder={hasPassword ? '输入新密码可替换' : '输入 SMTP 密码'}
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

      <Card title="发件人" style={{ marginBottom: 16 }}>
        <FormField label="发件人邮箱">
          <Input value={form.smtp_from} onChange={v => setForm(prev => ({ ...prev, smtp_from: v }))} placeholder="noreply@example.com" />
        </FormField>
      </Card>

      <Card title="安全设置" style={{ marginBottom: 16 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <Switch checked={form.smtp_use_tls} onChange={v => setForm(prev => ({ ...prev, smtp_use_tls: v }))} />
          <span style={{ fontSize: 13, color: 'var(--ink-700)' }}>启用 TLS（推荐）</span>
        </div>
      </Card>

      <Card title="测试邮件">
        <FormField label="收件人邮箱" description="发送测试邮件以验证配置是否正确">
          <div style={{ display: 'flex', gap: 8 }}>
            <Input
              value={testEmail}
              onChange={setTestEmail}
              placeholder="test@example.com"
              onKeyDown={(e) => { if (e.key === 'Enter') handleTest() }}
            />
            <Btn variant="subtle" size="md" onClick={handleTest} disabled={testing}>
              {testing ? <Loader2 size={16} style={{ animation: 'ncb-spin .9s linear infinite' }} /> : <Send size={16} />}
              发送
            </Btn>
          </div>
        </FormField>
      </Card>
    </PageContainer>
  )
}