// src/agentos/rebuildAgent/RebuildAgentModal.tsx
// 重新部署：POST /instances/{id}/rebuild（force_pull）→ 弹窗内消费部署 SSE 进度。
//
// 解决的是「镜像 tag 没变、内容变了」：引擎镜像的 tag 跟的是上游引擎版本，平台侧的
// bridge 改了 tag 照旧，于是版本切换那条路（只能换到别的 tag）覆盖不到。force_pull
// 让底层先把镜像重新拉一遍，否则 docker 的 `compose up -d` 与 k8s 的 patch 都是 no-op。
//
// 只在管理端出现：镜像发布后往往要连着刷好几个实例，所以完成后不自动关闭，
// 关掉就能接着点下一个。
import { useEffect, useRef, useState } from 'react'
import { Icon } from '../icons'
import { Avatar, Btn, Modal } from '../primitives'
import { api } from '@/lib/api'
import { useWorkbenchStore } from '@/store/workbench'
import { consumeDeployProgress } from '../newAgent/deployProgress'
import type { Agent } from '../data'

type Phase = 'confirm' | 'progress'
type ProgStatus = 'in_progress' | 'success' | 'failed'

export function RebuildAgentModal({ agent, onClose }: { agent: Agent | null; onClose: () => void }) {
  const [phase, setPhase] = useState<Phase>('confirm')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState('')
  const [prog, setProg] = useState<{ percent: number; status: ProgStatus; message: string }>(
    { percent: 0, status: 'in_progress', message: '' },
  )
  const abortRef = useRef<AbortController | null>(null)

  useEffect(() => {
    if (agent) {
      setPhase('confirm')
      setSubmitting(false)
      setError('')
      setProg({ percent: 0, status: 'in_progress', message: '' })
    }
  }, [agent])

  const close = () => {
    abortRef.current?.abort()
    onClose()
  }

  const submit = async () => {
    if (!agent) return
    setSubmitting(true); setError('')
    try {
      // force_pull 后端默认 True，显式带上是为了让读代码的人不必去翻后端默认值。
      const { data } = await api.post<{ deploy_id?: string }>(
        `/instances/${agent.id}/rebuild`, { force_pull: true },
      )
      if (!data.deploy_id) {
        await useWorkbenchStore.getState().fetchAvailableInstances().catch(() => {})
        onClose(); return
      }
      await runProgress(data.deploy_id)
    } catch (e) {
      // 客居实例、在途状态、宿主还带着客居 —— 后端各有各的拒绝理由，原样透出去，
      // 用户才知道是该等一会儿还是根本走不通。
      setError(e instanceof Error ? e.message : '重新部署失败，请稍后重试')
      setSubmitting(false)
    }
  }

  const runProgress = async (deployId: string) => {
    setPhase('progress')
    setProg({ percent: 4, status: 'in_progress', message: '正在重新拉取镜像并重建容器…' })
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
          if (ev.status === 'failed') finalMsg = ev.message || '重新部署失败'
        }
      }, ctrl.signal)
    } catch {
      if (!ctrl.signal.aborted) {
        finalStatus = 'failed'
        finalMsg = '部署进度连接中断，请到列表查看实例状态'
      }
    }
    if (ctrl.signal.aborted) return
    await useWorkbenchStore.getState().fetchAvailableInstances().catch(() => {})
    if (finalStatus === 'failed') {
      setProg({ percent: 100, status: 'failed', message: finalMsg || '重新部署失败' })
      return
    }
    setProg({ percent: 100, status: 'success', message: '已按当前版本重新部署完成。' })
  }

  const busy = submitting || phase === 'progress'

  return (
    <Modal open={!!agent} onClose={() => !busy && close()} width={520}>
      <div style={{ padding: '22px 24px' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 14 }}>
          <span style={{ width: 38, height: 38, borderRadius: 11, background: 'var(--hover)', color: 'var(--accent)', display: 'inline-flex', alignItems: 'center', justifyContent: 'center', flex: 'none' }}>
            <Icon.Refresh size={19} />
          </span>
          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ fontSize: 16, fontWeight: 700, color: 'var(--ink-900)' }}>重新部署</div>
            <div style={{ fontSize: 12.5, color: 'var(--ink-400)', marginTop: 1 }}>
              {phase === 'progress' ? '部署中' : '按当前版本重新拉取镜像'}
            </div>
          </div>
        </div>

        {phase === 'progress' ? (
          <ProgressView percent={prog.percent} status={prog.status} message={prog.message} />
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

            <div style={{ fontSize: 12.5, lineHeight: 1.75, color: 'var(--ink-500)', marginBottom: 16 }}>
              将按<b>当前版本</b>重新拉取镜像并重建容器，不改变版本号。
              版本号相同时镜像内容也可能已经更新（引擎镜像的版本号跟的是上游引擎，
              平台侧改动不会让它变），这条路径会强制重新拉取。
              <br />
              重建期间该智能体不可用；对话记录与文件数据保留。
              <br />
              与其他智能体共用容器的智能体不支持单独重新部署，需要对宿主智能体操作。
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
                style={submitting ? { opacity: 0.5 } : undefined}
              >
                <Icon.Refresh size={15} />
                {submitting ? '提交中…' : '确认重新部署'}
              </Btn>
            </>
          )}
        </div>
      </div>
    </Modal>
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
          <div style={{ fontSize: 12, color: 'var(--ink-400)' }}>可点击「后台运行」关闭，重建会在后台继续。</div>
        )}
      </div>
    </div>
  )
}
