// EnterpriseFilesPage.tsx — 企业文件管理页面（EE only）
import { FolderLock } from 'lucide-react'
import { PageHeader, PageContainer } from '../ui/pageUtils'

export function EnterpriseFilesPage() {
  return (
    <PageContainer>
      <PageHeader
        icon={<FolderLock size={20} style={{ color: 'var(--ink-600)' }} />}
        title="企业文件"
        description="企业版专属功能 — 管理组织内共享的企业知识库文件"
      />

      <div style={{
        padding: 40, borderRadius: 12, border: '1px dashed var(--ink-300)',
        background: 'var(--hover)', textAlign: 'center', color: 'var(--ink-500)', fontSize: 14,
      }}>
        <FolderLock size={32} style={{ marginBottom: 12, color: 'var(--ink-400)' }} />
        <div style={{ marginBottom: 8, fontSize: 15, fontWeight: 500 }}>企业版功能</div>
        <div>企业文件管理功能仅在企业版中可用</div>
      </div>
    </PageContainer>
  )
}