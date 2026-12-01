// ConfirmDialog.tsx — 确认对话框（复用 Modal）
import { type ReactNode } from 'react'
import { Modal } from '@/agentos/primitives'
import { Btn } from '@/agentos/primitives'
import { AlertTriangle } from 'lucide-react'

export interface ConfirmDialogProps {
  open: boolean
  title?: string
  message: ReactNode
  confirmLabel?: string
  cancelLabel?: string
  onConfirm: () => void
  onCancel: () => void
  danger?: boolean
}

export function ConfirmDialog({
  open,
  title = '确认操作',
  message,
  confirmLabel = '确认',
  cancelLabel = '取消',
  onConfirm,
  onCancel,
  danger,
}: ConfirmDialogProps) {
  return (
    <Modal open={open} onClose={onCancel} width={420}>
      <div style={{ padding: 24 }}>
        <div style={{ display: 'flex', gap: 14, alignItems: 'flex-start' }}>
          {danger && (
            <div
              style={{
                width: 38,
                height: 38,
                borderRadius: 10,
                background: 'var(--danger-bg)',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                flex: 'none',
              }}
            >
              <AlertTriangle size={20} style={{ color: 'var(--danger)' }} />
            </div>
          )}
          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ fontSize: 16, fontWeight: 600, color: 'var(--ink-900)', marginBottom: 6 }}>
              {title}
            </div>
            <div style={{ fontSize: 13.5, color: 'var(--ink-600)', lineHeight: 1.6 }}>
              {message}
            </div>
          </div>
        </div>
        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 22 }}>
          <Btn variant="ghost" size="md" onClick={onCancel}>
            {cancelLabel}
          </Btn>
          <Btn
            variant={danger ? 'primary' : 'primary'}
            size="md"
            onClick={onConfirm}
            style={danger ? { background: 'var(--danger)', borderColor: 'var(--danger)' } : undefined}
          >
            {confirmLabel}
          </Btn>
        </div>
      </div>
    </Modal>
  )
}
