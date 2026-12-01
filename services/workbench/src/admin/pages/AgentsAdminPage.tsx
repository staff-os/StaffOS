// AgentsAdminPage.tsx — 管理端智能体页面，复用工作台的 AgentsView 及相关模态框。
import { useState } from 'react'
import { AgentsView } from '@/agentos/views'
import { AgentEditPanel, type Tab as AgentEditTab } from '@/agentos/agentEdit/AgentEditPanel'
import { NewAgentWizard } from '@/agentos/newAgent/NewAgentWizard'
import { ImportAgentWizard } from '@/agentos/importAgent/ImportAgentWizard'
import { DeleteAgentModal } from '@/agentos/deleteAgent/DeleteAgentModal'
import { CloneAgentModal } from '@/agentos/cloneAgent/CloneAgentModal'
import { RebuildAgentModal } from '@/agentos/rebuildAgent/RebuildAgentModal'
import { AddMemberModal } from '@/agentos/modals'
import { useAgents } from '@/agentos/useAgentos'
import { useWorkbenchStore } from '@/store/workbench'
import { downloadFile } from '@/lib/api'
import type { Agent } from '@/agentos/data'

interface Props {
  /** 点击「开始对话」时回到工作台打开会话。 */
  onOpenChat?: (agentId: string) => void
}

export function AgentsAdminPage({ onOpenChat }: Props) {
  const agents = useAgents()
  const [editingId, setEditingId] = useState<string | null>(null)
  const [editInitialTab, setEditInitialTab] = useState<AgentEditTab | undefined>(undefined)
  const [newAgentModal, setNewAgentModal] = useState(false)
  const [importModal, setImportModal] = useState(false)
  const [deleteAgent, setDeleteAgent] = useState<Agent | null>(null)
  const [cloneAgent, setCloneAgent] = useState<Agent | null>(null)
  // 只在管理端给：镜像发布后往往要一口气刷好几个实例，工作台的卡片上不出现。
  const [rebuildAgent, setRebuildAgent] = useState<Agent | null>(null)
  const [memberModal, setMemberModal] = useState<{ open: boolean; base: string | null }>({ open: false, base: null })

  const handleExport = async (id: string) => {
    try {
      await downloadFile(`/instances/${id}/export`)
    } catch (e) {
      console.error('Failed to export agent', e)
    }
  }

  if (editingId) {
    return (
      <AgentEditPanel
        agentId={editingId}
        initialTab={editInitialTab}
        onBack={() => {
          setEditingId(null)
          setEditInitialTab(undefined)
        }}
      />
    )
  }

  return (
    <>
      <AgentsView
        onOpenChat={(id) => { onOpenChat?.(id) }}
        onCreateTeam={(id) => setMemberModal({ open: true, base: id })}
        onEditAgent={(id) => { setEditInitialTab(undefined); setEditingId(id) }}
        onNewAgent={() => setNewAgentModal(true)}
        onImport={() => setImportModal(true)}
        onExport={handleExport}
        onClone={(id) => setCloneAgent(agents.find((a) => a.id === id) ?? null)}
        onDelete={(id) => setDeleteAgent(agents.find((a) => a.id === id) ?? null)}
        onRebuild={(id) => setRebuildAgent(agents.find((a) => a.id === id) ?? null)}
      />

      {newAgentModal && (
        <NewAgentWizard open={newAgentModal} onClose={() => {
          setNewAgentModal(false)
          void useWorkbenchStore.getState().fetchAvailableInstances()
        }} />
      )}
      {importModal && (
        <ImportAgentWizard open={importModal} onClose={() => {
          setImportModal(false)
          void useWorkbenchStore.getState().fetchAvailableInstances()
        }} />
      )}
      {deleteAgent && (
        <DeleteAgentModal agent={deleteAgent} onClose={() => {
          setDeleteAgent(null)
          void useWorkbenchStore.getState().fetchAvailableInstances()
        }} />
      )}
      {cloneAgent && (
        <CloneAgentModal agent={cloneAgent} onClose={() => {
          setCloneAgent(null)
          void useWorkbenchStore.getState().fetchAvailableInstances()
        }} />
      )}
      {rebuildAgent && (
        <RebuildAgentModal agent={rebuildAgent} onClose={() => {
          setRebuildAgent(null)
          void useWorkbenchStore.getState().fetchAvailableInstances()
        }} />
      )}
      {memberModal.open && (
        <AddMemberModal
          open={memberModal.open}
          baseAgent={memberModal.base}
          onClose={() => setMemberModal({ open: false, base: null })}
          onCreate={async () => {
            setMemberModal({ open: false, base: null })
          }}
        />
      )}
    </>
  )
}
