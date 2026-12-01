// agentStatus.tsx — AI 员工「现在能不能对话」的统一呈现。
//
// 智能体列表、会话列表、切换 Agent 弹窗都要画同一件事。各画一份必然渐渐长歪：
// 一边把 connecting 画成绿的、一边画成红的，用户看两屏得到两个结论。所以颜色、
// 文案、判定全部收在这里，调用方只传状态。
//
// 状态本身来自后端 `/workbench/instances/connection-statuses`，与进了会话之后
// 锁输入框用的那条单实例接口同源（见 workbench_service.derive_connection_status）。
import type { CSSProperties } from 'react'
import { Avatar } from './primitives'
import type { Agent, AgentAvailability } from './data'

interface StatusMeta {
  /** 列表里那一小段文字。短，因为它要跟名字挤在一行。 */
  label: string
  color: string
  bg: string
  /** 悬停解释：为什么是这个状态、用户能做什么。 */
  hint: string
  /** 呼吸动画。只给「正在启动」——它是会变的，静态的点看不出这一点。 */
  pulse?: boolean
}

const META: Record<Exclude<AgentAvailability, 'unknown'>, StatusMeta> = {
  ready: {
    label: '可对话',
    color: 'var(--ok)',
    bg: 'var(--ok-bg)',
    hint: '已就位，可以直接对话',
  },
  connecting: {
    label: '启动中',
    color: 'var(--run)',
    bg: 'var(--run-bg)',
    hint: '正在启动或重启，稍等片刻即可对话',
    pulse: true,
  },
  offline: {
    label: '不可用',
    color: 'var(--danger)',
    bg: 'var(--danger-bg)',
    hint: '当前不可用，无法对话。请到 AI 员工管理里检查实例状态',
  },
}

/** 拿不到状态时不编一个出来：宁可不画，也不要拿灰点冒充「离线」。 */
export function statusMeta(status: AgentAvailability | undefined): StatusMeta | null {
  if (!status || status === 'unknown') return null
  return META[status]
}

/** 这位员工现在发消息会不会直接被打回。用于按钮的禁用与二次提示。 */
export function isConversable(status: AgentAvailability | undefined): boolean {
  return status !== 'offline'
}

/** 纯状态点。挂在头像角上或跟在名字后面。 */
export function AgentStatusDot({
  status,
  size = 8,
  /** 叠在头像上时要一圈底色描边，否则深色头像上看不出边界。 */
  ring,
  style,
}: {
  status: AgentAvailability | undefined
  size?: number
  ring?: string
  style?: CSSProperties
}) {
  const meta = statusMeta(status)
  if (!meta) return null
  return (
    <span
      title={meta.hint}
      style={{
        width: size,
        height: size,
        borderRadius: '50%',
        background: meta.color,
        flex: 'none',
        display: 'inline-block',
        boxShadow: ring ? `0 0 0 1.5px ${ring}` : undefined,
        animation: meta.pulse ? 'ncb-blink 1.6s ease-in-out infinite' : undefined,
        ...style,
      }}
    />
  )
}

/** 状态点 + 文字。给卡片这种放得下一行字的地方。 */
export function AgentStatusBadge({ status }: { status: AgentAvailability | undefined }) {
  const meta = statusMeta(status)
  if (!meta) return null
  return (
    <span
      title={meta.hint}
      style={{
        display: 'inline-flex',
        alignItems: 'center',
        gap: 5,
        padding: '1.5px 7px 1.5px 6px',
        borderRadius: 6,
        background: meta.bg,
        color: meta.color,
        fontSize: 11,
        fontWeight: 500,
        lineHeight: 1.5,
        whiteSpace: 'nowrap',
        flex: 'none',
      }}
    >
      <AgentStatusDot status={status} size={6} />
      {meta.label}
    </span>
  )
}

/**
 * 头像 + 右下角状态点。会话列表那种一行只塞得下一个头像的地方用它 ——
 * 会话行本来就没有位置再放一枚徽章。
 */
export function AgentAvatarWithStatus({
  agent,
  size = 26,
  radius,
  /** 状态点的描边色，默认贴列表背景。 */
  ring = '#fff',
}: {
  agent: Agent
  size?: number
  radius?: number
  ring?: string
}) {
  const dot = Math.max(7, Math.round(size * 0.32))
  return (
    <span style={{ position: 'relative', display: 'inline-flex', flex: 'none' }}>
      <Avatar agent={agent} size={size} radius={radius} />
      <AgentStatusDot
        status={agent.availability}
        size={dot}
        ring={ring}
        style={{ position: 'absolute', right: -1, bottom: -1 }}
      />
    </span>
  )
}
