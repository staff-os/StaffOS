// EngineTab.tsx — 工作引擎：展示当前引擎与镜像版本，可切换到其他已发布版本，
// 也可以按当前版本重新部署一次。
// 版本目录 GET /engine-versions?runtime=；升级 POST /instances/{id}/engine-version；
// 重新部署 POST /instances/{id}/rebuild。两条路都返回 deploy_id，复用
// consumeDeployProgress 内联展示进度。
//
// 为什么「重新部署」要单独一个按钮而不是让版本列表能选中当前版本：镜像 tag 跟的是
// 上游引擎版本，平台侧的 bridge 改了 tag 照旧，于是「换个版本」和「同一个版本重来
// 一次」是两件不同的事，混在一个按钮里说不清用户到底要哪个。
import { useEffect, useRef, useState } from 'react'
import { Icon } from '../icons'
import { Btn } from '../primitives'
import { api } from '@/lib/api'
import { useWorkbenchStore } from '@/store/workbench'
import { consumeDeployProgress } from '../newAgent/deployProgress'
import type { EngineItem, EngineVersionItem } from '../newAgent/types'

interface InstanceBrief {
  runtime?: string
  image_version: string
  status: string
  is_guest?: boolean
}

type Phase = 'idle' | 'upgrading' | 'done' | 'failed'

export function EngineTab({ agentId }: { agentId: string }) {
  const [inst, setInst] = useState<InstanceBrief | null>(null)
  const [engine, setEngine] = useState<EngineItem | null>(null)
  const [versions, setVersions] = useState<EngineVersionItem[]>([])
  const [picked, setPicked] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [reloadKey, setReloadKey] = useState(0)

  const [confirmRedeploy, setConfirmRedeploy] = useState(false)
  const [phase, setPhase] = useState<Phase>('idle')
  const [percent, setPercent] = useState(0)
  const [progMsg, setProgMsg] = useState('')
  const abortRef = useRef<AbortController | null>(null)

  useEffect(() => () => abortRef.current?.abort(), [])

  useEffect(() => {
    let alive = true
    setLoading(true); setError(''); setPicked('')
    api
      .get<InstanceBrief>(`/instances/${agentId}`)
      .then(async ({ data }) => {
        if (!alive) return
        setInst(data)
        const runtime = data.runtime || 'openclaw'
        const [vs, engs] = await Promise.all([
          api.get<EngineVersionItem[]>(`/engine-versions?runtime=${encodeURIComponent(runtime)}`)
            .then((r) => r.data || []).catch(() => []),
          api.get<EngineItem[]>('/engines').then((r) => r.data || []).catch(() => []),
        ])
        if (!alive) return
        setVersions(vs)
        setEngine(engs.find((e) => e.runtime_id === runtime) || null)
        setLoading(false)
      })
      .catch((e) => {
        if (!alive) return
        setError(e instanceof Error ? e.message : '加载工作引擎信息失败')
        setLoading(false)
      })
    return () => { alive = false }
  }, [agentId, reloadKey])

  /** 触发一次部署并跟进度到底。`start` 负责发请求并返回 deploy_id。 */
  const runDeploy = async (
    start: () => Promise<string>,
    labels: { pending: string; done: string; failed: string },
  ) => {
    setPhase('upgrading'); setError(''); setPercent(4); setProgMsg(labels.pending)
    let deployId: string
    try {
      deployId = await start()
    } catch (e) {
      setPhase('failed')
      setProgMsg(e instanceof Error ? e.message : `${labels.failed}，请稍后重试`)
      return
    }

    if (!deployId) {
      setPhase('done'); setPercent(100); setProgMsg('已触发，稍后刷新查看结果')
      setReloadKey((k) => k + 1)
      void useWorkbenchStore.getState().fetchAvailableInstances()
      return
    }

    const ctrl = new AbortController()
    abortRef.current = ctrl
    let failedMsg = ''
    let succeeded = false
    try {
      await consumeDeployProgress(deployId, (ev) => {
        setPercent((p) => (typeof ev.percent === 'number' ? ev.percent : p))
        if (ev.message) setProgMsg(ev.message)
        if (ev.status === 'success') succeeded = true
        if (ev.status === 'failed') failedMsg = ev.message || labels.failed
      }, ctrl.signal)
    } catch {
      if (!ctrl.signal.aborted) failedMsg = '进度连接中断，请稍后刷新查看引擎版本'
    }
    if (ctrl.signal.aborted) return

    if (failedMsg || !succeeded) {
      setPhase('failed'); setProgMsg(failedMsg || labels.failed)
      return
    }
    setPhase('done'); setPercent(100); setProgMsg(labels.done)
    setReloadKey((k) => k + 1)
    void useWorkbenchStore.getState().fetchAvailableInstances()
  }

  const upgrade = () => {
    if (!picked || phase === 'upgrading' || picked === inst?.image_version) return
    void runDeploy(
      async () => {
        const { data } = await api.post<{ deploy_id?: string; image_version?: string }>(
          `/instances/${agentId}/engine-version`,
          { image_tag: picked },
        )
        return data.deploy_id || ''
      },
      { pending: '正在更新工作引擎版本…', done: '工作引擎版本已更新', failed: '更新失败' },
    )
  }

  const redeploy = () => {
    if (phase === 'upgrading') return
    setConfirmRedeploy(false)
    void runDeploy(
      async () => {
        // force_pull 后端默认 True，这里显式带上，读代码的人不用去翻后端默认值。
        const { data } = await api.post<{ deploy_id?: string }>(
          `/instances/${agentId}/rebuild`,
          { force_pull: true },
        )
        return data.deploy_id || ''
      },
      { pending: '正在重新拉取镜像并重建容器…', done: '已按当前版本重新部署', failed: '重新部署失败' },
    )
  }

  if (loading) {
    return <div style={{ padding: '40px 8px', textAlign: 'center', fontSize: 13, color: 'var(--ink-400)' }}>加载中…</div>
  }

  if (!inst) {
    return (
      <div style={{ padding: '32px 8px', display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 12 }}>
        <span style={{ fontSize: 13, color: 'var(--danger)' }}>{error || '加载工作引擎信息失败'}</span>
        <Btn variant="quiet" onClick={() => setReloadKey((k) => k + 1)}>重试</Btn>
      </div>
    )
  }

  const busy = phase === 'upgrading'
  const canUpgrade = !!picked && picked !== inst.image_version && !busy

  // 客居智能体跑的是宿主容器里的那一个引擎，换版本得整个宿主一起换（后端也会拒）。
  // 这里只读展示，把「怎么升」指到管理员那边，别让用户点一个注定失败的按钮。
  if (inst.is_guest) {
    return (
      <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
        <div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 7, fontSize: 13, fontWeight: 600, color: 'var(--ink-700)' }}>
            <Icon.Server size={15} />
            工作引擎
          </div>
          <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 4, lineHeight: 1.7 }}>
            该智能体与其他智能体共用一个容器，自己没有独立容器，因此既不能单独切换版本，
            也不能单独重新部署。
            <br />
            需要更新时，请管理员对<b>宿主智能体</b>执行重新部署或版本切换——同容器的全部
            智能体会一起更新。
          </div>
        </div>

        <div style={{ display: 'flex', gap: 28, padding: '12px 14px', border: '1px solid var(--line-2)', borderRadius: 12 }}>
          <Meta label="当前引擎" value={engine?.display_name || inst.runtime || '-'} />
          <Meta label="当前版本" value={inst.image_version} mono />
        </div>
      </div>
    )
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 7, fontSize: 13, fontWeight: 600, color: 'var(--ink-700)' }}>
          <Icon.Server size={15} />
          工作引擎
        </div>
        <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 4 }}>
          选择一个已发布的引擎版本，智能体将重新部署并切换到该版本，对话记录与文件数据保留。
        </div>
      </div>

      <div style={{ display: 'flex', gap: 28, alignItems: 'center', padding: '12px 14px', border: '1px solid var(--line-2)', borderRadius: 12 }}>
        <Meta label="当前引擎" value={engine?.display_name || inst.runtime || '-'} />
        <Meta label="当前版本" value={inst.image_version} mono />
        <div style={{ marginLeft: 'auto' }}>
          <Btn
            variant="ghost"
            size="sm"
            onClick={() => setConfirmRedeploy(true)}
            title="按当前版本重新拉取镜像并重建容器"
            style={busy ? { opacity: 0.5, cursor: 'not-allowed' } : undefined}
          >
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
              <Icon.Refresh size={13} />
              重新部署
            </span>
          </Btn>
        </div>
      </div>

      {confirmRedeploy && (
        <div style={{ padding: '12px 14px', border: '1px solid var(--line-2)', borderRadius: 12, background: 'var(--rail)' }}>
          <div style={{ fontSize: 12.5, lineHeight: 1.8, color: 'var(--ink-600)' }}>
            将按当前版本 <span className="mono">{inst.image_version}</span> 重新拉取镜像并重建容器。
            <br />
            版本号相同时镜像内容也可能已经更新，这条路径会强制重新拉取。
            <br />
            重建期间该智能体不可用；对话记录与文件数据保留。
          </div>
          <div style={{ display: 'flex', gap: 8, marginTop: 10 }}>
            <Btn variant="primary" size="sm" onClick={redeploy}>确认重新部署</Btn>
            <Btn variant="ghost" size="sm" onClick={() => setConfirmRedeploy(false)}>取消</Btn>
          </div>
        </div>
      )}

      {versions.length === 0 ? (
        <div style={{ fontSize: 12.5, color: 'var(--ink-400)' }}>暂无可用的引擎版本，请联系管理员在组织设置中发布。</div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          {versions.map((v) => {
            const isCurrent = v.image_tag === inst.image_version
            const on = picked === v.image_tag
            return (
              <button
                key={v.id}
                onClick={() => { if (!isCurrent && !busy) setPicked(v.image_tag) }}
                style={{
                  textAlign: 'left',
                  padding: '10px 12px',
                  borderRadius: 11,
                  border: '1px solid',
                  borderColor: on ? 'var(--accent)' : 'var(--line-2)',
                  background: on ? 'var(--ok-bg)' : '#fff',
                  cursor: isCurrent || busy ? 'not-allowed' : 'pointer',
                  opacity: isCurrent ? 0.6 : 1,
                }}
              >
                <span style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                  <span className="mono" style={{ fontSize: 12.5, color: 'var(--ink-900)' }}>{v.image_tag}</span>
                  {isCurrent && <Tag text="当前" />}
                  {v.is_default && <Tag text="默认" accent />}
                </span>
                {v.release_notes && (
                  <span style={{ display: 'block', fontSize: 11.5, color: 'var(--ink-500)', lineHeight: 1.5, marginTop: 4 }}>
                    {v.release_notes}
                  </span>
                )}
              </button>
            )
          })}
        </div>
      )}

      {phase !== 'idle' && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
          <div style={{ height: 6, borderRadius: 3, background: 'var(--hover)', overflow: 'hidden' }}>
            <div
              style={{
                height: '100%',
                width: `${percent}%`,
                background: phase === 'failed' ? 'var(--danger)' : 'var(--accent)',
                transition: 'width .3s',
              }}
            />
          </div>
          <span style={{ fontSize: 12.5, color: phase === 'failed' ? 'var(--danger)' : 'var(--ink-500)' }}>{progMsg}</span>
        </div>
      )}

      <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
        <Btn variant="primary" onClick={upgrade} style={canUpgrade ? undefined : { opacity: 0.5, cursor: 'not-allowed' }}>
          {busy ? '更新中…' : '更新版本'}
        </Btn>
        {error && <span style={{ fontSize: 12.5, color: 'var(--danger)' }}>{error}</span>}
      </div>
    </div>
  )
}

function Meta({ label, value, mono }: { label: string; value: string; mono?: boolean }) {
  return (
    <div>
      <div style={{ fontSize: 11.5, color: 'var(--ink-400)' }}>{label}</div>
      <div className={mono ? 'mono' : undefined} style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-900)', marginTop: 3 }}>
        {value}
      </div>
    </div>
  )
}

function Tag({ text, accent }: { text: string; accent?: boolean }) {
  return (
    <span
      style={{
        fontSize: 10,
        padding: '1px 6px',
        borderRadius: 4,
        background: accent ? 'var(--ok-bg)' : 'var(--hover)',
        color: accent ? 'var(--accent)' : 'var(--ink-600)',
      }}
    >
      {text}
    </span>
  )
}
