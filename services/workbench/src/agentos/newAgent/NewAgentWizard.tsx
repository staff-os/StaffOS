// NewAgentWizard.tsx — 新建智能体向导：选模板 / 基础信息 / 工作引擎 / 技能 / 知识库。
// 壳层：步骤指示 + 进度条 + 内容路由 + footer 导航。提交后切到弹窗内部署进度（SSE）。
// 走模板创建时「技能」步会被跳过：技能由后端部署流水线按模板 spec 安装，前端不再逐个装。
// 模板 + 快速模式再压到两步（选模板 / 基础信息），工作引擎取默认值（quickDefaults.ts）。
//
// **没有「大模型」步**：凭据与模型白名单统一由管理员在管理端「模型」维护，创建时
// 不带 llm_configs，后端按组织级配置补齐（见后端 _resolve_effective_llm_configs）。
// 此前这一步会自动预置一条组织默认供应商并打上 is_default，用户勾的模型只是往清单里
// 加一行、并不改默认，结果实例实际用的是预置那条 —— 与用户所见不符。
import { useEffect, useRef, useState } from 'react'
import { Icon } from '../icons'
import { Btn, Modal } from '../primitives'
import { api } from '@/lib/api'
import { useWorkbenchStore } from '@/store/workbench'
import { Step0Template } from './Step0Template'
import { Step1Identity } from './Step1Identity'
import { Step2Runtime } from './Step2Runtime'
import { Step4Skills } from './Step4Skills'
import { Step5Knowledge } from './Step5Knowledge'
import { QuickSummary } from './QuickSummary'
import { useQuickDefaults } from './quickDefaults'
import { consumeDeployProgress } from './deployProgress'
import { DEFAULT_SPEC_PRESETS, deriveSlug, emptyWizardData, type WizardData } from './types'

type StepKey = 'template' | 'identity' | 'runtime' | 'skills' | 'knowledge'
type ProgStatus = 'in_progress' | 'success' | 'failed'

// 「下一步」文案由下一步的 label 推出，不再写死 —— 模板模式会抽掉「技能」步，
// 写死的文案会指向一个不存在的步骤。
const ALL_STEPS: { key: StepKey; label: string }[] = [
  { key: 'template', label: '选模板' },
  { key: 'identity', label: '基础信息' },
  { key: 'runtime', label: '工作引擎' },
  { key: 'skills', label: '技能' },
  { key: 'knowledge', label: '知识库' },
]

export function NewAgentWizard({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [step, setStep] = useState(0)
  const [data, setData] = useState<WizardData>(emptyWizardData())
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState('')
  const [phase, setPhase] = useState<'form' | 'progress'>('form')
  const [prog, setProg] = useState<{ percent: number; status: ProgStatus; message: string }>({ percent: 0, status: 'in_progress', message: '' })
  const abortRef = useRef<AbortController | null>(null)

  useEffect(() => {
    if (open) {
      setStep(0)
      setData(emptyWizardData())
      setSubmitting(false)
      setError('')
      setPhase('form')
      setProg({ percent: 0, status: 'in_progress', message: '' })
    }
  }, [open])

  const patch = (p: Partial<WizardData>) => setData((d) => ({ ...d, ...p }))

  // 模板模式抽掉「技能」步：技能由后端按 spec 安装，前端再让用户勾一遍只会装重。
  // 快速模式再抽掉「工作引擎 / 知识库」，这两项由 useQuickDefaults 取默认值。
  const isQuick = data.mode === 'template' && data.flow === 'quick'
  const steps = isQuick
    ? ALL_STEPS.filter((s) => s.key === 'template' || s.key === 'identity')
    : data.mode === 'template'
      ? ALL_STEPS.filter((s) => s.key !== 'skills')
      : ALL_STEPS
  // 切换模式会缩短步骤表，用未夹紧的 step 索引会越界（nextLabel 取 steps[step+1]）。
  const idx = Math.min(step, steps.length - 1)
  const cur = steps[idx]
  const stepPercent = Math.round(((idx + 1) / steps.length) * 100)
  const isLast = idx === steps.length - 1
  const nextLabel = isLast ? '' : `下一步：${steps[idx + 1].label}`

  const quick = useQuickDefaults(isQuick, data, patch)

  const canNext = (() => {
    if (cur.key === 'identity') return !!data.name.trim() && (!isQuick || quick.status === 'ready')
    // 共享宿主模式下镜像版本与集群都跟随宿主，前端这两个值是空的也照样能建
    if (cur.key === 'runtime') {
      if (!data.runtime) return false
      return !data.dedicated || (!!data.imageVersion && !!data.clusterId)
    }
    return true
  })()

  const close = () => {
    abortRef.current?.abort()
    onClose()
  }

  const goNext = () => {
    if (!canNext || submitting) return
    if (isLast) { void submit(); return }
    setStep((s) => Math.min(s + 1, steps.length - 1))
  }

  const submit = async () => {
    // 规格只对独占容器有意义：共享宿主里的智能体不占独立 CPU/内存/磁盘
    if (data.dedicated && !data.spec) {
      if (isQuick) {
        setError(quick.error || '默认配置尚未就绪，请稍候或改用自定义配置')
        return
      }
      setError('请先在「工作引擎」步骤选择规格')
      setStep(steps.findIndex((s) => s.key === 'runtime'))
      return
    }
    setSubmitting(true)
    setError('')
    try {
      // 共享模式下没选过规格，随便带一档占位 —— 后端走 attach 分支时把这几项一律置 0
      const sp = data.spec ?? DEFAULT_SPEC_PRESETS[0]
      const { data: res } = await api.post<{ deploy_id?: string; instance_id?: string }>('/deploy', {
        name: data.name.trim(),
        slug: deriveSlug(data.name),
        cluster_id: data.clusterId,
        image_version: data.imageVersion,
        replicas: 1,
        cpu_request: sp.cpu_request, cpu_limit: sp.cpu_limit,
        mem_request: sp.mem_request, mem_limit: sp.mem_limit,
        quota_cpu: sp.quota_cpu, quota_mem: sp.quota_mem,
        storage_size: `${data.storageGi}Gi`,
        pvc_access_mode: 'ReadWriteOnce',
        runtime: data.runtime,
        // 上面这几项资源参数只在独占时生效；共享模式下后端一律照抄宿主。
        // null = 用户没表态，不带这个字段，载体由后端的默认策略决定
        dedicated: data.dedicated ?? undefined,
        description: data.description || undefined,
        // 不带 llm_configs：模型走组织级配置，由后端补齐。
        template_id: data.mode === 'template' ? data.templateId : undefined,
      })
      // 3. 头像/描述/风格（名称已随 deploy 落库）。头像仅手填 http(s) URL 回写。
      if (res.instance_id) {
        const avatar = data.avatarUrl.trim()
        await api.patch(`/instances/${res.instance_id}/agent-profile`, {
          description: data.description || undefined,
          style: data.style || undefined,
          avatar_url: /^https?:\/\//i.test(avatar) ? avatar : undefined,
        }).catch(() => {})
      }
      // 4. 无 deploy_id：无法跟踪进度，直接刷新关闭。
      if (!res.deploy_id || !res.instance_id) {
        await useWorkbenchStore.getState().fetchAvailableInstances()
        onClose()
        return
      }
      // 5. 弹窗内进度（SSE）→ 成功后逐个安装所选技能。
      await runProgress(res.deploy_id, res.instance_id)
    } catch (e) {
      setError(e instanceof Error ? e.message : '创建失败，请稍后重试')
      setSubmitting(false)
    }
  }

  const runProgress = async (deployId: string, instanceId: string) => {
    setPhase('progress')
    setProg({ percent: 4, status: 'in_progress', message: '正在创建实例…' })
    const ctrl = new AbortController()
    abortRef.current = ctrl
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
          if (ev.status === 'failed') finalMsg = ev.message || '部署失败'
        }
      }, ctrl.signal)
    } catch {
      if (!ctrl.signal.aborted) { finalStatus = 'failed'; finalMsg = '部署进度连接中断，请到列表查看实例状态' }
    }
    if (ctrl.signal.aborted) return

    if (finalStatus === 'failed') {
      setProg({ percent: 100, status: 'failed', message: finalMsg || '部署失败' })
      await useWorkbenchStore.getState().fetchAvailableInstances().catch(() => {})
      return
    }

    // 成功 → 安装所选基础技能（逐个，单个失败不阻断）。
    // 模板模式下 skillSlugs 为空：技能与人设都由后端流水线的「应用模板配置」阶段处理。
    setProg({ percent: 100, status: 'in_progress', message: data.skillSlugs.length ? '正在安装基础技能…' : '即将完成…' })
    for (const slug of data.skillSlugs) {
      setProg((p) => ({ ...p, message: `正在安装技能：${slug}` }))
      await api.post(`/instances/${instanceId}/skills/install`, { skill_slug: slug }).catch(() => {})
    }
    // 关联所选知识库（与技能安装一致：失败不阻断创建，可事后在知识库页补）。
    if (data.kbIds.length) {
      setProg((p) => ({ ...p, message: '正在关联知识库…' }))
      await api.put(`/instances/${instanceId}/knowledge-bases`, { kb_ids: data.kbIds }).catch(() => {})
    }
    await useWorkbenchStore.getState().fetchAvailableInstances().catch(() => {})
    setProg({ percent: 100, status: 'success', message: '创建完成，智能体已就绪。' })
  }

  const headerSub = phase === 'progress' ? '创建中' : `第 ${idx + 1} 步 / ${steps.length} · ${cur.label}`
  const bigTitle = phase === 'progress'
    ? (prog.status === 'success' ? '创建完成' : prog.status === 'failed' ? '创建失败' : '正在创建')
    : cur.label
  const barPercent = phase === 'progress' ? prog.percent : stepPercent
  const barColor = phase === 'progress'
    ? (prog.status === 'success' ? 'var(--ok)' : prog.status === 'failed' ? 'var(--danger)' : 'var(--ink-900)')
    : 'var(--ink-900)'

  return (
    <Modal open={open} onClose={close} width={780}>
      <div style={{ display: 'flex', flexDirection: 'column', height: 'min(660px, 86vh)' }}>
        {/* header */}
        <div style={{ flex: 'none', display: 'flex', alignItems: 'center', gap: 12, padding: '16px 22px', borderBottom: '1px solid var(--line)' }}>
          <span style={{ width: 36, height: 36, borderRadius: 11, background: 'var(--hover)', color: 'var(--accent)', display: 'inline-flex', alignItems: 'center', justifyContent: 'center', flex: 'none' }}>
            <Icon.Sparkle size={19} />
          </span>
          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ fontSize: 16, fontWeight: 700, color: 'var(--ink-900)' }}>新建智能体</div>
            <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 1 }}>{headerSub}</div>
          </div>
          <button onClick={close} style={{ border: 'none', background: 'transparent', color: 'var(--ink-400)', padding: 7, borderRadius: 8, cursor: 'pointer', display: 'flex', flex: 'none' }}>
            <Icon.Close size={19} />
          </button>
        </div>

        {/* title + progress */}
        <div style={{ flex: 'none', padding: '18px 26px 14px' }}>
          <div style={{ display: 'flex', alignItems: 'baseline', justifyContent: 'space-between' }}>
            <div style={{ fontSize: 22, fontWeight: 800, color: 'var(--ink-900)' }}>{bigTitle}</div>
            <div style={{ fontSize: 13, color: 'var(--ink-400)' }}>完成 {barPercent}%</div>
          </div>
          <div style={{ height: 3, borderRadius: 2, background: 'var(--line-2)', marginTop: 10, overflow: 'hidden' }}>
            <div style={{ height: '100%', width: `${barPercent}%`, background: barColor, transition: 'width .25s' }} />
          </div>
        </div>

        {/* body */}
        <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', overflowX: 'hidden', padding: '8px 26px 22px' }}>
          {phase === 'progress' ? (
            <ProgressView status={prog.status} message={prog.message} />
          ) : (
            <>
              {cur.key === 'template' && <Step0Template data={data} onChange={patch} />}
              {cur.key === 'identity' && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
                  <Step1Identity data={data} onChange={patch} />
                  {isQuick && <QuickSummary quick={quick} onSwitchToFull={() => patch({ flow: 'full' })} />}
                </div>
              )}
              {cur.key === 'runtime' && <Step2Runtime data={data} onChange={patch} />}
              {cur.key === 'skills' && <Step4Skills data={data} onChange={patch} />}
              {cur.key === 'knowledge' && <Step5Knowledge data={data} onChange={patch} />}
            </>
          )}
        </div>

        {/* footer */}
        <div style={{ flex: 'none', display: 'flex', alignItems: 'center', gap: 12, padding: '12px 22px', borderTop: '1px solid var(--line)' }}>
          {phase === 'progress' ? (
            <>
              <div style={{ flex: 1 }} />
              {prog.status === 'in_progress' ? (
                <Btn variant="ghost" onClick={close}>后台运行</Btn>
              ) : (
                <Btn variant="primary" onClick={close}>完成</Btn>
              )}
            </>
          ) : (
            <>
              {step > 0 ? (
                <Btn variant="quiet" onClick={() => !submitting && setStep((s) => Math.max(0, s - 1))}>上一步</Btn>
              ) : (
                <span />
              )}
              {error && <span style={{ flex: 1, fontSize: 12.5, color: 'var(--danger)' }}>{error}</span>}
              <div style={{ flex: error ? 'none' : 1 }} />
              <Btn variant="primary" onClick={goNext} style={{ opacity: canNext && !submitting ? 1 : 0.5 }}>
                {isLast ? (submitting ? '创建中…' : '完成并启动') : nextLabel}
                {!isLast && <Icon.ChevronR size={15} />}
              </Btn>
            </>
          )}
        </div>
      </div>
    </Modal>
  )
}

function ProgressView({ status, message }: { status: ProgStatus; message: string }) {
  const icon = status === 'success' ? <Icon.Check size={30} /> : status === 'failed' ? <Icon.Close size={30} /> : <Icon.Server size={28} />
  const tint = status === 'success' ? 'var(--ok)' : status === 'failed' ? 'var(--danger)' : 'var(--accent)'
  const bg = status === 'success' ? 'var(--ok-bg)' : status === 'failed' ? 'rgba(220,80,80,.1)' : 'var(--hover)'
  return (
    <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', gap: 16, padding: '54px 8px', textAlign: 'center' }}>
      <span style={{ width: 64, height: 64, borderRadius: 18, background: bg, color: tint, display: 'inline-flex', alignItems: 'center', justifyContent: 'center' }}>
        {icon}
      </span>
      <div style={{ fontSize: 14, color: 'var(--ink-700)', maxWidth: 460, lineHeight: 1.6 }}>{message || '正在处理…'}</div>
      {status === 'in_progress' && (
        <div style={{ fontSize: 12, color: 'var(--ink-400)' }}>可点击「后台运行」关闭，创建会在后台继续，就绪后出现在智能体列表。</div>
      )}
    </div>
  )
}
