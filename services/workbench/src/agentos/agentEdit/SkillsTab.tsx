// SkillsTab.tsx — 技能：已安装技能列表 + 启用/禁用开关 + 「上传技能」/「技能广场」入口。
// - 列表来自 GET /instances/{id}/skills；启用态来自 GET /instances/{id}/skills-config。
// - 开关写 openclaw skills.entries.<skill_name>.enabled（禁用仅停止加载、不删除文件，重启后生效）。
// - 「上传技能」直接选文件 POST /skills/manual-from-zip 安装到当前实例；「技能广场」打开 AddSkillModal。
import { useCallback, useEffect, useRef, useState } from 'react'
import { Icon } from '../icons'
import { Badge, Btn } from '../primitives'
import { api } from '@/lib/api'
import { SkillCard, Switch } from './skills/SkillCard'
import { AddSkillModal } from './skills/AddSkillModal'

export interface SkillItem {
  type: 'hub' | 'emerged'
  skill_name: string
  name: string
  description: string
  file_count: number
  instance_skill?: { status?: string; installed_version?: string; skill_id?: string } | null
  skill?: { id?: string; slug?: string; version?: string; source_registry?: string } | null
}

// 后端 GET /instances/{id}/skill-updates 返回项：来源 registry（如 SkillHub）版本比对结果。
interface SkillUpdate {
  skill_id: string
  slug: string
  name: string
  installed_version?: string | null
  latest_version?: string | null
  has_update: boolean
  source_registry?: string | null
  source_registry_name?: string | null
}

// 后端 POST /instances/{id}/skills/update-all 返回：逐项更新结果。
interface UpdateResult {
  updated: { skill_id: string; slug: string; version?: string }[]
  failed: { skill_id: string; slug: string; reason?: string }[]
  skipped: { skill_id: string; slug: string; reason?: string }[]
}

const STATUS_LABEL: Record<string, string> = {
  installed: '已安装',
  learning: '学习中',
  installing: '学习中',
  learn_failed: '学习失败',
  failed: '失败',
  uninstalling: '卸载中',
  forgetting: '遗忘中',
  forget_failed: '遗忘失败',
  simplified: '已精简',
}
const RUN_STATUS = new Set(['learning', 'installing', 'uninstalling', 'forgetting'])

export function SkillsTab({
  agentId,
  agentName,
  onCountChange,
  readOnly = false,
}: {
  agentId: string
  agentName: string
  onCountChange?: (n: number) => void
  readOnly?: boolean
}) {
  const [skills, setSkills] = useState<SkillItem[]>([])
  const [disabled, setDisabled] = useState<Set<string>>(new Set())
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [note, setNote] = useState('')
  const [modal, setModal] = useState(false)
  const [uploading, setUploading] = useState(false)
  // 版本检测：按 skill_id 索引来源 registry（SkillHub 等）上的可更新信息。
  const [updates, setUpdates] = useState<Record<string, SkillUpdate>>({})
  const [updatingIds, setUpdatingIds] = useState<Set<string>>(new Set())
  const [updatingAll, setUpdatingAll] = useState(false)
  const fileRef = useRef<HTMLInputElement>(null)

  // 后台异步检查已安装技能是否有新版本（独立 try/catch，失败静默，不影响列表）。
  const fetchUpdates = useCallback(() => {
    api
      .get<SkillUpdate[]>(`/instances/${agentId}/skill-updates`)
      .then(({ data }) => {
        const map: Record<string, SkillUpdate> = {}
        for (const u of data || []) {
          if (u.has_update && u.skill_id) map[u.skill_id] = u
        }
        setUpdates(map)
      })
      .catch(() => { /* 版本检测失败不打扰用户 */ })
  }, [agentId])

  const reload = useCallback(() => {
    setLoading(true)
    setError('')
    Promise.all([
      api.get<SkillItem[]>(`/instances/${agentId}/skills`),
      api.get<{ disabled: string[] }>(`/instances/${agentId}/skills-config`),
    ])
      .then(([s, c]) => {
        const items = s.data || []
        setSkills(items)
        setDisabled(new Set(c.data?.disabled || []))
        onCountChange?.(items.length)
        setLoading(false)
        fetchUpdates()
      })
      .catch((e) => {
        setError(e instanceof Error ? e.message : '加载技能失败')
        setLoading(false)
      })
  }, [agentId, onCountChange, fetchUpdates])

  useEffect(() => { reload() }, [reload])

  // geneId → 取技能对应的 skill_id（hub 技能两处任一可得）。
  const geneIdOf = (s: SkillItem): string | undefined =>
    s.skill?.id || s.instance_skill?.skill_id || undefined

  const updatableIds = skills
    .map(geneIdOf)
    .filter((id): id is string => !!id && !!updates[id])

  // 一键更新：geneIds 为空表示更新全部有新版本的技能；轻量刷新，不重启实例。
  const runUpdate = async (geneIds?: string[]) => {
    if (updatingAll || updatingIds.size > 0) return
    if (geneIds && geneIds.length === 0) return
    setError('')
    setNote('')
    if (geneIds) setUpdatingIds(new Set(geneIds))
    else setUpdatingAll(true)
    try {
      const { data } = await api.post<UpdateResult>(
        `/instances/${agentId}/skills/update-all`,
        { skill_ids: geneIds ?? null },
      )
      const ok = data?.updated?.length || 0
      const fail = data?.failed?.length || 0
      setNote(
        fail > 0
          ? `已更新 ${ok} 个技能，${fail} 个失败；重启实例后生效`
          : `已更新 ${ok} 个技能，重启实例后生效`,
      )
      reload()
    } catch (e) {
      setError(e instanceof Error ? e.message : '更新失败')
    } finally {
      setUpdatingIds(new Set())
      setUpdatingAll(false)
    }
  }

  // 上传技能：选择 .zip/.skill 包 → POST skills/manual-from-zip 直接安装到当前实例。
  const onPickFile = async (f: File | undefined) => {
    if (!f) return
    setUploading(true)
    setError('')
    setNote('')
    try {
      const form = new FormData()
      form.append('file', f)
      form.append('instance_id', agentId)
      const { data } = await api.upload<{ name?: string }>(`/skills/manual-from-zip`, form)
      setNote(`已上传并安装「${data?.name || f.name}」，重启实例后生效`)
      reload()
    } catch (e) {
      setError(e instanceof Error ? e.message : '上传失败')
    } finally {
      setUploading(false)
    }
  }

  // 启用/禁用：乐观更新 + PUT skills-config，失败回滚。
  const toggle = (skillName: string) => {
    const next = new Set(disabled)
    if (next.has(skillName)) next.delete(skillName)
    else next.add(skillName)
    const prev = disabled
    setDisabled(next)
    setNote('已更新，重启实例后生效')
    api
      .put<{ disabled: string[] }>(`/instances/${agentId}/skills-config`, { disabled: [...next] })
      .then(({ data }) => setDisabled(new Set(data.disabled || [])))
      .catch((e) => {
        setDisabled(prev)
        setError(e instanceof Error ? e.message : '保存失败')
        setNote('')
      })
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <div style={{ display: 'flex', alignItems: 'flex-start', gap: 12 }}>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 7, fontSize: 13, fontWeight: 600, color: 'var(--ink-700)' }}>
            <Icon.Skill size={15} />
            技能 · {skills.length}
          </div>
          <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 4 }}>
            {readOnly ? '共享而来的智能体，技能列表仅供查看。' : '关闭开关将停用该技能（保留文件，不删除；重启实例后生效）。'}
          </div>
        </div>
        {!readOnly && (
          <>
            <input
              ref={fileRef}
              type="file"
              accept=".zip,.skill,.tar,.tar.gz,.tgz"
              style={{ display: 'none' }}
              onChange={(e) => { void onPickFile(e.target.files?.[0]); e.target.value = '' }}
            />
            {updatableIds.length > 0 && (
              <Btn variant="primary" onClick={() => void runUpdate()}>
                <Icon.Refresh size={15} />
                {updatingAll ? '更新中…' : `全部更新 (${updatableIds.length})`}
              </Btn>
            )}
            <Btn variant="ghost" onClick={() => fileRef.current?.click()}>
              <Icon.Upload size={15} />
              {uploading ? '上传中…' : '上传技能'}
            </Btn>
            <Btn variant="ghost" onClick={() => setModal(true)}>
              <Icon.Plus size={15} />
              技能广场
            </Btn>
          </>
        )}
      </div>

      {note && <div style={{ fontSize: 12, color: 'var(--ok)' }}>{note}</div>}

      {loading ? (
        <Hint text="加载中…" />
      ) : error && skills.length === 0 ? (
        <Hint text={error} danger />
      ) : skills.length === 0 ? (
        <div style={{ padding: '40px 8px', textAlign: 'center' }}>
          <div style={{ fontSize: 13, color: 'var(--ink-400)', marginBottom: 14 }}>该智能体暂无技能</div>
          {!readOnly && (
            <Btn variant="primary" onClick={() => setModal(true)}>
              <Icon.Plus size={15} />
              去技能广场
            </Btn>
          )}
        </div>
      ) : (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(300px, 1fr))', gap: 12 }}>
          {skills.map((s) => {
            const status = s.instance_skill?.status
            const running = status && RUN_STATUS.has(status)
            const geneId = geneIdOf(s)
            const upd = geneId ? updates[geneId] : undefined
            const updatingThis = !!geneId && updatingIds.has(geneId)
            return (
              <SkillCard
                key={s.skill_name}
                seed={s.skill_name}
                name={s.name}
                version={s.instance_skill?.installed_version || s.skill?.version}
                description={s.description}
                meta={
                  <span style={{ display: 'flex', alignItems: 'center', gap: 7, flexWrap: 'wrap' }}>
                    <Badge tone={s.type === 'hub' ? 'default' : 'info'}>{s.type === 'hub' ? '技能市场' : '自习得'}</Badge>
                    {status && status !== 'installed' && (
                      <Badge tone={running ? 'run' : 'default'}>{STATUS_LABEL[status] || status}</Badge>
                    )}
                    {disabled.has(s.skill_name) && <Badge>已停用</Badge>}
                    {upd && <Badge tone="info">可更新 → v{upd.latest_version}</Badge>}
                  </span>
                }
                right={
                  <span style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                    {upd && geneId && !readOnly && (
                      <Btn variant="ghost" size="sm" onClick={() => void runUpdate([geneId])} title={`更新到 v${upd.latest_version}`}>
                        <Icon.Refresh size={14} />
                        {updatingThis ? '更新中…' : '更新'}
                      </Btn>
                    )}
                    <Switch on={!disabled.has(s.skill_name)} onClick={() => toggle(s.skill_name)} disabled={readOnly || !!running} />
                  </span>
                }
              />
            )
          })}
        </div>
      )}

      <AddSkillModal
        open={modal}
        agentId={agentId}
        agentName={agentName}
        initialPane="market"
        installed={skills}
        disabledSet={disabled}
        onToggle={toggle}
        onClose={() => setModal(false)}
        reload={reload}
      />
    </div>
  )
}

function Hint({ text, danger }: { text: string; danger?: boolean }) {
  return <div style={{ padding: '40px 8px', textAlign: 'center', fontSize: 13, color: danger ? 'var(--danger)' : 'var(--ink-400)' }}>{text}</div>
}
