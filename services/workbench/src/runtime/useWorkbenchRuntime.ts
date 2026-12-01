// Bridges our Zustand stores (workbench + agentRun) into assistant-ui via the
// External Store runtime: we own the state, assistant-ui renders it. Each SSE
// event mutates the agentRun store (new reference via immer), which recomputes
// the message list and re-renders the thread — that's the streaming pipeline.
import { useMemo } from 'react'
import { useExternalStoreRuntime, type AppendMessage } from '@assistant-ui/react'
import { useStreamingForCurrent, useWorkbenchStore } from '@/store/workbench'
import { useAgentRunStore } from '@/store/agentRun'
import { composeItems, convertItem, type WBItem } from './convert'

export function useWorkbenchRuntime() {
  const messages = useWorkbenchStore((s) => s.messages)
  const sessionRunIds = useWorkbenchStore((s) => s.sessionRunIds)
  const currentRunId = useWorkbenchStore((s) => s.currentRunId)
  const sendMessage = useWorkbenchStore((s) => s.sendMessage)
  const abortCurrentRun = useWorkbenchStore((s) => s.abortCurrentRun)
  const runs = useAgentRunStore((s) => s.runs)

  // Streaming state is tracked per session. Gate the "outputting" affordances
  // (loading bubble + running status) to the viewed session so a background
  // stream doesn't make an unrelated session look like it's responding.
  const streamingForCurrent = useStreamingForCurrent()

  const items = useMemo<WBItem[]>(
    () => composeItems({ messages, runs, sessionRunIds, currentRunId, isStreaming: streamingForCurrent }),
    [messages, runs, sessionRunIds, currentRunId, streamingForCurrent],
  )

  const currentRun = currentRunId ? runs[currentRunId] : undefined
  const isRunning =
    streamingForCurrent || currentRun?.status === 'running' || currentRun?.status === 'planning'

  return useExternalStoreRuntime({
    isRunning,
    messages: items,
    convertMessage: convertItem,
    onNew: async (message: AppendMessage) => {
      const text = (message.content as { type: string; text?: string }[])
        .filter((p) => p.type === 'text' && typeof p.text === 'string')
        .map((p) => p.text as string)
        .join('\n')
        .trim()
      if (!text) return
      await sendMessage(text)
    },
    onCancel: async () => {
      await abortCurrentRun()
    },
  })
}
