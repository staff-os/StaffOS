// src/agentos/importAgent/ImportAgentWizard.tsx
// 导入智能体向导：上传 .dca → 解析摘要 → 选工作引擎/集群/规格 → 部署 → 应用人设/技能/记忆。
import { useEffect, useRef, useState } from 'react'
import { Icon } from '../icons'
import { Btn, Modal } from '../primitives'
import { api } from '@/lib/api'
import { useWorkbenchStore } from '@/store/workbench'
import { Step2Runtime } from '../newAgent/Step2Runtime'
import { consumeDeployProgress } from '../newAgent/deployProgress'
import { DEFAULT_SPEC_PRESETS, deriveSlug, emptyWizardData, type WizardData } from '../newAgent/types'

type Phase = 'upload' | 'runtime' | 'progress'
type ProgStatus = 'in_progress' | 'success' | 'failed'

interface BundleSummary {
  format_version: number
  agent: { display_name?: string; label?: string; description?: string }
  skills: { skill_name: string; name?: string; file_count: number }[]
  memory: { path: string; bytes: number }[]
}

export function ImportAgentWizard({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [phase, setPhase] = useState<Phase>('upload')
  const [file, setFile] = useState<File | null>(null)
  const [summary, setSummary] = useState<BundleSummary | null>(null)
  const [data, setData] = useState<WizardData>(emptyWizardData())
  const [error, setError] = useState('')
  const [parsing, setParsing] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [prog, setProg] = useState<{ percent: number; status: ProgStatus; message: string }>({ percent: 0, status: 'in_progress', message: '' })
  const abortRef = useRef<AbortController | null>(null)

  useEffect(() => {
    if (open) {
      setPhase('upload'); setFile(null); setSummary(null); setData(emptyWizardData())
      setError(''); setParsing(false); setSubmitting(false)
      setProg({ percent: 0, status: 'in_progress', message: '' })
    }
  }, [open])

  const patch = (p: Partial<WizardData>) => setData((d) => ({ ...d, ...p }))
  const close = () => { abortRef.current?.abort(); onClose() }

  const onPickFile = async (f: File) => {
    setError(''); setParsing(true); setFile(f)
    try {
      const form = new FormData()
      form.append('file', f)
      const { data: s } = await api.upload<BundleSummary>('/agent-bundles/parse', form)
      setSummary(s)
      // 用包内人设预填名称（label 优先，回退 display_name）。
      const name = (s.agent.label || s.agent.display_name || '导入的智能体').trim()
      setData((d) => ({ ...d, name, description: s.agent.description || '' }))
    } catch (e) {
      setError(e instanceof Error ? e.message : '解析迁移包失败，请确认文件为有效的 .dca 包')
      setFile(null); setSummary(null)
    } finally {
      setParsing(false)
    }
  }

  // 挂共享宿主时集群 / 镜像版本 / 规格都跟随宿主，Step2Runtime 连选都不给选，
  // 再拿它们当放行条件会把按钮永久禁掉
  const canDeploy = !!data.name.trim() && !!data.runtime
    && (data.dedicated !== true || (!!data.imageVersion && !!data.clusterId && !!data.spec))

  const submit = async () => {
    if (!file) { setError('请先上传迁移包'); setPhase('upload'); return }
    if (data.dedicated === true && !data.spec) { setError('请在「工作引擎」选择规格'); setPhase('runtime'); return }
    setSubmitting(true); setError('')
    try {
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
        // null = 没表态，交给后端的默认载体策略。迁移包是整个容器的备份，落到
        // 客居实例时后端只会抽出源自己的工作区，不会覆盖宿主
        dedicated: data.dedicated ?? undefined,
        description: data.description || undefined,
      })
      if (!res.deploy_id || !res.instance_id) {
        await useWorkbenchStore.getState().fetchAvailableInstances().catch(() => {})
        onClose(); return
      }
      await runProgress(res.deploy_id, res.instance_id)
    } catch (e) {
      setError(e instanceof Error ? e.message : '部署失败，请稍后重试')
      setSubmitting(false)
    }
  }

  const runProgress = async (deployId: string, instanceId: string) => {
    setPhase('progress')
    setProg({ percent: 4, status: 'in_progress', message: '正在创建实例…' })
    const ctrl = new AbortController(); abortRef.current = ctrl
    let finalStatus: ProgStatus | undefined; let finalMsg = ''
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
    // running → 应用迁移包（人设/技能/记忆）。
    setProg({ percent: 100, status: 'in_progress', message: '正在应用人设、技能与记忆…' })
    try {
      const form = new FormData()
      form.append('file', file as File)
      const { data: report } = await api.upload<{ skills: { installed: string[]; created: string[]; skipped: string[] }; memory_written: number }>(
        `/instances/${instanceId}/import-bundle`, form,
      )
      const n = report.skills.installed.length
      const mem = report.memory_written
      setProg({ percent: 100, status: 'success', message: `导入完成：已装 ${n} 个技能、写入 ${mem} 个记忆文件。模型/密钥请在该智能体的「模型设置」中另行配置。` })
    } catch (e) {
      setProg({ percent: 100, status: 'failed', message: e instanceof Error ? `实例已创建，但应用迁移包失败：${e.message}` : '应用迁移包失败' })
    }
    await useWorkbenchStore.getState().fetchAvailableInstances().catch(() => {})
  }

  const headerSub = phase === 'progress' ? '导入中' : phase === 'runtime' ? '第 2 步 / 2 · 工作引擎' : '第 1 步 / 2 · 上传迁移包'
  const bigTitle = phase === 'progress'
    ? (prog.status === 'success' ? '导入完成' : prog.status === 'failed' ? '导入失败' : '正在导入')
    : phase === 'runtime' ? '工作引擎' : '上传迁移包'
  const barPercent = phase === 'progress' ? prog.percent : phase === 'runtime' ? 100 : 50
  const barColor = phase === 'progress'
    ? (prog.status === 'success' ? 'var(--ok)' : prog.status === 'failed' ? 'var(--danger)' : 'var(--ink-900)')
    : 'var(--ink-900)'

  return (
    <Modal open={open} onClose={close} width={780}>
      <div style={{ display: 'flex', flexDirection: 'column', height: 'min(660px, 86vh)' }}>
        <div style={{ flex: 'none', display: 'flex', alignItems: 'center', gap: 12, padding: '16px 22px', borderBottom: '1px solid var(--line)' }}>
          <span style={{ width: 36, height: 36, borderRadius: 11, background: 'var(--hover)', color: 'var(--accent)', display: 'inline-flex', alignItems: 'center', justifyContent: 'center', flex: 'none' }}>
            <Icon.Upload size={19} />
          </span>
          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ fontSize: 16, fontWeight: 700, color: 'var(--ink-900)' }}>导入智能体</div>
            <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 1 }}>{headerSub}</div>
          </div>
          <button onClick={close} style={{ border: 'none', background: 'transparent', color: 'var(--ink-400)', padding: 7, borderRadius: 8, cursor: 'pointer', display: 'flex', flex: 'none' }}>
            <Icon.Close size={19} />
          </button>
        </div>

        <div style={{ flex: 'none', padding: '18px 26px 14px' }}>
          <div style={{ display: 'flex', alignItems: 'baseline', justifyContent: 'space-between' }}>
            <div style={{ fontSize: 22, fontWeight: 800, color: 'var(--ink-900)' }}>{bigTitle}</div>
            <div style={{ fontSize: 13, color: 'var(--ink-400)' }}>完成 {barPercent}%</div>
          </div>
          <div style={{ height: 3, borderRadius: 2, background: 'var(--line-2)', marginTop: 10, overflow: 'hidden' }}>
            <div style={{ height: '100%', width: `${barPercent}%`, background: barColor, transition: 'width .25s' }} />
          </div>
        </div>

        <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', overflowX: 'hidden', padding: '8px 26px 22px' }}>
          {phase === 'progress' ? (
            <ProgressView status={prog.status} message={prog.message} />
          ) : phase === 'runtime' ? (
            <Step2Runtime data={data} onChange={patch} />
          ) : (
            <UploadStep
              file={file} summary={summary} parsing={parsing}
              name={data.name} onName={(v) => patch({ name: v })}
              onPick={onPickFile}
            />
          )}
        </div>

        <div style={{ flex: 'none', display: 'flex', alignItems: 'center', gap: 12, padding: '12px 22px', borderTop: '1px solid var(--line)' }}>
          {phase === 'progress' ? (
            <>
              <div style={{ flex: 1 }} />
              {prog.status === 'in_progress'
                ? <Btn variant="ghost" onClick={close}>后台运行</Btn>
                : <Btn variant="primary" onClick={close}>完成</Btn>}
            </>
          ) : phase === 'runtime' ? (
            <>
              <Btn variant="quiet" onClick={() => !submitting && setPhase('upload')}>上一步</Btn>
              {error && <span style={{ flex: 1, fontSize: 12.5, color: 'var(--danger)' }}>{error}</span>}
              <div style={{ flex: error ? 'none' : 1 }} />
              <Btn variant="primary" onClick={() => canDeploy && !submitting && submit()} style={{ opacity: canDeploy && !submitting ? 1 : 0.5 }}>
                {submitting ? '部署中…' : '部署并应用'}
              </Btn>
            </>
          ) : (
            <>
              <span />
              {error && <span style={{ flex: 1, fontSize: 12.5, color: 'var(--danger)' }}>{error}</span>}
              <div style={{ flex: error ? 'none' : 1 }} />
              <Btn variant="primary" onClick={() => summary && setPhase('runtime')} style={{ opacity: summary ? 1 : 0.5 }}>
                下一步：工作引擎
                <Icon.ChevronR size={15} />
              </Btn>
            </>
          )}
        </div>
      </div>
    </Modal>
  )
}

function UploadStep({
  file, summary, parsing, name, onName, onPick,
}: {
  file: File | null
  summary: BundleSummary | null
  parsing: boolean
  name: string
  onName: (v: string) => void
  onPick: (f: File) => void
}) {
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <label style={{
        display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', gap: 8,
        border: '1.5px dashed var(--line)', borderRadius: 14, padding: '32px 16px', cursor: 'pointer',
        color: 'var(--ink-500)', background: 'var(--hover)',
      }}>
        <Icon.Upload size={26} />
        <div style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-700)' }}>
          {file ? file.name : '点击选择迁移包（.dca / .zip）'}
        </div>
        <div style={{ fontSize: 12 }}>{parsing ? '正在解析…' : '导出自其它部署的智能体迁移包'}</div>
        <input
          type="file" accept=".dca,.zip" style={{ display: 'none' }}
          onChange={(e) => { const f = e.target.files?.[0]; if (f) onPick(f) }}
        />
      </label>

      {summary && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          <div>
            <div style={{ fontSize: 12, color: 'var(--ink-400)', marginBottom: 5 }}>新智能体名称</div>
            <input
              value={name} onChange={(e) => onName(e.target.value)}
              placeholder="智能体名称"
              style={{ width: '100%', boxSizing: 'border-box', padding: '9px 12px', fontSize: 13.5, borderRadius: 10, border: '1px solid var(--line)', color: 'var(--ink-900)' }}
            />
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, 1fr)', gap: 10 }}>
            <SummaryStat label="技能" value={`${summary.skills.length} 个`} />
            <SummaryStat label="记忆文件" value={`${summary.memory.length} 个`} />
          </div>
          {summary.skills.length > 0 && (
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
              {summary.skills.map((s) => (
                <span key={s.skill_name} style={{ fontSize: 11, color: 'var(--ink-500)', background: 'var(--hover)', border: '1px solid var(--line-2)', borderRadius: 6, padding: '2px 7px' }}>
                  {s.name || s.skill_name}
                </span>
              ))}
            </div>
          )}
          <div style={{ fontSize: 12, color: 'var(--ink-400)', lineHeight: 1.6 }}>
            迁移包不含模型/密钥配置；导入后请在该智能体的「模型设置」中另行配置。
          </div>
        </div>
      )}
    </div>
  )
}

function SummaryStat({ label, value }: { label: string; value: string }) {
  return (
    <div style={{ border: '1px solid var(--line-2)', borderRadius: 10, padding: '10px 12px' }}>
      <div style={{ fontSize: 11.5, color: 'var(--ink-400)' }}>{label}</div>
      <div style={{ fontSize: 15, fontWeight: 700, color: 'var(--ink-900)', marginTop: 2 }}>{value}</div>
    </div>
  )
}

function ProgressView({ status, message }: { status: ProgStatus; message: string }) {
  const icon = status === 'success' ? <Icon.Check size={30} /> : status === 'failed' ? <Icon.Close size={30} /> : <Icon.Server size={28} />
  const tint = status === 'success' ? 'var(--ok)' : status === 'failed' ? 'var(--danger)' : 'var(--accent)'
  const bg = status === 'success' ? 'var(--ok-bg)' : status === 'failed' ? 'rgba(220,80,80,.1)' : 'var(--hover)'
  return (
    <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', gap: 16, padding: '54px 8px', textAlign: 'center' }}>
      <span style={{ width: 64, height: 64, borderRadius: 18, background: bg, color: tint, display: 'inline-flex', alignItems: 'center', justifyContent: 'center' }}>{icon}</span>
      <div style={{ fontSize: 14, color: 'var(--ink-700)', maxWidth: 460, lineHeight: 1.6 }}>{message || '正在处理…'}</div>
      {status === 'in_progress' && (
        <div style={{ fontSize: 12, color: 'var(--ink-400)' }}>可点击「后台运行」关闭，导入会在后台继续。</div>
      )}
    </div>
  )
}
