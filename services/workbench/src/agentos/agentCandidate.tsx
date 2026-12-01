// agentCandidate.tsx — 「一位候选 AI 员工」的行渲染。
// 分诊卡与调度确认卡都要列候选，两边各画一遍必然渐渐长歪，所以放在这里共用。
import { Icon } from './icons'
import { Avatar, Badge } from './primitives'
import type { Agent } from './data'

/** 候选员工的最小形状。后端 triage / dispatch 两条链路给的字段一致。 */
export interface AgentCandidate {
  instance_id: string
  name: string
  description: string
  summary: string
  online: boolean
}

function agentOf(agents: Agent[], instanceId: string): Agent | undefined {
  return agents.find((a) => a.id === instanceId)
}

export function CandidateRow({
  candidate,
  agents,
  selected,
  isCoordinator,
  onToggle,
  onSetCoordinator,
}: {
  candidate: AgentCandidate
  agents: Agent[]
  selected: boolean
  isCoordinator: boolean
  onToggle?: () => void
  onSetCoordinator?: () => void
}) {
  const ag = agentOf(agents, candidate.instance_id)
  return (
    <div
      onClick={onToggle}
      style={{
        display: 'flex', alignItems: 'flex-start', gap: 10, padding: '10px 12px',
        borderRadius: 10, border: `1px solid ${selected ? 'var(--ink-300)' : 'var(--line-2)'}`,
        background: selected ? 'var(--hover)' : '#fff',
        cursor: onToggle ? 'pointer' : 'default', minWidth: 0,
      }}
    >
      {ag ? <Avatar agent={ag} size={30} radius={9} /> : <Icon.Agent size={30} />}
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 7, flexWrap: 'wrap' }}>
          <span style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-900)' }}>
            {candidate.name}
          </span>
          {isCoordinator && <Badge tone="info">负责人</Badge>}
          {!candidate.online && <Badge>离线</Badge>}
        </div>
        <div
          style={{
            fontSize: 12, color: 'var(--ink-500)', marginTop: 3, lineHeight: 1.5,
            display: '-webkit-box', WebkitLineClamp: 2, WebkitBoxOrient: 'vertical', overflow: 'hidden',
          }}
        >
          {candidate.summary || candidate.description || '暂无能力说明'}
        </div>
      </div>
      {selected && onSetCoordinator && !isCoordinator && (
        <button
          onClick={(e) => { e.stopPropagation(); onSetCoordinator() }}
          title="设为负责人"
          style={{
            border: '1px solid var(--line-2)', background: '#fff', borderRadius: 8,
            padding: '3px 8px', fontSize: 11.5, color: 'var(--ink-600)', cursor: 'pointer', flex: 'none',
          }}
        >
          设为负责人
        </button>
      )}
    </div>
  )
}

/** 把本地员工降级成候选形状：自动分派整条链路挂掉时也要有人可点。 */
export function asCandidate(agent: Agent): AgentCandidate {
  return {
    instance_id: agent.id,
    name: agent.name,
    description: agent.tagline || '',
    summary: agent.desc || '',
    online: true,
  }
}
