// BackgroundTasksNotice.tsx — 会话里的「后台任务运行中」横幅。
//
// 智能体把长任务丢进后台后就收尾本轮，界面上只剩一句「已完成」。任务可能还要跑
// 几十分钟，那段时间里一条轮次都没有——没有这条横幅，用户分不出任务是跑完了还是
// 还在后台跑，也不知道结果会自己送上门。
//
// 数据来自最后一条已收尾 run 的 background_tasks 快照，见 useBackgroundTasks.ts。

import { useEffect, useState } from 'react'
import { Icon } from './icons'
import { formatRunningFor } from './useBackgroundTasks'
import { useWorkbenchStore } from '@/store/workbench'
import type { BackgroundTaskInfo } from '@/lib/agent-events'

/** 「查询进度」发出去的话。写成一句人话而不是指令：它就是用户自己会问的那句。 */
const PROGRESS_PROMPT = '后台任务现在什么进展？'

export function BackgroundTasksNotice({ tasks }: { tasks: BackgroundTaskInfo[] }) {
  const [now, setNow] = useState(() => Date.now())
  const streaming = useWorkbenchStore((s) => s.streamingSessions.length > 0)

  // 每 30s 刷一次「已运行 N 分钟」。这条横幅动辄挂几十分钟，不刷新的话上面的
  // 时间会停在任务刚起来那一刻，看着像是卡住了。
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 30_000)
    return () => clearInterval(timer)
  }, [])

  if (tasks.length === 0) return null

  const earliest = tasks.reduce<number | undefined>((min, t) => {
    if (!t.started_at) return min
    return min === undefined ? t.started_at : Math.min(min, t.started_at)
  }, undefined)
  const elapsed = formatRunningFor(earliest, now)

  return (
    <div
      className="ncb-fade"
      style={{
        display: 'flex',
        gap: 10,
        alignItems: 'flex-start',
        padding: '11px 14px',
        marginBottom: 24,
        border: '1px solid var(--line-2)',
        borderRadius: 12,
        background: 'rgba(0,186,136,0.05)',
      }}
    >
      <Icon.Clock size={15} style={{ color: '#00BA88', flex: 'none', marginTop: 2 }} />
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ fontSize: 13, fontWeight: 600, color: 'var(--ink-700)' }}>
          {tasks.length} 个后台任务运行中
          {elapsed && <span style={{ fontWeight: 400, color: 'var(--ink-500)' }}> · 已运行 {elapsed}</span>}
        </div>
        <ul style={{ margin: '5px 0 0', padding: 0, listStyle: 'none' }}>
          {tasks.map((task) => (
            <li
              key={task.task_id}
              style={{
                fontSize: 12.5,
                color: 'var(--ink-500)',
                overflow: 'hidden',
                textOverflow: 'ellipsis',
                whiteSpace: 'nowrap',
              }}
            >
              {task.description || task.task_id}
            </li>
          ))}
        </ul>
        <div style={{ fontSize: 12, color: 'var(--ink-300)', marginTop: 6 }}>
          完成后会自动汇报，不用一直等在这里。
        </div>
      </div>
      <button
        type="button"
        disabled={streaming}
        onClick={() => { void useWorkbenchStore.getState().sendMessage(PROGRESS_PROMPT) }}
        style={{
          flex: 'none',
          fontSize: 12.5,
          padding: '5px 11px',
          borderRadius: 8,
          border: '1px solid var(--line-2)',
          background: '#fff',
          color: streaming ? 'var(--ink-300)' : 'var(--ink-700)',
          cursor: streaming ? 'default' : 'pointer',
        }}
      >
        查询进度
      </button>
    </div>
  )
}
