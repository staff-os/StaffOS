// KnowledgeAdminPage.tsx — 管理端知识库页面，复用工作台的 KnowledgeView + KnowledgeDetail。
import { useState } from 'react'
import { KnowledgeView } from '@/agentos/knowledge/KnowledgeView'
import { KnowledgeDetail } from '@/agentos/knowledge/KnowledgeDetail'

export function KnowledgeAdminPage() {
  const [selectedKbId, setSelectedKbId] = useState<string | null>(null)

  if (selectedKbId) {
    return <KnowledgeDetail kbId={selectedKbId} onBack={() => setSelectedKbId(null)} />
  }
  return <KnowledgeView onOpenKb={setSelectedKbId} />
}
