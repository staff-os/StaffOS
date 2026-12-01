// src/agentos/cloneAgent/CloneAgentModal.tsx
// 克隆智能体：填新名称 → POST /instances/{id}/clone（后端备份源实例 → 部署新实例 →
// 恢复数据）→ 弹窗内消费部署 SSE 进度。人设/模型配置/知识库关联由后端一并复制。
// 注意：SSE 在「新实例部署完成」时即结束，技能与记忆的数据恢复仍在后台进行，
// 因此完成文案要说明这一点，而不是承诺立即可用。
// 恢复是整包覆盖，后端会在恢复后剥掉源实例身份（渠道凭证/网关令牌/wp_api_key）
// 再重启，见 backup_service._reset_cloned_runtime_identity，故文案声明渠道不复制。
// 知识库按克隆者自己的读权限过滤，跳过项由 clone 接口的 skipped_knowledge_bases
// 同步返回（复制发生在请求内），在结果页列出来，否则用户只能事后自己发现少了库。
import { useEffect, useRef, useState } from 'react'
import { Icon } from '../icons'
import { Avatar, Btn, Modal } from '../primitives'
import { api } from '@/lib/api'
import { useWorkbenchStore } from '@/store/workbench'
import { consumeDeployProgress } from '../newAgent/deployProgress'
import type { Agent } from '../data'

type Phase = 'form' | 'progress'
type ProgStatus = 'in_progress' | 'success' | 'failed'
type SkippedKb = { id: string; name: string; reason: 'cross_org' | 'private' | 'no_permission' }

const SKIP_REASON: Record<SkippedKb['reason'], string> = {
  cross_org: '不属于当前组织',
  private: '是他人的私人知识库',
  no_permission: '你没有读权限',
}

export function CloneAgentModal({ agent, onClose }: { agent: Agent | null; onClose: () => void }) {
  const [name, setName] = useState('')
  const [phase, setPhase] = useState<Phase>('form')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState('')
  const [prog, setProg] = useState<{ percent: number; status: ProgStatus; message: string }>({ percent: 0, status: 'in_progress', message: '' })
  const [skippedKbs, setSkippedKbs] = useState<SkippedKb[]>([])
  const abortRef = useRef<AbortController | null>(null)

  useEffect(() => {
    if (agent) {
      setName(`${agent.name} 副本`)
      setPhase('form')
      setSubmitting(false)
      setError('')
      setProg({ percent: 0, status: 'in_progress', message: '' })
      setSkippedKbs([])
    }
  }, [agent])

  const close = () => {
    abortRef.current?.abort()
    onClose()
  }

  const submit = async () => {
    if (!agent) return
    const newName = name.trim()
    if (!newName) { setError('请填写新智能体名称'); return }
    setSubmitting(true); setError('')
    try {
      const { data: res } = await api.post<{
        instance_id?: string; deploy_id?: string; skipped_knowledge_bases?: SkippedKb[]
      }>(
        `/instances/${agent.id}/clone`, { name: newName },
      )
      setSkippedKbs(res.skipped_knowledge_bases ?? [])
      if (!res.deploy_id) {
        await useWorkbenchStore.getState().fetchAvailableInstances().catch(() => {})
        onClose(); return
      }
      await runProgress(res.deploy_id)
    } catch (e) {
      setError(e instanceof Error ? e.message : '克隆失败，请稍后重试')
      setSubmitting(false)
    }
  }

  const runProgress = async (deployId: string) => {
    setPhase('progress')
    setProg({ percent: 4, status: 'in_progress', message: '正在备份源智能体并创建实例…' })
    const ctrl = new AbortController(); abortRef.current = ctrl
    let finalStatus: ProgStatus | undefined
    let finalMsg = ''
    try {
      await consumeDeployProgress(deployId, (ev) => {
        setProg((p) => ({
          percent: typeof ev.percent === 'number' ? ev.percent : p.percent,
          status: 'in_progress',
          message: ev.message || p.message,
        }))
        if (ev.status === 'success' || ev.status === 'failed') {
          finalStatus = ev.status
          if (ev.status === 'failed') finalMsg = ev.message || '克隆失败'
        }
      }, ctrl.signal)
    } catch {
      if (!ctrl.signal.aborted) { finalStatus = 'failed'; finalMsg = '部署进度连接中断，请到列表查看实例状态' }
    }
    if (ctrl.signal.aborted) return
    await useWorkbenchStore.getState().fetchAvailableInstances().catch(() => {})
    if (finalStatus === 'failed') {
      setProg({ percent: 100, status: 'failed', message: finalMsg || '克隆失败' })
      return
    }
    setProg({
      percent: 100,
      status: 'success',
      message: '副本已创建。技能与记忆正在后台复制，完成后副本会自动重启并生效。',
    })
  }

  const busy = submitting || phase === 'progress'

  return (
    <Modal open={!!agent} onClose={() => !busy && close()} width={520}>
      <div style={{ padding: '22px 24px' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 14 }}>
          <span style={{ width: 38, height: 38, borderRadius: 11, background: 'var(--hover)', color: 'var(--accent)', display: 'inline-flex', alignItems: 'center', justifyContent: 'center', flex: 'none' }}>
            <Icon.Copy size={19} />
          </span>
          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ fontSize: 16, fontWeight: 700, color: 'var(--ink-900)' }}>克隆智能体</div>
            <div style={{ fontSize: 12.5, color: 'var(--ink-400)', marginTop: 1 }}>
              {phase === 'progress' ? '克隆中' : '创建一个完整副本'}
            </div>
          </div>
        </div>

        {phase === 'progress' ? (
          <>
            <ProgressView percent={prog.percent} status={prog.status} message={prog.message} />
            {prog.status !== 'failed' && skippedKbs.length > 0 && <SkippedKbNotice items={skippedKbs} />}
          </>
        ) : (
          <>
            {agent && (
              <div style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '10px 12px', border: '1px solid var(--line-2)', borderRadius: 12, marginBottom: 14 }}>
                <Avatar agent={agent} size={36} radius={11} />
                <div style={{ minWidth: 0 }}>
                  <div style={{ fontSize: 14, fontWeight: 600, color: 'var(--ink-900)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{agent.name}</div>
                  <div style={{ fontSize: 12, color: 'var(--ink-400)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{agent.tagline}</div>
                </div>
              </div>
            )}

            <div style={{ marginBottom: 14 }}>
              <div style={{ fontSize: 12, color: 'var(--ink-400)', marginBottom: 5 }}>新智能体名称</div>
              <input
                value={name}
                onChange={(e) => setName(e.target.value)}
                onKeyDown={(e) => { if (e.key === 'Enter' && !submitting) void submit() }}
                placeholder="副本名称"
                autoFocus
                style={{
                  width: '100%', boxSizing: 'border-box', padding: '9px 12px', fontSize: 13.5,
                  borderRadius: 10, border: '1px solid var(--line)', color: 'var(--ink-900)',
                  fontFamily: 'var(--font-sans)', outline: 'none',
                }}
              />
            </div>

            <div style={{ fontSize: 12.5, lineHeight: 1.7, color: 'var(--ink-500)', marginBottom: 16 }}>
              副本归你所有，源智能体不受影响。副本会带上源智能体的人设、技能、记忆与
              工作目录文件，并沿用同一工作引擎、集群与规格。模型配置一并复制，若用的是
              个人 API Key，需要在副本的「模型设置」里确认自己已配置该 Key；知识库只复制
              你本人有权访问的那些。源智能体绑定的钉钉、飞书等外部渠道不会复制，副本需
              要自己重新绑定。副本默认不开启组织内共享。
              <br />
              源智能体需处于运行中才能克隆，克隆期间会先对它做一次备份。
            </div>

            {error && (
              <div style={{ fontSize: 12.5, color: 'var(--danger)', marginBottom: 12 }}>{error}</div>
            )}
          </>
        )}

        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10 }}>
          {phase === 'progress' ? (
            prog.status === 'in_progress'
              ? <Btn variant="ghost" onClick={close}>后台运行</Btn>
              : <Btn variant="primary" onClick={close}>完成</Btn>
          ) : (
            <>
              <Btn variant="quiet" onClick={() => !submitting && close()}>取消</Btn>
              <Btn
                variant="primary"
                onClick={() => !submitting && void submit()}
                style={{ opacity: submitting || !name.trim() ? 0.5 : 1 }}
              >
                <Icon.Copy size={15} />
                {submitting ? '克隆中…' : '开始克隆'}
              </Btn>
            </>
          )}
        </div>
      </div>
    </Modal>
  )
}

function SkippedKbNotice({ items }: { items: SkippedKb[] }) {
  return (
    <div style={{ border: '1px solid var(--line-2)', borderRadius: 12, padding: '11px 13px', marginBottom: 16 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 7, fontSize: 12.5, fontWeight: 600, color: 'var(--ink-700)', marginBottom: 7 }}>
        <Icon.Book size={14} />
        {items.length} 个知识库未复制到副本
      </div>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
        {items.map((kb) => (
          <div key={kb.id} style={{ fontSize: 12, color: 'var(--ink-500)', lineHeight: 1.6 }}>
            <span style={{ color: 'var(--ink-700)' }}>{kb.name}</span>
            <span> — {SKIP_REASON[kb.reason] ?? '不满足复制条件'}</span>
          </div>
        ))}
      </div>
      <div style={{ fontSize: 11.5, color: 'var(--ink-400)', marginTop: 7, lineHeight: 1.6 }}>
        需要的话，可在副本的「知识库」里重新关联你有权访问的库。
      </div>
    </div>
  )
}

function ProgressView({ percent, status, message }: { percent: number; status: ProgStatus; message: string }) {
  const icon = status === 'success' ? <Icon.Check size={26} /> : status === 'failed' ? <Icon.Close size={26} /> : <Icon.Server size={24} />
  const tint = status === 'success' ? 'var(--ok)' : status === 'failed' ? 'var(--danger)' : 'var(--accent)'
  const bg = status === 'success' ? 'var(--ok-bg)' : status === 'failed' ? 'rgba(220,80,80,.1)' : 'var(--hover)'
  return (
    <div style={{ marginBottom: 16 }}>
      <div style={{ height: 3, borderRadius: 2, background: 'var(--line-2)', overflow: 'hidden', marginBottom: 18 }}>
        <div style={{ height: '100%', width: `${percent}%`, background: tint, transition: 'width .25s' }} />
      </div>
      <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 14, padding: '20px 8px', textAlign: 'center' }}>
        <span style={{ width: 56, height: 56, borderRadius: 16, background: bg, color: tint, display: 'inline-flex', alignItems: 'center', justifyContent: 'center' }}>{icon}</span>
        <div style={{ fontSize: 13.5, color: 'var(--ink-700)', maxWidth: 400, lineHeight: 1.65 }}>{message || '正在处理…'}</div>
        {status === 'in_progress' && (
          <div style={{ fontSize: 12, color: 'var(--ink-400)' }}>可点击「后台运行」关闭，克隆会在后台继续。</div>
        )}
      </div>
    </div>
  )
}
