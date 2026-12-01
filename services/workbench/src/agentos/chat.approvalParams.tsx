// chat.approvalParams.tsx — 授权卡片的「调用参数」区。
//
// 引擎把工具入参 pretty-print 成 JSON 字符串发上来（bridge 侧截断到 2000 字符）。
// 原样 `<pre>` 出来的话，最该看清的东西——要执行的命令、要动的文件——和一堆花括号
// 引号混在一起，参数一多还要横向滚动。这里按字段语义拆开摆：命令独占代码块，路径
// 单独一行，其余走 key-value；长值默认收起。
//
// parse 不出来（截断过、或根本不是 JSON）就退回原来的 `<pre>`，不会比以前更差。

import { useState } from 'react'
import { Icon } from './icons'

/** 值超过这个长度（或本身跨行）就折叠，只露前几行。 */
const LONG_VALUE_CHARS = 200
const COLLAPSED_LINES = 3

/** 按语义单独成块的字段：要执行的命令。 */
const COMMAND_KEYS = new Set(['command', 'cmd', 'script'])
/** 按语义单独成行的字段：要读写的路径。 */
const PATH_KEYS = new Set(['file_path', 'path', 'notebook_path', 'filePath', 'dir', 'cwd'])

type ParamEntry = { key: string; value: unknown }

/**
 * 解析出可结构化渲染的入参，拿不到就返回 null（调用方退回纯文本）。
 *
 * 优先用后端下发的 `params` 对象：`params_text` 被截断后不再是合法 JSON。
 */
export function parseParams(
  params: Record<string, unknown> | null | undefined,
  paramsText: string | null | undefined,
): ParamEntry[] | null {
  const source = params ?? parseJsonObject(paramsText)
  if (!source) return null
  const entries = Object.entries(source).map(([key, value]) => ({ key, value }))
  return entries.length > 0 ? entries : null
}

function parseJsonObject(text: string | null | undefined): Record<string, unknown> | null {
  if (!text) return null
  try {
    const parsed = JSON.parse(text) as unknown
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return null
    return parsed as Record<string, unknown>
  } catch {
    return null
  }
}

/** 值转成展示文本。对象/数组保留缩进，标量直接转字符串。 */
function valueText(value: unknown): string {
  if (typeof value === 'string') return value
  if (value === null) return 'null'
  if (value === undefined) return ''
  if (typeof value === 'object') {
    try {
      return JSON.stringify(value, null, 2) ?? String(value)
    } catch {
      return String(value)
    }
  }
  return String(value)
}

function isLong(text: string): boolean {
  return text.length > LONG_VALUE_CHARS || text.includes('\n')
}

const labelStyle = {
  fontSize: 10,
  fontWeight: 600,
  color: 'var(--ink-400)',
  textTransform: 'uppercase' as const,
  letterSpacing: '.05em',
}

const monoStyle = {
  fontSize: 11.5,
  lineHeight: 1.6,
  color: 'var(--ink-700)',
  whiteSpace: 'pre-wrap' as const,
  wordBreak: 'break-word' as const,
}

/** 折叠长值：默认露前 3 行，点一下展开。 */
function CollapsibleValue({ text }: { text: string }) {
  const [open, setOpen] = useState(false)
  const lines = text.split('\n')
  const clipped = !open && lines.length > COLLAPSED_LINES
  const shown = clipped ? lines.slice(0, COLLAPSED_LINES).join('\n') : text
  return (
    <div style={{ minWidth: 0 }}>
      <pre className="mono" style={{ ...monoStyle, margin: 0, maxHeight: open ? 260 : undefined, overflowY: open ? 'auto' : undefined }}>
        {clipped ? `${shown}\n…` : shown}
      </pre>
      <button
        onClick={() => setOpen((o) => !o)}
        style={{
          marginTop: 3, padding: 0, border: 'none', background: 'none', cursor: 'pointer',
          fontSize: 11, color: 'var(--ink-500)',
        }}
      >
        {open ? '收起' : '展开'}
      </button>
    </div>
  )
}

/** 命令：独占一块浅底代码区，是审批时第一眼要看的东西。 */
function CommandBlock({ text }: { text: string }) {
  return (
    <div style={{ display: 'flex', gap: 7, alignItems: 'flex-start', minWidth: 0 }}>
      <Icon.Terminal size={13} style={{ color: 'var(--ink-400)', flex: 'none', marginTop: 3 }} />
      <pre
        className="mono"
        style={{
          ...monoStyle, margin: 0, flex: 1, minWidth: 0,
          background: 'var(--hover)', borderRadius: 6, padding: '6px 8px',
          maxHeight: 200, overflowY: 'auto',
        }}
      >
        {text}
      </pre>
    </div>
  )
}

/** 路径：带文件图标的一行，长路径省略中间不如换行——审批要看清完整路径。 */
function PathRow({ text }: { text: string }) {
  return (
    <div style={{ display: 'flex', gap: 7, alignItems: 'flex-start', minWidth: 0 }}>
      <Icon.Doc size={13} style={{ color: 'var(--ink-400)', flex: 'none', marginTop: 2 }} />
      <span className="mono" style={{ ...monoStyle, flex: 1, minWidth: 0 }}>{text}</span>
    </div>
  )
}

/** 其余字段：左键右值两列。窄容器下自动堆叠成两行。 */
function KeyValueRow({ name, text }: { name: string; text: string }) {
  return (
    <div style={{ display: 'flex', gap: 10, alignItems: 'flex-start', minWidth: 0, flexWrap: 'wrap' }}>
      <span style={{ ...labelStyle, flex: 'none', width: 88, lineHeight: '18.4px', wordBreak: 'break-word' }}>
        {name}
      </span>
      <div style={{ flex: 1, minWidth: 180 }}>
        {isLong(text)
          ? <CollapsibleValue text={text} />
          : <span className="mono" style={monoStyle}>{text}</span>}
      </div>
    </div>
  )
}

export function ApprovalParams({
  params,
  paramsText,
  flat = false,
}: {
  params?: Record<string, unknown> | null
  paramsText?: string | null
  /** 扁平态：跟在已决议审批的缩进竖线下渲染，不再自带分隔线和左右内边距。 */
  flat?: boolean
}) {
  const entries = parseParams(params, paramsText)

  return (
    <div style={flat ? { padding: '5px 0 7px' } : { padding: '9px 12px', borderTop: '1px solid var(--line)' }}>
      <div style={{ ...labelStyle, marginBottom: 6 }}>调用参数</div>
      {entries === null ? (
        // 截断过或不是 JSON —— 保持原样，总比什么都不显示强。
        <pre
          className="mono"
          style={{ ...monoStyle, margin: 0, color: 'var(--ink-600)', maxHeight: 240, overflowY: 'auto' }}
        >
          {paramsText}
        </pre>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 7 }}>
          {entries.map(({ key, value }) => {
            const text = valueText(value)
            if (COMMAND_KEYS.has(key) && typeof value === 'string') {
              return <CommandBlock key={key} text={text} />
            }
            if (PATH_KEYS.has(key) && typeof value === 'string') {
              return <PathRow key={key} text={text} />
            }
            return <KeyValueRow key={key} name={key} text={text} />
          })}
        </div>
      )}
    </div>
  )
}
