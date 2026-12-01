import { useMemo } from 'react'
import { X } from 'lucide-react'
import { useWorkbenchStore } from '@/store/workbench'
import { useAgentRunStore } from '@/store/agentRun'
import type { Artifact } from '@/lib/agent-events'
import { cn } from '@/lib/utils'
import { ArtifactCard } from './artifact-card'

// Aggregates artifacts across this session visit's runs (previous turns +
// the active run), de-duplicated by id.
export function useSessionArtifacts(): Artifact[] {
  const currentRunId = useWorkbenchStore((s) => s.currentRunId)
  const sessionRunIds = useWorkbenchStore((s) => s.sessionRunIds)
  const runs = useAgentRunStore((s) => s.runs)
  return useMemo(() => {
    const ids = [...sessionRunIds, ...(currentRunId ? [currentRunId] : [])]
    const seen = new Set<string>()
    const out: Artifact[] = []
    for (const id of ids) {
      const r = runs[id]
      if (!r) continue
      for (const a of r.artifacts) {
        if (seen.has(a.id)) continue
        seen.add(a.id)
        out.push(a)
      }
    }
    return out
  }, [runs, currentRunId, sessionRunIds])
}

export function ArtifactsDrawer({ open, onClose }: { open: boolean; onClose: () => void }) {
  const artifacts = useSessionArtifacts()
  return (
    <>
      {open && <div className="fixed inset-0 z-40 bg-black/20" onClick={onClose} />}
      <div
        className={cn(
          'fixed right-0 top-0 z-50 flex h-full w-[420px] max-w-[90vw] flex-col border-l border-[var(--border)] bg-[var(--panel)] shadow-xl transition-transform duration-300',
          open ? 'translate-x-0' : 'translate-x-full',
        )}
      >
        <div className="flex h-12 shrink-0 items-center justify-between border-b border-[var(--border)] px-4">
          <span className="text-[14px] font-semibold text-[var(--text-0)]">成果产物</span>
          <button
            type="button"
            onClick={onClose}
            className="flex h-8 w-8 items-center justify-center rounded-lg text-[var(--text-2)] hover:bg-[var(--hover)]"
          >
            <X size={17} />
          </button>
        </div>
        <div className="flex-1 space-y-3 overflow-y-auto p-4">
          {artifacts.length === 0 ? (
            <div className="py-16 text-center text-[13px] text-[var(--text-3)]">暂无产物</div>
          ) : (
            artifacts.map((a) => <ArtifactCard key={a.id} artifact={a} />)
          )}
        </div>
      </div>
    </>
  )
}
