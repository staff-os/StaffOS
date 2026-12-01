// useBackgroundTasks.ts — 后台任务的可见性与自发汇报的发现。
//
// 智能体把长任务丢进后台后会结束当前轮次，界面上只剩一句「已完成」。任务真正跑
// 完可能是几十分钟以后，而且那时引擎会**自己开一轮**把结果汇报出来——那一轮没有
// 对应的 `/chat` 请求，本端按轮建立的 SSE 早断了，收不到任何东西。
//
// 这里补上两件事：
//   1. 会话里挂一条「N 个后台任务运行中」的横幅，数据取自最后一条已收尾 run 的
//      `background_tasks` 快照（随收尾事件走，见 lib/agent-events.ts）
//   2. 有任务在跑时才去轮询会话的 run 列表，发现自发汇报就拉回来渲染
//
// 轮询而不是常驻连接：单聊这条链路上后端唯一能主动推的通道是 workspace SSE（群聊
// 在用），给单聊接一条的成本远高于此。没有后台任务时一个请求都不发。

import { useEffect, useMemo, useRef, useState } from 'react'
import { api } from '@/lib/api'
import { replayRunFrom } from '@/lib/sse'
import { useAgentRunStore } from '@/store/agentRun'
import { useWorkbenchStore } from '@/store/workbench'
import type { BackgroundTaskInfo, RunTrigger } from '@/lib/agent-events'

/** 发现新 run 的节奏，与 useAgentStatusPolling 同频。 */
const DISCOVER_INTERVAL_MS = 20_000

/** 跟随一条在跑的自发 run 的节奏。审批卡片要在 240s 的审批窗口内可交互。 */
const FOLLOW_INTERVAL_MS = 1_500

/**
 * 「这一轮还没完」的 run 状态。与后端 `_LIVE_RUN_STATUSES` 同一口径：paused 是
 * 停在审批门上等人点头，对用户来说同样是没完。
 */
const _LIVE_STATUSES = ['pending', 'planning', 'running', 'paused']

type SessionRunRow = {
  id: string
  status: string
  trigger: RunTrigger
  started_at: string | null
  finished_at: string | null
  last_event_id: number
}

/**
 * 当前会话里仍在后台跑的任务。
 *
 * 取**最后一条已收尾** run 的快照：这个集合只在轮次边界上变（任务启动在某一轮
 * 之内，任务结束会触发下一轮），所以最新那一轮的收尾快照就是当前状态。还在跑的
 * run 不算——它的收尾帧还没来，`background_tasks` 是 null。
 */
export function useSessionBackgroundTasks(): BackgroundTaskInfo[] {
  const sessionRunIds = useWorkbenchStore((s) => s.sessionRunIds)
  const currentRunId = useWorkbenchStore((s) => s.currentRunId)
  const runs = useAgentRunStore((s) => s.runs)
  return useMemo(() => {
    const ids = [...sessionRunIds, ...(currentRunId ? [currentRunId] : [])]
    for (let i = ids.length - 1; i >= 0; i -= 1) {
      const run = runs[ids[i]!]
      // null = 这个引擎没上报（老 bridge / 其他引擎），继续往前找没有意义：
      // 同一条会话的引擎是同一个。空数组则是明确的「都跑完了」。
      if (!run || run.background_tasks == null) continue
      return run.background_tasks
    }
    return []
  }, [sessionRunIds, currentRunId, runs])
}

/**
 * 盯着这条会话有没有**本端没在跟**的 run，发现了就拉回来渲染。
 *
 * 两种来源：
 *   1. 引擎自发的汇报（trigger=background_report），后台任务跑完时开的那一轮
 *   2. 刷新页面之后还在跑的那一轮 —— 后端的泵还在驱动它（见 run_stream_hub），
 *      本端的 SSE 早随着旧页面没了，只能靠轮询接手
 *
 * *active* 为 false（没有后台任务、会话也不在跑，或没在看这条会话）时完全不发
 * 请求。
 */
export function usePushedRunWatch(sessionId: string | null, active: boolean): void {
  // 已经收进来过的 run，避免重复 adopt。会话切换时清空。
  const seen = useRef<Set<string>>(new Set())
  const [following, setFollowing] = useState<string | null>(null)

  useEffect(() => {
    seen.current = new Set()
    setFollowing(null)
  }, [sessionId])

  useEffect(() => {
    if (!sessionId || !active) return
    let stopped = false

    const discover = async () => {
      if (stopped || document.hidden) return
      // 本端正在流式输出时跳过：那一轮的 run 由 SSE 直接喂，轮询进来只会打架。
      if (useWorkbenchStore.getState().streamingSessions.includes(sessionId)) return
      let rows: SessionRunRow[]
      try {
        const res = await api.get<{ runs: SessionRunRow[] }>(
          `/workbench/sessions/${sessionId}/runs?limit=5`,
        )
        rows = res.data.runs || []
      } catch {
        return // 网络抖动不值得打断轮询，下一轮再试
      }
      if (stopped) return

      const store = useWorkbenchStore.getState()
      // 按时间正序 adopt，让多条汇报在时间线上保持先后。
      for (const row of [...rows].reverse()) {
        // 自发汇报，或刷新后还在跑的那一轮 —— 两者本端都没在跟。已经收尾的
        // 用户轮次不碰：那是历史，由 /messages 带 run 事件一起回放。
        const live = _LIVE_STATUSES.includes(row.status)
        if (row.trigger !== 'background_report' && !live) continue
        const known = store.sessionRunIds.includes(row.id) || store.currentRunId === row.id
        if (live && known) {
          // 已经接手过，但跟随可能中断了（切走再回来、sessionId 抖了一下）。
          // 重新挂上就行，不必再回放一遍 —— 少了这一步，会话会一直卡在
          // 「思考中」，而 seen 里又记着它，discover 再也不管它了。
          setFollowing(row.id)
          continue
        }
        if (seen.current.has(row.id) || known) continue
        seen.current.add(row.id)
        await replayRunFrom(row.id, 0, useAgentRunStore.getState().ingest)
        if (stopped) return
        // 还在跑的接手成「当前这一轮」，否则审批卡点不动、停止按钮也不出现；
        // 已收尾的自发汇报只当历史补进时间线。
        if (live) {
          useWorkbenchStore.getState().adoptLiveRun(sessionId, row.id)
          setFollowing(row.id)
        } else {
          useWorkbenchStore.getState().adoptSessionRun(sessionId, row.id)
        }
      }
    }

    void discover()
    const timer = setInterval(() => void discover(), DISCOVER_INTERVAL_MS)
    const onVisible = () => { if (!document.hidden) void discover() }
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      stopped = true
      clearInterval(timer)
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [sessionId, active])

  // 跟随：run 还在跑的时候快轮询增量，让工具卡与审批卡近似实时地出现。
  useEffect(() => {
    if (!following) return
    let stopped = false
    let since = useAgentRunStore.getState().runs[following]?.last_event_id ?? 0

    const tick = async () => {
      if (stopped) return
      try {
        since = await replayRunFrom(following, since, useAgentRunStore.getState().ingest)
      } catch {
        return
      }
      if (stopped) return
      const status = useAgentRunStore.getState().runs[following]?.status
      if (status && !_LIVE_STATUSES.includes(status)) {
        setFollowing(null)
        // 接手的那一轮收尾了，输入框回到发送态。无条件摘：adoptedLiveRuns 只
        // 记「轮询接手的」，用户新开那一轮走的是 streamingSessions，碰不着。
        const store = useWorkbenchStore.getState()
        if (sessionId) store.releaseLiveRun(sessionId)
        // 回复这时才落库，列表的预览与「执行中」标记跟着刷新一次。
        void store.fetchSessions()
      }
    }

    const timer = setInterval(() => void tick(), FOLLOW_INTERVAL_MS)
    return () => {
      stopped = true
      clearInterval(timer)
    }
  }, [following, sessionId])
}

/** 「已运行 52 分钟」。传 epoch ms，拿不到就返回空串。 */
export function formatRunningFor(startedAt: number | undefined, now: number): string {
  if (!startedAt) return ''
  const seconds = Math.max(0, Math.floor((now - startedAt) / 1000))
  if (seconds < 60) return `${seconds} 秒`
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `${minutes} 分钟`
  const hours = Math.floor(minutes / 60)
  return `${hours} 小时 ${minutes % 60} 分钟`
}
