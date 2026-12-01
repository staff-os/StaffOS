import { useMemo } from 'react'
import { marked } from 'marked'
import DOMPurify from 'dompurify'
import { Download, FileText } from 'lucide-react'
import type { Artifact } from '@/lib/agent-events'

// Renders a single deliverable by kind. Mirrors the portal's ArtifactViewer
// coverage: markdown / json / table / image / html / file fallback.
export function ArtifactCard({ artifact }: { artifact: Artifact }) {
  const body = useMemo(() => renderBody(artifact), [artifact])
  return (
    <div className="overflow-hidden rounded-xl border border-[var(--border)] bg-[var(--panel)]">
      <div className="flex items-center gap-2 border-b border-[var(--border)] bg-[var(--panel-2)] px-3 py-2">
        <FileText size={14} className="shrink-0 text-[var(--text-2)]" />
        <span className="min-w-0 flex-1 truncate text-[13px] font-medium text-[var(--text-0)]">
          {artifact.name}
        </span>
        <span className="shrink-0 rounded bg-[var(--bg)] px-1.5 py-0.5 font-mono text-[10px] uppercase text-[var(--text-3)]">
          {artifact.kind}
        </span>
        {artifact.url && (
          <a
            href={artifact.url}
            download={artifact.name}
            className="shrink-0 text-[var(--text-2)] hover:text-[var(--accent)]"
            title="下载"
          >
            <Download size={14} />
          </a>
        )}
      </div>
      <div className="p-3">{body}</div>
    </div>
  )
}

function renderBody(a: Artifact) {
  switch (a.kind) {
    case 'image':
      return a.url ? (
        <img src={a.url} alt={a.name} className="max-h-96 w-full rounded object-contain" />
      ) : (
        <Empty />
      )
    case 'markdown': {
      const text = typeof a.content === 'string' ? a.content : ''
      const html = DOMPurify.sanitize(marked.parse(text, { async: false, gfm: true, breaks: true }) as string)
      return <div className="aui-md" dangerouslySetInnerHTML={{ __html: html }} />
    }
    case 'html': {
      const text = typeof a.content === 'string' ? a.content : ''
      return <div className="aui-md" dangerouslySetInnerHTML={{ __html: DOMPurify.sanitize(text) }} />
    }
    case 'table':
      return <Table content={a.content} />
    case 'json':
      return (
        <pre className="max-h-96 overflow-auto rounded bg-[var(--bg)] p-2.5 font-mono text-[12px] leading-[1.6] text-[var(--text-1)]">
          {JSON.stringify(a.content, null, 2)}
        </pre>
      )
    default:
      return a.url ? (
        <a href={a.url} download={a.name} className="text-[13px] text-[var(--accent-strong)] underline">
          下载 {a.name}
        </a>
      ) : (
        <Empty />
      )
  }
}

function Empty() {
  return <div className="py-6 text-center text-[12.5px] text-[var(--text-3)]">无可预览内容</div>
}

function Table({ content }: { content: unknown }) {
  // Accept either an array of row objects or { columns, rows }.
  let columns: string[] = []
  let rows: Record<string, unknown>[] = []
  if (Array.isArray(content) && content.length > 0 && typeof content[0] === 'object') {
    rows = content as Record<string, unknown>[]
    columns = Object.keys(rows[0])
  } else if (content && typeof content === 'object') {
    const c = content as { columns?: string[]; rows?: Record<string, unknown>[] }
    columns = c.columns ?? []
    rows = c.rows ?? []
  }
  if (columns.length === 0) {
    return (
      <pre className="max-h-96 overflow-auto rounded bg-[var(--bg)] p-2.5 font-mono text-[12px] text-[var(--text-1)]">
        {JSON.stringify(content, null, 2)}
      </pre>
    )
  }
  return (
    <div className="max-h-96 overflow-auto">
      <table className="w-full border-collapse text-[12.5px]">
        <thead>
          <tr>
            {columns.map((c) => (
              <th key={c} className="border border-[var(--border)] bg-[var(--panel-2)] px-2 py-1 text-left font-medium">
                {c}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i}>
              {columns.map((c) => (
                <td key={c} className="border border-[var(--border)] px-2 py-1">
                  {formatCell(r[c])}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function formatCell(v: unknown): string {
  if (v === null || v === undefined) return ''
  if (typeof v === 'object') return JSON.stringify(v)
  return String(v)
}
