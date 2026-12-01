// SopTab.tsx — SOP 标签页：已安装 SOP 列表 + 卸载 + 「添加 SOP」弹窗。
// - 列表来自 GET /instances/{id}/sops（后端 JOIN InstanceSkill → Skill → Sop）
// - 安装走 POST /sops/{sop_id}/install（复用 Skill 安装管线）
// - 卸载走 POST /instances/{id}/skills/uninstall（复用 Skill 卸载端点，传 skill_id）
import { useCallback, useEffect, useState } from 'react'
import { Icon } from '../icons'
import { Badge, Btn } from '../primitives'
import { api } from '@/lib/api'
import { sopApi, type InstanceSopItem } from '@/admin/api'
import { SkillCard } from './skills/SkillCard'
import { AddSopModal } from './sops/AddSopModal'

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

export function SopTab({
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
  const [sops, setSops] = useState<InstanceSopItem[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [note, setNote] = useState('')
  const [modal, setModal] = useState(false)
  const [uninstalling, setUninstalling] = useState<string | null>(null)

  const reload = useCallback(() => {
    setLoading(true)
    setError('')
    sopApi
      .listInstanceSops(agentId)
      .then(({ data }) => {
        const items = data || []
        setSops(items)
        onCountChange?.(items.length)
        setLoading(false)
      })
      .catch((e) => {
        setError(e instanceof Error ? e.message : '加载 SOP 列表失败')
        setLoading(false)
      })
  }, [agentId, onCountChange])

  useEffect(() => { reload() }, [reload])

  const uninstall = async (sop: InstanceSopItem) => {
    if (uninstalling) return
    setUninstalling(sop.instance_skill_id)
    setError('')
    setNote('')
    try {
      await api.post(`/instances/${agentId}/skills/uninstall`, {
        skill_id: sop.skill_id,
      })
      setNote(`已卸载 SOP「${sop.sop_name}」，重启实例后生效`)
      reload()
    } catch (e) {
      setError(e instanceof Error ? e.message : '卸载失败')
    } finally {
      setUninstalling(null)
    }
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <div style={{ display: 'flex', alignItems: 'flex-start', gap: 12 }}>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 7, fontSize: 13, fontWeight: 600, color: 'var(--ink-700)' }}>
            <Icon.ClipboardList size={15} />
            SOP · {sops.length}
          </div>
          <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 4 }}>
            {readOnly ? '共享而来的智能体，SOP 列表仅供查看。' : 'SOP（标准操作流程）让 AI 员工按流程做事。安装后重启实例生效。'}
          </div>
        </div>
        {!readOnly && (
          <Btn variant="ghost" onClick={() => setModal(true)}>
            <Icon.Plus size={15} />
            添加 SOP
          </Btn>
        )}
      </div>

      {note && <div style={{ fontSize: 12, color: 'var(--ok)' }}>{note}</div>}
      {error && <div style={{ fontSize: 12, color: 'var(--danger)' }}>{error}</div>}

      {loading ? (
        <Hint text="加载中…" />
      ) : sops.length === 0 ? (
        <div style={{ padding: '40px 8px', textAlign: 'center' }}>
          <div style={{ fontSize: 13, color: 'var(--ink-400)', marginBottom: 14 }}>
            该智能体暂无 SOP
          </div>
          {!readOnly && (
            <Btn variant="primary" onClick={() => setModal(true)}>
              <Icon.Plus size={15} />
              添加 SOP
            </Btn>
          )}
        </div>
      ) : (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(300px, 1fr))', gap: 12 }}>
          {sops.map((sop) => {
            const running = RUN_STATUS.has(sop.status)
            return (
              <SkillCard
                key={sop.instance_skill_id}
                seed={sop.sop_slug}
                name={sop.sop_name}
                version={`v${sop.version}`}
                description={sop.sop_description || ''}
                meta={
                  <span style={{ display: 'flex', alignItems: 'center', gap: 7, flexWrap: 'wrap' }}>
                    <Badge tone="info">SOP</Badge>
                    {sop.status !== 'installed' && (
                      <Badge tone={running ? 'run' : 'default'}>{STATUS_LABEL[sop.status] || sop.status}</Badge>
                    )}
                  </span>
                }
                right={
                  !readOnly ? (
                    <Btn
                      variant="ghost"
                      size="sm"
                      onClick={() => void uninstall(sop)}
                      disabled={!!uninstalling}
                    >
                      <Icon.Trash size={14} />
                      {uninstalling === sop.instance_skill_id ? '卸载中…' : '卸载'}
                    </Btn>
                  ) : undefined
                }
              />
            )
          })}
        </div>
      )}

      <AddSopModal
        open={modal}
        agentId={agentId}
        agentName={agentName}
        installed={sops}
        onClose={() => setModal(false)}
        reload={reload}
      />
    </div>
  )
}

function Hint({ text, danger }: { text: string; danger?: boolean }) {
  return <div style={{ padding: '40px 8px', textAlign: 'center', fontSize: 13, color: danger ? 'var(--danger)' : 'var(--ink-400)' }}>{text}</div>
}
