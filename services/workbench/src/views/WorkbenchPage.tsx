import { useEffect, useState, type FC, type ReactNode } from 'react'
import { AssistantRuntimeProvider } from '@assistant-ui/react'
import { useWorkbenchRuntime } from '@/runtime/useWorkbenchRuntime'
import { currentInstance, useWorkbenchStore } from '@/store/workbench'
import { bootstrapDevToken, getToken, redirectToLogin } from '@/lib/auth'
import { Thread } from '@/components/assistant-ui/thread'
import { TooltipProvider } from '@/components/ui/tooltip'
import { SessionSidebar } from '@/components/sidebar/session-sidebar'
import { TopBar } from '@/components/sidebar/top-bar'
import { EmployeePicker } from '@/components/sidebar/employee-picker'
import { ArtifactsDrawer, useSessionArtifacts } from '@/components/artifacts/artifacts-drawer'
import { TasksDrawer, useUnfinishedTaskCount } from '@/components/tasks/tasks-drawer'
import { useSessionTasks } from '@/components/tasks/useSessionTasks'
import { EmptyEmployees } from '@/components/empty-employees'
import { Button } from '@/components/ui/button'

const Centered: FC<{ children: ReactNode }> = ({ children }) => (
  <div className="flex h-full items-center justify-center text-[14px] text-[var(--text-2)]">
    {children}
  </div>
)

const ProvisionGuard: FC = () => {
  const status = useWorkbenchStore((s) => s.workbenchStatus)
  const provision = useWorkbenchStore((s) => s.provision)
  return (
    <div className="flex h-full flex-col items-center justify-center gap-4 text-center">
      <div className="text-[18px] font-semibold text-[var(--text-0)]">开通智能工作台</div>
      <div className="max-w-sm text-[14px] text-[var(--text-2)]">
        首次使用需要为你初始化工作台环境。
      </div>
      <Button onClick={() => void provision()} disabled={status === 'provisioning'}>
        {status === 'provisioning' ? '正在开通…' : '开通工作台'}
      </Button>
    </div>
  )
}

function startNewChat() {
  const wb = useWorkbenchStore.getState()
  const target = currentInstance(wb)?.id
  if (target) wb.startNewConversation(target)
}

export default function WorkbenchPage() {
  const runtime = useWorkbenchRuntime()
  const status = useWorkbenchStore((s) => s.workbenchStatus)
  const [booted, setBooted] = useState(false)
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false)
  const [agentsOpen, setAgentsOpen] = useState(false)
  const [artifactsOpen, setArtifactsOpen] = useState(false)
  const [tasksOpen, setTasksOpen] = useState(false)
  const artifactCount = useSessionArtifacts().length
  const taskCount = useUnfinishedTaskCount()
  useSessionTasks()
  // Show the create-employee guidance when the org has no employees
  // and nothing is open to chat with. Users with an active/pending session
  // still get the normal chat UI.
  const showEmpty = useWorkbenchStore(
    (s) => !s.availableInstances.length && !s.currentSessionId && !s.pendingInstanceId,
  )

  useEffect(() => {
    bootstrapDevToken()
    if (!getToken()) {
      redirectToLogin()
      return
    }
    const wb = useWorkbenchStore.getState()
    void (async () => {
      const st = await wb.fetchStatus()
      if (st === 'ready') {
        await Promise.all([
          wb.fetchSessions(),
          wb.fetchAvailableInstances(),
          wb.fetchCurrentUser(),
          wb.fetchAvailableModels(),
          wb.fetchAvailableKbs(),
          wb.fetchAvailableSkills(),
        ])
        const sessions = useWorkbenchStore.getState().sessions
        if (sessions.length > 0) await wb.switchSession(sessions[0].id)
      }
      setBooted(true)
    })()
  }, [])

  let body: ReactNode
  if (status === 'unprovisioned' || status === 'provisioning') {
    body = <ProvisionGuard />
  } else if (status === 'error') {
    body = <Centered>加载失败，请稍后重试。</Centered>
  } else if (!booted) {
    body = <Centered>正在加载工作台…</Centered>
  } else {
    body = (
      <>
        {!sidebarCollapsed && (
          <SessionSidebar
            onNewChat={startNewChat}
            onOpenAgents={() => setAgentsOpen(true)}
            onOpenSchedules={() => {}}
          />
        )}
        <main className="flex min-w-0 flex-1 flex-col">
          {showEmpty ? (
            <EmptyEmployees />
          ) : (
            <>
              <TopBar
                onToggleSidebar={() => setSidebarCollapsed((c) => !c)}
                onNewChat={startNewChat}
                onOpenArtifacts={() => setArtifactsOpen(true)}
                artifactCount={artifactCount}
                onOpenTasks={() => setTasksOpen(true)}
                taskCount={taskCount}
              />
              <div className="min-h-0 flex-1">
                <Thread />
              </div>
            </>
          )}
        </main>
      </>
    )
  }

  return (
    <TooltipProvider>
      <AssistantRuntimeProvider runtime={runtime}>
        <div className="flex h-screen w-full overflow-hidden bg-[var(--bg)]">{body}</div>
        <EmployeePicker
          open={agentsOpen}
          onClose={() => setAgentsOpen(false)}
          onPick={(id) => {
            useWorkbenchStore.getState().startNewConversation(id)
            setAgentsOpen(false)
          }}
        />
        <ArtifactsDrawer open={artifactsOpen} onClose={() => setArtifactsOpen(false)} />
        <TasksDrawer open={tasksOpen} onClose={() => setTasksOpen(false)} />
      </AssistantRuntimeProvider>
    </TooltipProvider>
  )
}
