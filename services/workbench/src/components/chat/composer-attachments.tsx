import { useRef, useState, type ChangeEvent } from 'react'
import { FileText, Loader2, Paperclip, X } from 'lucide-react'
import { useWorkbenchStore } from '@/store/workbench'

// Chips for files already uploaded and staged for the next message.
export function ComposerAttachments() {
  const files = useWorkbenchStore((s) => s.pendingFiles)
  const removePendingFile = useWorkbenchStore((s) => s.removePendingFile)
  if (files.length === 0) return null
  return (
    <div className="flex flex-wrap gap-1.5 pb-2">
      {files.map((f) => (
        <span
          key={f.id}
          className="flex items-center gap-1.5 rounded-lg border border-[var(--border)] bg-[var(--panel-2)] px-2 py-1 text-[12px] text-[var(--text-1)]"
        >
          <FileText size={13} className="text-[var(--text-2)]" />
          <span className="max-w-[160px] truncate">{f.name}</span>
          <button
            type="button"
            onClick={() => removePendingFile(f.id)}
            className="text-[var(--text-3)] hover:text-[var(--text-1)]"
          >
            <X size={13} />
          </button>
        </span>
      ))}
    </div>
  )
}

// Paperclip trigger + hidden file input.
export function AttachButton() {
  const uploadAndAttach = useWorkbenchStore((s) => s.uploadAndAttach)
  const inputRef = useRef<HTMLInputElement>(null)
  const [uploading, setUploading] = useState(false)

  const onPick = async (e: ChangeEvent<HTMLInputElement>) => {
    const list = e.target.files
    if (!list || list.length === 0) return
    setUploading(true)
    try {
      for (const file of Array.from(list)) await uploadAndAttach(file)
    } finally {
      setUploading(false)
      if (inputRef.current) inputRef.current.value = ''
    }
  }

  return (
    <>
      <input ref={inputRef} type="file" multiple className="hidden" onChange={onPick} />
      <button
        type="button"
        onClick={() => inputRef.current?.click()}
        disabled={uploading}
        className="flex h-8 w-8 items-center justify-center rounded-lg text-[var(--text-2)] transition-colors hover:bg-[var(--hover)] disabled:opacity-50"
        title="上传文件"
      >
        {uploading ? (
          <Loader2 size={16} className="animate-[wbv2-spin_0.9s_linear_infinite]" />
        ) : (
          <Paperclip size={16} />
        )}
      </button>
    </>
  )
}
