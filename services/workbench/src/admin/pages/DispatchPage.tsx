// DispatchPage.tsx — 协作调度页面
// 两项开关：统一工作入口要不要先分诊、通用助手要不要自动拉智能体建群组。两项都默认关，
// 关着时统一工作入口就是「直接与通用助手对话」。
import { useState, useEffect } from 'react'
import { Users, UserRound, Loader2, Route, MessageSquare } from 'lucide-react'
import { Card, Switch, toast } from '../ui'
import { PageHeader, PageContainer, LoadingState } from '../ui/pageUtils'
import { settingsApi } from '../api'

/** 后端 system_configs 里的键名，与 app/services/dispatch/settings.py 对齐。 */
const AUTO_GROUP_KEY = 'dispatch_auto_group_enabled'
const TRIAGE_KEY = 'dispatch_triage_enabled'

export function DispatchPage() {
  const [loading, setLoading] = useState(true)
  const [savingKey, setSavingKey] = useState<string | null>(null)
  const [autoGroup, setAutoGroup] = useState(false)
  const [triage, setTriage] = useState(false)

  useEffect(() => { void load() }, [])

  async function load() {
    setLoading(true)
    try {
      const res = await settingsApi.getAll()
      // 键不存在（从没配过）即为默认值：关。与后端的 *_DEFAULT 同口径 ——
      // 这里写成 !== 'false' 会把「没配过」读成开，正好反了。
      const cfg = res.data ?? {}
      setAutoGroup(cfg[AUTO_GROUP_KEY] === 'true')
      setTriage(cfg[TRIAGE_KEY] === 'true')
    } catch { /* 首次进来还没有任何配置 */ }
    finally { setLoading(false) }
  }

  async function toggle(
    key: string,
    val: boolean,
    apply: (v: boolean) => void,
    labels: { on: string; off: string },
  ) {
    apply(val)
    setSavingKey(key)
    try {
      await settingsApi.set(key, val ? 'true' : 'false')
      toast.success(val ? labels.on : labels.off)
    } catch (e) {
      apply(!val)
      toast.error(e instanceof Error ? e.message : '操作失败')
    } finally { setSavingKey(null) }
  }

  if (loading) return <PageContainer><LoadingState /></PageContainer>

  return (
    <PageContainer>
      <PageHeader
        icon={<Users size={20} style={{ color: 'var(--ink-600)' }} />}
        title="协作调度"
        description="统一工作入口收到任务后，怎么决定由谁来做"
      />

      <Card title="分诊编排">
        <div style={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', gap: 24, padding: '4px 0 10px' }}>
          <div style={{ display: 'flex', gap: 10, minWidth: 0 }}>
            {triage
              ? <Route size={16} style={{ color: 'var(--accent)', flex: 'none', marginTop: 2 }} />
              : <MessageSquare size={16} style={{ color: 'var(--ink-400)', flex: 'none', marginTop: 2 }} />}
            <div style={{ minWidth: 0 }}>
              <div style={{ fontSize: 13.5, fontWeight: 500, marginBottom: 4 }}>
                先分诊再决定交给谁
              </div>
              <div style={{ fontSize: 12.5, color: 'var(--ink-500)', lineHeight: 1.65 }}>
                {triage
                  ? '开启后，统一工作入口每收到一句话都先召回候选员工、由调度模型判断该谁做，再把任务派出去。'
                  : '关闭后，统一工作入口直接把话交给通用助手对话执行，不再多一轮判断 —— 回复更快，也不会派给一位还没就绪的员工。'}
              </div>
            </div>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flex: 'none' }}>
            {savingKey === TRIAGE_KEY && <Loader2 size={14} style={{ color: 'var(--ink-400)', animation: 'ncb-spin .9s linear infinite' }} />}
            <Switch
              checked={triage}
              onChange={(v) => toggle(TRIAGE_KEY, v, setTriage, {
                on: '已开启分诊编排', off: '已关闭分诊编排',
              })}
              disabled={savingKey !== null}
            />
          </div>
        </div>
      </Card>

      <Card title="自动组建群聊">
        <div style={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', gap: 24, padding: '4px 0 10px' }}>
          <div style={{ display: 'flex', gap: 10, minWidth: 0 }}>
            {autoGroup
              ? <Users size={16} style={{ color: 'var(--accent)', flex: 'none', marginTop: 2 }} />
              : <UserRound size={16} style={{ color: 'var(--ink-400)', flex: 'none', marginTop: 2 }} />}
            <div style={{ minWidth: 0 }}>
              <div style={{ fontSize: 13.5, fontWeight: 500, marginBottom: 4 }}>
                让通用助手自动拉智能体建群组
              </div>
              <div style={{ fontSize: 12.5, color: 'var(--ink-500)', lineHeight: 1.65 }}>
                {autoGroup
                  ? '开启后，通用助手判断某件事有更专业的智能体能做时，会主动挑人、建协作群聊并把背景带过去。'
                  : '关闭后，通用助手一律用自己的沙箱和工具把任务做完，不会主动建群。'}
              </div>
            </div>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flex: 'none' }}>
            {savingKey === AUTO_GROUP_KEY && <Loader2 size={14} style={{ color: 'var(--ink-400)', animation: 'ncb-spin .9s linear infinite' }} />}
            <Switch
              checked={autoGroup}
              onChange={(v) => toggle(AUTO_GROUP_KEY, v, setAutoGroup, {
                on: '已开启自动组建群聊', off: '已关闭自动组建群聊',
              })}
              disabled={savingKey !== null}
            />
          </div>
        </div>

        {/* 这一条最容易被误读成「关了就再也建不了群」，所以两个状态下都摆出来。 */}
        <div style={{ padding: '10px 12px', background: 'var(--hover)', borderRadius: 8, fontSize: 12.5, color: 'var(--ink-500)', lineHeight: 1.7 }}>
          无论开关如何，用户在对话里自己开口要求（「找几个智能体来做」「组个群」「叫上某某」）时，
          通用助手仍会挑人建群。这个开关管的是<strong style={{ color: 'var(--ink-700)', fontWeight: 500 }}>平台要不要替用户做这个决定</strong>，
          不是用户能不能提这个要求。
        </div>
      </Card>
    </PageContainer>
  )
}
