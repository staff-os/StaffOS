// chat.tsx — 对话视图 + 右侧产物面板（3 种布局变体）。
// 视觉沿用 handoff 设计，数据由 composeItems 产出的 WBItem 驱动（真实流式/
// 工具/产物），并复用现有 store。
import { useEffect, useMemo, useRef, useState, type CSSProperties, type MouseEvent as ReactMouseEvent, type ReactNode } from 'react'
import { marked } from 'marked'
import DOMPurify from 'dompurify'
import { Icon } from './icons'
import type { IconName } from './icons'
import { ApprovalParams } from './chat.approvalParams'
import { AskQuestionForm, askQuestionsOf } from './chat.askQuestion'
import { Avatar, Badge, Btn, UserAvatar } from './primitives'
import type { Agent, Artifact as VmArtifact, SideFile, SideTask } from './data'
import type { WBItem } from '@/runtime/convert'
import type { AgentRun, ApprovalRequest, ToolCall } from '@/store/agentRun'
import { useAgentRunStore } from '@/store/agentRun'
import type { Artifact, Citation } from '@/lib/agent-events'
import { downloadFile } from '@/lib/api'
import { copyText } from '@/lib/utils'
import { useWorkbenchStore } from '@/store/workbench'

marked.setOptions({ gfm: true, breaks: true })

/** 主动消息前缀：后端 ProactiveScheduler 生成消息时添加，前端据此显示「主动跟进」标识。 */
const PROACTIVE_PREFIX = '[PROACTIVE]'

/** 检测并剥离 [PROACTIVE] 前缀，返回 [是否主动消息, 干净文本]。 */
function stripProactive(text: string): [boolean, string] {
  if (text.startsWith(PROACTIVE_PREFIX + ' ')) return [true, text.slice(PROACTIVE_PREFIX.length + 1)]
  if (text.startsWith(PROACTIVE_PREFIX)) return [true, text.slice(PROACTIVE_PREFIX.length).trimStart()]
  return [false, text]
}

/** 凭鉴权头拉取沙箱文件并触发浏览器下载（`<a download>` 无法带 Authorization）。 */
export async function saveBlob(href: string, fallbackName: string): Promise<void> {
  try {
    const { blob, filename } = await downloadFile(href)
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = filename || fallbackName
    document.body.appendChild(a)
    a.click()
    a.remove()
    URL.revokeObjectURL(url)
  } catch {
    // 下载失败（如实例未运行 / 文件不存在）：静默，后续按需接入全局 toast。
  }
}

// openclaw 原生 webchat 的 canvas 标记：`/__openclaw__/canvas/<path>` 链接由 pod
// 内 canvas 服务托管，AgentOS 这条渲染链路不经过它，直接点会落到 portal 源 404。
// 这里把 canvas 资源统一改写为走鉴权下载端点。
const CANVAS_MARKER = '/__openclaw__/canvas/'

/** 把 agent 输出里的 openclaw canvas 标记归一化为可渲染的 markdown 链接。
 *  `[embed url="..." title="..." /]` shortcode → `[title](url)`（AgentOS 不解析 shortcode，
 *  否则原样显示）。返回处理后的文本，其余内容原样保留。 */
export function rewriteAgentText(text: string): string {
  return text.replace(/\[embed\b([^\]]*?)\/?\]/gi, (_m, attrs: string) => {
    const url = /url\s*=\s*["']([^"']+)["']/i.exec(attrs)?.[1]
    if (!url) return ''
    const title = /title\s*=\s*["']([^"']+)["']/i.exec(attrs)?.[1] || '下载'
    return `[${title}](${url})`
  })
}

/** 从锚点 href 解析出 canvas 资源对应的沙箱相对路径（`.openclaw/canvas/<path>`）。
 *  非 canvas 链接 / 含 `..` 越权段返回 null（交由浏览器正常导航）。 */
export function canvasDownloadRelPath(href: string): string | null {
  const i = href.indexOf(CANVAS_MARKER)
  if (i < 0) return null
  let rest = href.slice(i + CANVAS_MARKER.length).split('?')[0].split('#')[0]
  if (!rest) return null
  try {
    rest = decodeURIComponent(rest)
  } catch {
    // 保留原串
  }
  if (rest.split('/').includes('..')) return null
  return `.openclaw/canvas/${rest}`
}

export function Markdown({ text }: { text: string }) {
  const html = useMemo(
    () => DOMPurify.sanitize(marked.parse(rewriteAgentText(text)) as string),
    [text],
  )
  // 拦截 canvas 链接点击：改走鉴权下载（普通外链/锚点照常导航）。
  const onClick = (e: ReactMouseEvent<HTMLDivElement>) => {
    const a = (e.target as HTMLElement).closest('a')
    if (!a) return
    const relPath = canvasDownloadRelPath(a.getAttribute('href') || '')
    if (!relPath) return
    e.preventDefault()
    const sid = useWorkbenchStore.getState().currentSessionId
    if (!sid) return
    const href =
      `/workbench/files/download?session_id=${encodeURIComponent(sid)}` +
      `&path=${encodeURIComponent(relPath)}`
    void saveBlob(href, relPath.split('/').pop() || 'download')
  }
  return <div className="ncb-md" onClick={onClick} dangerouslySetInnerHTML={{ __html: html }} />
}

/* ── tool call (detailed, expandable) ── */
const SOURCE_META: Record<ToolCall['source'], { label: string; icon: IconName }> = {
  builtin: { label: '内置', icon: 'Bolt' },
  skill: { label: '技能', icon: 'Skill' },
  mcp: { label: 'MCP', icon: 'Server' },
  plugin: { label: '插件', icon: 'Plugin' },
  // Shell 命令单列一类：用户要能一眼看出智能体在机器上执行了什么
  shell: { label: 'Shell', icon: 'Terminal' },
}
// 常见工具名 -> 图标。引擎给的是英文工具名（qwenpaw 用蛇形，openclaw 用驼峰），
// 两种写法都收，认不出来时回落到来源图标。
const NAME_ICONS: Record<string, IconName> = {
  web_search: 'Globe',
  websearch: 'Globe',
  web_fetch: 'Globe',
  webfetch: 'Globe',
  browser: 'Globe',
  read_file: 'Folder',
  write_file: 'Folder',
  edit_file: 'Folder',
  read: 'Folder',
  write: 'Folder',
  edit: 'Folder',
  glob: 'Folder',
  grep: 'Code',
  python: 'Code',
  code_interpreter: 'Code',
  staffos_knowledge: 'Server',
  数据库查询: 'Server',
  网页搜索: 'Globe',
  终端命令: 'Terminal',
  代码执行: 'Code',
  文件读写: 'Folder',
  邮件收发: 'Mail',
  图像生成: 'Image',
}

function clip(s: string, n = 88): string {
  return s.length > n ? s.slice(0, n) + '…' : s
}
function toolPreview(tc: ToolCall): string {
  const a = tc.args
  if (a && Object.keys(a).length) {
    const entries = Object.entries(a)
    if (entries.length === 1) {
      const v = entries[0][1]
      return clip(typeof v === 'string' ? v : JSON.stringify(v))
    }
    return clip(JSON.stringify(a))
  }
  return tc.args_raw ? clip(tc.args_raw) : ''
}
function fmtArgs(tc: ToolCall): string {
  if (tc.args && Object.keys(tc.args).length) return JSON.stringify(tc.args, null, 2)
  return tc.args_raw || ''
}
function fmtResult(r: unknown): string {
  if (r == null) return ''
  if (typeof r === 'string') return r
  try {
    return JSON.stringify(r, null, 2)
  } catch {
    return String(r)
  }
}

/* 展开态的详情统一挂在这条竖线下：过程区里只有「行 + 缩进」两级，
   不再出现卡片套卡片。 */
const DETAIL_INDENT: CSSProperties = {
  margin: '1px 0 7px 14px',
  paddingLeft: 11,
  borderLeft: '2px solid var(--line-2)',
}

function DetailBlock({ label, text, danger }: { label: string; text: string; danger?: boolean }) {
  return (
    <div style={{ padding: '5px 0 7px' }}>
      <div
        style={{
          fontSize: 10,
          fontWeight: 600,
          color: 'var(--ink-400)',
          marginBottom: 5,
          textTransform: 'uppercase',
          letterSpacing: '.05em',
        }}
      >
        {label}
      </div>
      <pre
        className="mono"
        style={{
          margin: 0,
          fontSize: 11.5,
          lineHeight: 1.6,
          color: danger ? 'var(--danger)' : 'var(--ink-600)',
          whiteSpace: 'pre-wrap',
          wordBreak: 'break-word',
          maxHeight: 240,
          overflowY: 'auto',
        }}
      >
        {text}
      </pre>
    </div>
  )
}

/**
 * 从委派工具卡的入参里取子 run id。
 *
 * 编排每次委派另建一条子 run（挂 `parent_run_id` + `dispatch_run_id`），把被
 * 委派者的思考、工具调用、正文完整落到它名下；父流用一张工具卡表达这次委派，
 * `child_run_id` 放在 args 里供下钻（见 `dispatch/orchestrator.py` 的模块说明）。
 */
function childRunIdOf(tc: ToolCall): string | null {
  const id = tc.args?.child_run_id
  return typeof id === 'string' && id ? id : null
}

/**
 * 子 run 的执行过程。
 *
 * 子 run 的事件**只落库不进 SSE**——两条 run 的事件编号各自从 1 开始，混进同一
 * 条流会让断线重连的锚点不再单调。所以这里点开时单独拉一次。
 */
function ChildRunDetail({ runId }: { runId: string }) {
  const run = useAgentRunStore((s) => s.runs[runId])
  const state = useAgentRunStore((s) => s.loadedRuns[runId])
  const loadRun = useAgentRunStore((s) => s.loadRun)
  useEffect(() => { void loadRun(runId) }, [runId, loadRun])

  if (state === 'failed') {
    return <div style={{ padding: '4px 0', fontSize: 12, color: 'var(--ink-400)' }}>执行过程拉取失败</div>
  }
  if (!run || state === 'loading') {
    return <div style={{ padding: '4px 0', fontSize: 12, color: 'var(--ink-400)' }}>正在加载执行过程…</div>
  }
  const segments = buildRunSegments(run)
  if (segments.length === 0) {
    return <div style={{ padding: '4px 0', fontSize: 12, color: 'var(--ink-400)' }}>这条委派没有留下执行过程</div>
  }
  return (
    <div style={{ padding: '2px 0 4px' }}>
      {segments.map((seg) => {
        if (seg.kind === 'thinking') return <ThinkingBlock key={seg.key} text={seg.text} />
        if (seg.kind === 'tool') {
          const child = run.tool_calls[seg.callId]
          // 只下钻一层：编排本期不做嵌套委派，真出现了也不该在一张卡里无限展开。
          return child ? <ToolCallCard key={seg.key} tc={child} nested /> : null
        }
        if (seg.kind === 'text') return <ProcessNote key={seg.key} text={seg.text} />
        return null
      })}
    </div>
  )
}

export function ToolCallCard({ tc, nested = false }: { tc: ToolCall; nested?: boolean }) {
  const running = tc.status === 'running'
  const failed = tc.status === 'failed'
  const childRunId = nested ? null : childRunIdOf(tc)
  // 失败的工具默认展开，立即暴露错误详情；其余保持折叠并尊重用户手动切换。
  const [open, setOpen] = useState(failed)
  useEffect(() => {
    if (failed) setOpen(true)
  }, [failed])
  const meta = SOURCE_META[tc.source] || SOURCE_META.builtin
  const G = Icon[NAME_ICONS[(tc.name || '').toLowerCase()] || NAME_ICONS[tc.name] || meta.icon]
  const pv = toolPreview(tc)
  const argsStr = fmtArgs(tc)
  const resStr = fmtResult(tc.result)
  const hasDetail = !!argsStr || !!resStr || !!tc.error || !!childRunId
  return (
    <div style={{ marginBottom: 1 }}>
      <button
        className="ncb-proc-row"
        onClick={() => hasDetail && setOpen((o) => !o)}
        style={{
          width: '100%',
          display: 'flex',
          alignItems: 'center',
          gap: 8,
          padding: '4px 7px',
          border: 'none',
          borderRadius: 7,
          background: 'transparent',
          cursor: hasDetail ? 'pointer' : 'default',
          textAlign: 'left',
        }}
      >
        {hasDetail && (
          <Icon.ChevronR
            size={13}
            style={{ color: 'var(--ink-400)', flex: 'none', transform: open ? 'rotate(90deg)' : 'none', transition: 'transform .15s' }}
          />
        )}
        <G size={15} style={{ color: 'var(--ink-500)', flex: 'none' }} />
        <span style={{ fontSize: 12.5, fontWeight: 600, color: 'var(--ink-800)', whiteSpace: 'nowrap', flex: 'none' }}>{tc.name}</span>
        <span
          className="mono"
          style={{ fontSize: 10, color: 'var(--ink-400)', background: 'var(--hover)', borderRadius: 5, padding: '0 5px', flex: 'none' }}
        >
          {meta.label}
        </span>
        {pv && (
          <span
            className="mono"
            style={{ fontSize: 11.5, color: 'var(--ink-400)', flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
          >
            {pv}
          </span>
        )}
        <span style={{ marginLeft: 'auto', flex: 'none', display: 'inline-flex', alignItems: 'center', gap: 5 }}>
          {running ? (
            <Icon.Clock size={14} style={{ color: 'var(--run)', animation: 'ncb-spin 3s linear infinite' }} />
          ) : failed ? (
            <Icon.Close size={14} style={{ color: 'var(--danger)' }} />
          ) : (
            <Icon.Check size={14} style={{ color: 'var(--ok)' }} />
          )}
          {tc.latency_ms != null && !running && (
            <span className="mono" style={{ fontSize: 10.5, color: 'var(--ink-400)' }}>
              {tc.latency_ms}ms
            </span>
          )}
        </span>
      </button>
      {open && hasDetail && (
        <div style={DETAIL_INDENT}>
          {argsStr && <DetailBlock label="输入参数" text={argsStr} />}
          {resStr && <DetailBlock label="返回结果" text={resStr} />}
          {tc.error && <DetailBlock label="错误" text={tc.error} danger />}
          {childRunId && (
            <>
              <div style={{ padding: '6px 0 2px', fontSize: 11, fontWeight: 600, color: 'var(--ink-400)' }}>
                该员工的执行过程
              </div>
              <ChildRunDetail runId={childRunId} />
            </>
          )}
        </div>
      )}
    </div>
  )
}

/* ── tool approval ──
   引擎（qwenpaw）的 tool guard 拦下高风险工具时，agent 循环会阻塞等待用户放行，
   到点未处理按拒绝走。这里把等待渲染成可操作的卡片，而不是一段无从下手的提示。 */
const SEVERITY_STYLE: Record<string, { label: string; color: string; bg: string }> = {
  CRITICAL: { label: '严重', color: 'var(--danger)', bg: '#f7ecea' },
  HIGH: { label: '高', color: 'var(--danger)', bg: '#f7ecea' },
  MEDIUM: { label: '中', color: 'var(--run)', bg: 'var(--run-bg)' },
  LOW: { label: '低', color: 'var(--ok)', bg: 'var(--ok-bg)' },
  INFO: { label: '提示', color: 'var(--info)', bg: 'var(--info-bg)' },
}

const APPROVAL_RESULT: Record<string, { text: string; color: string }> = {
  approved: { text: '已批准', color: 'var(--ok)' },
  denied: { text: '已拒绝', color: 'var(--danger)' },
  expired: { text: '已超时，本次调用按拒绝处理', color: 'var(--ink-400)' },
}

/** 剩余秒数，null 表示没有倒计时信息。到点返回 0。 */
function approvalRemainingMs(expiresAt: string | null | undefined, now: number): number | null {
  if (!expiresAt) return null
  const ts = Date.parse(expiresAt)
  if (!Number.isFinite(ts)) return null
  return Math.max(0, ts - now)
}

export function ApprovalCard({ runId, ap }: { runId: string; ap: ApprovalRequest }) {
  const submitApproval = useWorkbenchStore((s) => s.submitApproval)
  const [busy, setBusy] = useState(false)
  const [failure, setFailure] = useState<string | null>(null)
  const [now, setNow] = useState(() => Date.now())
  const pending = ap.status === 'pending'
  useEffect(() => {
    if (!pending) return
    const t = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(t)
  }, [pending])

  const remaining = approvalRemainingMs(ap.expires_at, now)
  // 倒计时归零：引擎那边已按拒绝返回，按钮不再可点。
  const expired = remaining != null && remaining <= 0
  const actionable = pending && !expired && !busy
  const sev = SEVERITY_STYLE[(ap.severity || '').toUpperCase()] ?? SEVERITY_STYLE.MEDIUM
  // AskUserQuestion 是「智能体在问用户」，走审批通道只因为它同样要阻塞等人回应。
  // 能解析出问题就渲染成问答表单，解析不出（结构化入参没下发）退回普通审批卡片。
  const questions = useMemo(() => askQuestionsOf(ap), [ap])
  const asking = questions.length > 0
  const result = pending
    ? expired ? APPROVAL_RESULT.expired : null
    : APPROVAL_RESULT[ap.status] ?? null

  // 待办的审批必须完整展开（摘要和参数是判断依据）；一旦有了结论就自动折叠成一行，
  // 会话里堆几十张已处理的卡片时不再挤占版面。用户点表头仍可展开回看。
  const resolved = !!result
  const hasDetail = !!ap.summary || !!ap.params_text || !!ap.params
  const [open, setOpen] = useState(!resolved)
  useEffect(() => {
    setOpen(!resolved)
  }, [resolved])

  // 审批是阻塞性交互：送达失败必须当场告诉用户（实例掉线 / run 已结束），
  // 否则点了没反应会被误当成界面卡住。后端给的原因直接透出——「AI 员工未连接」
  // 该等重连，「Run 已结束」重试多少次都没用，两者的处置完全不同。
  const decide = (decision: 'approve' | 'deny', scope?: 'exact' | 'similar') => {
    setBusy(true)
    setFailure(null)
    void submitApproval(runId, ap.request_id, decision, scope)
      .then((res) => setFailure(res.ok ? null : (res.message || '决策未送达，请重试')))
      .finally(() => setBusy(false))
  }

  return (
    <div
      style={
        // 已有结论的审批只是执行过程的一条记录，跟工具行同级扁平排列；
        // 还在等人的是要当场操作的入口，保留描边卡片把它从过程里拎出来。
        resolved
          ? { marginBottom: 1 }
          : {
              border: `1px solid ${pending && !expired ? sev.color : 'var(--line-2)'}`,
              borderRadius: 11,
              background: 'var(--panel)',
              marginBottom: 8,
              overflow: 'hidden',
            }
      }
    >
      <button
        className={resolved ? 'ncb-proc-row' : undefined}
        onClick={() => hasDetail && setOpen((o) => !o)}
        style={{
          width: '100%', display: 'flex', alignItems: 'center',
          gap: resolved ? 8 : 9,
          padding: resolved ? '4px 7px' : '9px 11px',
          borderRadius: resolved ? 7 : 0,
          border: 'none',
          background: resolved ? 'transparent' : 'var(--rail)',
          textAlign: 'left',
          cursor: hasDetail ? 'pointer' : 'default',
        }}
      >
        {hasDetail && (
          <Icon.ChevronR
            size={13}
            style={{ color: 'var(--ink-400)', flex: 'none', transform: open ? 'rotate(90deg)' : 'none', transition: 'transform .15s' }}
          />
        )}
        {asking
          ? <Icon.Help size={15} style={{ color: 'var(--info)', flex: 'none' }} />
          : <Icon.Shield size={15} style={{ color: sev.color, flex: 'none' }} />}
        <span style={{ fontSize: 12.5, fontWeight: 600, color: 'var(--ink-800)', flex: 'none' }}>
          {asking ? '需要你的输入' : '需要你的授权'}
        </span>
        {!asking && (
          <span
            style={{
              fontSize: 10, fontWeight: 600, color: sev.color, background: sev.bg,
              borderRadius: 5, padding: '1px 6px', flex: 'none',
            }}
          >
            {sev.label}
          </span>
        )}
        <span
          className="mono"
          style={{ fontSize: 11.5, color: 'var(--ink-500)', flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
        >
          {ap.tool_name}
        </span>
        {pending && !expired && remaining != null && (
          <span className="mono" style={{ fontSize: 10.5, color: 'var(--ink-400)', flex: 'none' }}>
            剩余 {Math.ceil(remaining / 1000)}s
          </span>
        )}
        {result && (
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5, fontSize: 11.5, color: result.color, flex: 'none' }}>
            {ap.status === 'denied' || expired ? <Icon.Close size={13} /> : <Icon.Check size={13} />}
            {/* 提问的结论是「答了没有」，不是「放没放行」 */}
            {asking && ap.status === 'approved' ? '已回答' : result.text}
            {!asking && ap.scope === 'similar' && '（同类已放行）'}
          </span>
        )}
      </button>
      {open && (
        <div style={resolved ? DETAIL_INDENT : undefined}>
          {ap.summary && !asking && (
            <div style={{ padding: resolved ? '4px 0 2px' : '10px 12px', fontSize: 12.5, lineHeight: 1.7, color: 'var(--ink-600)' }}>
              <Markdown text={ap.summary} />
            </div>
          )}
          {asking && <AskQuestionForm runId={runId} ap={ap} questions={questions} />}
          {!asking && (ap.params || ap.params_text) && (
            <ApprovalParams params={ap.params} paramsText={ap.params_text} flat={resolved} />
          )}
        </div>
      )}
      {!result && !asking && (
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '10px 12px', borderTop: '1px solid var(--line)' }}>
          <Btn variant="primary" size="sm" onClick={() => decide('approve', 'exact')} disabled={!actionable}>
            仅此一次
          </Btn>
          <Btn variant="ghost" size="sm" onClick={() => decide('approve', 'similar')} disabled={!actionable}>
            始终允许
          </Btn>
          <Btn variant="ghost" size="sm" onClick={() => decide('deny')} disabled={!actionable}>
            拒绝
          </Btn>
          {failure ? (
            <span style={{ fontSize: 11.5, color: 'var(--danger)', marginLeft: 'auto' }}>
              {failure}
            </span>
          ) : (
            ap.similar_target && ap.similar_target !== ap.exact_target && (
              <span className="mono" style={{ fontSize: 10.5, color: 'var(--ink-400)', marginLeft: 'auto' }}>
                始终允许将放行 {clip(ap.similar_target, 40)}
              </span>
            )
          )}
        </div>
      )}
    </div>
  )
}

/* ── knowledge-base / source citations（参照 Dify 回复底部"引用"文件列表）── */
const CITE_EXT_COLOR: [RegExp, string][] = [
  [/\.(xlsx?|csv)$/i, '#1a7f4b'],
  [/\.docx?$/i, '#2664c7'],
  [/\.pptx?$/i, '#d24726'],
  [/\.pdf$/i, '#d92d20'],
]
function citeIconColor(title: string): string {
  for (const [re, color] of CITE_EXT_COLOR) if (re.test(title)) return color
  return 'var(--ink-400)'
}
export function Citations({ items }: { items: Citation[] }) {
  const [openId, setOpenId] = useState<string | null>(null)
  return (
    <div style={{ marginTop: 14, borderTop: '1px solid var(--line)', paddingTop: 10 }}>
      <div style={{ fontSize: 12, color: 'var(--ink-400)', marginBottom: 6 }}>引用</div>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
        {items.map((c) => {
          const CiteIco = c.source_type === 'url' ? Icon.Globe : c.source_type === 'memory' ? Icon.Book : Icon.Doc
          const open = openId === c.id
          return (
            <div key={c.id} style={{ minWidth: 0 }}>
              <button
                onClick={() => setOpenId(open ? null : c.id)}
                title={c.location ? `${c.title}（${c.location}）` : c.title}
                style={{
                  display: 'flex', alignItems: 'center', gap: 7, minWidth: 0, width: '100%',
                  background: 'none', border: 'none', padding: 0, cursor: 'pointer', textAlign: 'left',
                }}
              >
                <CiteIco size={14} style={{ color: citeIconColor(c.title), flex: 'none' }} />
                <span style={{ fontSize: 12.5, color: 'var(--ink-600)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                  {c.title}
                </span>
                <Icon.Chevron
                  size={12}
                  style={{
                    color: 'var(--ink-300)', flex: 'none',
                    transform: open ? 'rotate(180deg)' : 'none', transition: 'transform .15s',
                  }}
                />
              </button>
              {open && (
                <div
                  className="ncb-fade"
                  style={{
                    margin: '6px 0 4px 21px', padding: '10px 12px',
                    border: '1px solid var(--line-2)', borderRadius: 10, background: 'var(--rail)',
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                    {c.location && (
                      <span
                        className="mono"
                        style={{
                          fontSize: 11, color: 'var(--ink-400)', flex: 'none',
                          border: '1px solid var(--line-2)', borderRadius: 5, padding: '1px 6px',
                        }}
                      >
                        {c.location}
                      </span>
                    )}
                    {c.source_type === 'kb' && c.kb_id && (
                      <a
                        href={`/knowledge/${encodeURIComponent(c.kb_id)}`}
                        target="_blank"
                        rel="noreferrer"
                        style={{
                          marginLeft: 'auto', display: 'inline-flex', alignItems: 'center', gap: 3,
                          fontSize: 12, color: 'var(--accent)', textDecoration: 'none', flex: 'none',
                        }}
                      >
                        跳转至知识库 <Icon.ArrowUpR size={12} />
                      </a>
                    )}
                  </div>
                  {c.snippet ? (
                    <div
                      style={{
                        marginTop: 8, fontSize: 12.5, color: 'var(--ink-600)', lineHeight: 1.7,
                        whiteSpace: 'pre-wrap', overflowWrap: 'break-word', maxHeight: 260, overflowY: 'auto',
                      }}
                    >
                      {c.snippet}
                    </div>
                  ) : (
                    <div style={{ marginTop: 8, fontSize: 12, color: 'var(--ink-300)' }}>无召回内容</div>
                  )}
                </div>
              )}
            </div>
          )
        })}
      </div>
    </div>
  )
}

function formatFileSize(bytes: number | null | undefined): string {
  if (!bytes || bytes <= 0) return ''
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

/** 对话内 inline 产物下载区：将本次 run 产出的文件以可点击的 chip 形式直接
 *  渲染在回复正文之后，用户无需跳转到右侧面板即可下载。 */
export function InlineArtifacts({ artifacts }: { artifacts: Artifact[] }) {
  const downloadable = artifacts.filter((a) => a.url)
  if (downloadable.length === 0) return null
  return (
    <div style={{ marginTop: 12, display: 'flex', flexWrap: 'wrap', gap: 8 }}>
      {downloadable.map((a) => {
        const sizeStr = formatFileSize(a.size)
        return (
          <button
            key={a.id}
            onClick={() => void saveBlob(a.url!, a.name)}
            title={`下载 ${a.name}`}
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: 8,
              padding: '7px 12px',
              border: '1px solid var(--line-2)',
              borderRadius: 9,
              background: 'var(--rail)',
              fontSize: 12.5,
              color: 'var(--ink-700)',
              transition: 'border-color .15s, background .15s',
            }}
          >
            <Icon.File size={14} style={{ color: 'var(--ink-500)', flex: 'none' }} />
            <span style={{ fontWeight: 500, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', maxWidth: 200 }}>
              {a.name}
            </span>
            {sizeStr && (
              <span className="mono" style={{ fontSize: 10.5, color: 'var(--ink-400)', flex: 'none' }}>
                {sizeStr}
              </span>
            )}
            <Icon.Download size={13} style={{ color: 'var(--accent)', flex: 'none' }} />
          </button>
        )
      })}
    </div>
  )
}

function formatMessageTime(ts?: string): string | undefined {
  if (!ts) return undefined
  const d = new Date(ts)
  if (isNaN(d.getTime())) return undefined
  const now = new Date()
  const sameDay = d.toDateString() === now.toDateString()
  const pad = (n: number) => n.toString().padStart(2, '0')
  const hm = `${pad(d.getHours())}:${pad(d.getMinutes())}`
  if (sameDay) return hm
  return `${d.getMonth() + 1}/${d.getDate()} ${hm}`
}

function AgentHeader({ agent, time }: { agent: Agent; time?: string }) {
  const tooltip = formatMessageTime(time)
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 9, marginBottom: 10 }}>
      <span title={tooltip}>
        <Avatar agent={agent} size={26} />
      </span>
      <span style={{ fontSize: 14, fontWeight: 600, whiteSpace: 'nowrap' }}>{agent.name}</span>
    </div>
  )
}

function MsgActions({ text }: { text: string }) {
  const [copied, setCopied] = useState(false)
  const onCopy = async () => {
    if (!(await copyText(text))) return
    setCopied(true)
    window.setTimeout(() => setCopied(false), 1500)
  }
  return (
    <div style={{ display: 'flex', gap: 4, marginTop: 6 }}>
      {(
        [
          ['Copy', '复制'],
          ['ThumbUp', '赞'],
          ['ThumbDn', '踩'],
        ] as [IconName, string][]
      ).map(([ic, t]) => {
        const G = ic === 'Copy' && copied ? Icon.Check : Icon[ic]
        return (
          <button
            key={ic}
            title={ic === 'Copy' ? (copied ? '已复制' : t) : t}
            onClick={ic === 'Copy' ? () => void onCopy() : undefined}
            style={{
              border: 'none',
              background: 'transparent',
              color: 'var(--ink-400)',
              padding: 6,
              borderRadius: 7,
              display: 'flex',
              cursor: 'pointer',
            }}
            onMouseEnter={(e) => {
              e.currentTarget.style.background = 'var(--hover)'
              e.currentTarget.style.color = 'var(--ink-600)'
            }}
            onMouseLeave={(e) => {
              e.currentTarget.style.background = 'transparent'
              e.currentTarget.style.color = 'var(--ink-400)'
            }}
          >
            <G size={16} />
          </button>
        )
      })}
    </div>
  )
}

function UserBubble({ text, files, time }: { text: string; files?: { id: string; name: string }[]; time?: string }) {
  const user = useWorkbenchStore((s) => s.currentUser)
  const tooltip = formatMessageTime(time)
  const userName = user?.name || '我'
  const timeStr = formatMessageTime(time)
  const [isProactive, cleanText] = stripProactive(text)
  return (
    <div className="ncb-fade" style={{ display: 'flex', justifyContent: 'flex-end', marginBottom: 26, gap: 8, alignItems: 'flex-start' }}>
      <div style={{ maxWidth: '76%', display: 'flex', flexDirection: 'column', alignItems: 'flex-end', gap: 6 }}>
        {isProactive && (
          <span
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: 5,
              fontSize: 11.5,
              fontWeight: 600,
              color: '#00BA88',
              background: 'rgba(0,186,136,0.08)',
              borderRadius: 8,
              padding: '3px 8px',
              flex: 'none',
            }}
          >
            <Icon.Brain size={13} />
            主动跟进
          </span>
        )}
        {files && files.length > 0 && (
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, justifyContent: 'flex-end' }}>
            {files.map((f) => (
              <span
                key={f.id}
                style={{
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: 6,
                  padding: '5px 9px',
                  border: '1px solid var(--line-2)',
                  borderRadius: 9,
                  background: '#fff',
                  fontSize: 12,
                  color: 'var(--ink-700)',
                }}
              >
                <Icon.File size={13} style={{ color: 'var(--ink-500)' }} />
                {f.name}
              </span>
            ))}
          </div>
        )}
        {cleanText && (
          <div
            style={{
              background: 'var(--accent)',
              color: '#fff',
              padding: '11px 16px',
              borderRadius: '16px 16px 4px 16px',
              fontSize: 15,
              lineHeight: 1.6,
              whiteSpace: 'pre-wrap',
            }}
          >
            {cleanText}
          </div>
        )}
        {timeStr && (
          <span className="mono" style={{ fontSize: 10.5, color: 'var(--ink-300)' }}>{timeStr}</span>
        )}
      </div>
      <UserAvatar name={userName} avatarUrl={user?.avatar_url} size={26} title={tooltip} />
    </div>
  )
}

export function ThinkingDots() {
  return (
    <span style={{ display: 'inline-flex', gap: 4, alignItems: 'center', height: 20 }}>
      {[0, 1, 2].map((i) => (
        <span
          key={i}
          style={{
            width: 6,
            height: 6,
            borderRadius: '50%',
            background: 'var(--ink-400)',
            animation: 'ncb-blink 1.2s ease-in-out infinite',
            animationDelay: `${i * 0.18}s`,
          }}
        />
      ))}
    </span>
  )
}

/* ── run timeline ──
   把事件流（run.events）折叠成「思考 / 工具 / 文本」有序段，忠实还原智能体
   执行顺序：思考 → 调用工具 → 再思考 → 输出，而非把工具全部堆在最上方。
   工具段只持有 call_id，渲染时从 run.tool_calls 取实时状态/结果。 */
type RunSegment =
  | { kind: 'thinking'; key: string; ts: string; text: string }
  | { kind: 'tool'; key: string; ts: string; callId: string }
  // resolved：用户已批准/拒绝或已超时。已有结论的审批属于执行过程，进折叠区；
  // 还在等人的必须留在外面，折起来就没法操作了。
  | { kind: 'approval'; key: string; ts: string; requestId: string; resolved: boolean }
  | { kind: 'text'; key: string; ts: string; text: string }
  // 换人标记。一条 run 的输出可能来自多位员工（通用助手把活派出去后转发对方的
  // 产出），没有这条分隔线，后面的文字会被误读成上一位说的。
  | { kind: 'handoff'; key: string; ts: string; to: string; reason: string | null }

/** 审批是否已有结论。状态未知（事件先于审批快照到达）按「还在等」处理，宁可多留在外面。 */
function approvalResolved(run: AgentRun, requestId: string): boolean {
  const ap = run.approvals[requestId]
  return !!ap && ap.status !== 'pending'
}

function buildRunSegments(run: AgentRun): RunSegment[] {
  const segs: RunSegment[] = []
  let seq = 0
  for (const ev of run.events) {
    if (ev.type === 'thinking.delta') {
      // 只与上一段同类合并：连续的 thinking 增量仍然只产生一个 ThinkingBlock
      // （不会每个 token 一个折叠头），而工具调用之后的新一轮思考另起一段。
      // 回填到第一个思考段会把后一轮的推理挪到工具调用之前，时间序就错了；
      // 多个折叠头的问题由下面的 ProcessGroup 收成一组解决。
      const last = segs[segs.length - 1]
      if (last && last.kind === 'thinking') last.text += ev.delta
      else segs.push({ kind: 'thinking', key: `think-${seq++}`, ts: ev.ts, text: ev.delta })
    } else if (ev.type === 'tool.invoked') {
      segs.push({ kind: 'tool', key: `tool-${ev.call_id}`, ts: ev.ts, callId: ev.call_id })
    } else if (ev.type === 'approval.required') {
      segs.push({ kind: 'approval', key: `approval-${ev.request_id}`, ts: ev.ts, requestId: ev.request_id, resolved: approvalResolved(run, ev.request_id) })
    } else if (ev.type === 'agent.handoff') {
      segs.push({ kind: 'handoff', key: `handoff-${seq++}`, ts: ev.ts, to: ev.to, reason: ev.reason ?? null })
    } else if (ev.type === 'message.delta') {
      const last = segs[segs.length - 1]
      if (last && last.kind === 'text') last.text += ev.delta
      else segs.push({ kind: 'text', key: `text-${seq++}`, ts: ev.ts, text: ev.delta })
    }
  }
  // 回退：历史 run 若未携带事件流，按桶（思考 → 工具 → 答案）兜底，保证不空白。
  if (segs.length === 0) {
    const ts = run.started_at ?? ''
    if (run.thinking_text) segs.push({ kind: 'thinking', key: 'think-0', ts, text: run.thinking_text })
    for (const tc of Object.values(run.tool_calls)) segs.push({ kind: 'tool', key: `tool-${tc.call_id}`, ts: tc.started_at, callId: tc.call_id })
    for (const ap of Object.values(run.approvals)) segs.push({ kind: 'approval', key: `approval-${ap.request_id}`, ts, requestId: ap.request_id, resolved: ap.status !== 'pending' })
    if (run.final_answer) segs.push({ kind: 'text', key: 'text-0', ts, text: run.final_answer })
  }
  return segs
}

/* ── 过程 / 正文切分 ──
   引擎在工具之间会穿插叙述性文字（「正在为您查询…」「换个渠道再试」），它和
   思考、工具调用一样属于执行过程，不是这一轮要交付的答复。按段类型挑正文，
   会把这些叙述全部提到最终回复里：读者那边是一堆前言压着结论，过程区那边又被
   抽走了叙述只剩孤零零的工具行，两边都不连贯。

   真正的回复只可能落在最后：从末尾往前吃连续的正文段，那一截才是答复，其余
   一律留在过程区并保持原始顺序。还在等人的审批是唯一的例外——折起来就点不到，
   必须单独拎到过程区外。 */
export type RunSplit = {
  /** 折叠区内容：思考 / 工具 / 换人 / 已决议审批 / 中途叙述，原始顺序 */
  process: RunSegment[]
  /** 最终回复：末尾连续的正文段 */
  reply: Extract<RunSegment, { kind: 'text' }>[]
  /** 还在等人的审批，渲染在折叠区之外 */
  pendingApprovals: Extract<RunSegment, { kind: 'approval' }>[]
}

/** 还在等人的审批：状态未知按「还在等」处理，宁可多留在外面。 */
function isPendingApproval(seg: RunSegment): boolean {
  return seg.kind === 'approval' && !seg.resolved
}

export function splitRunSegments(segs: RunSegment[]): RunSplit {
  let cut = segs.length
  while (cut > 0 && segs[cut - 1].kind === 'text') cut--
  return {
    process: segs.slice(0, cut).filter((seg) => !isPendingApproval(seg)),
    reply: segs.slice(cut) as Extract<RunSegment, { kind: 'text' }>[],
    pendingApprovals: segs.filter(isPendingApproval) as Extract<RunSegment, { kind: 'approval' }>[],
  }
}

// 过程里的叙述：引擎边干边说的那几句（「正在查询…」「换个渠道再试」）。
// 和工具行同级平铺，字色压低——是过程的旁白，不跟最终回复抢阅读焦点。
export function ProcessNote({ text }: { text: string }) {
  return (
    <div className="ncb-proc-note" style={{ padding: '2px 7px 5px' }}>
      <Markdown text={text} />
    </div>
  )
}

// 换人分隔线：接下来的内容出自另一位员工。
function HandoffLine({ to, reason }: { to: string; reason: string | null }) {
  return (
    <div
      style={{
        display: 'flex', alignItems: 'center', gap: 8, margin: '7px 7px 6px',
        fontSize: 12, color: 'var(--ink-400)',
      }}
    >
      <Icon.ArrowUpR size={13} style={{ flex: 'none', transform: 'rotate(45deg)' }} />
      <span style={{ flex: 'none', color: 'var(--ink-600)', fontWeight: 500 }}>交给 {to}</span>
      {reason && (
        <span style={{ minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
          · {reason}
        </span>
      )}
      <span style={{ flex: 1, height: 1, background: 'var(--line-2)' }} />
    </div>
  )
}

// 思考段：折叠展示。运行中的「实时思考」（最后一段且 run 未结束）默认展开，
// 边流式边呈现；用户手动切换后以其选择为准。
export function ThinkingBlock({ text, live }: { text: string; live?: boolean }) {
  const [override, setOverride] = useState<boolean | null>(null)
  const open = override ?? !!live
  return (
    <div style={{ marginBottom: 1 }}>
      <button
        className="ncb-proc-row"
        onClick={() => setOverride(!open)}
        style={{
          display: 'inline-flex',
          alignItems: 'center',
          gap: 6,
          border: 'none',
          borderRadius: 7,
          background: 'transparent',
          color: 'var(--ink-400)',
          fontSize: 12.5,
          cursor: 'pointer',
          padding: '4px 7px',
        }}
      >
        <Icon.Sparkle size={13} style={live ? { animation: 'ncb-blink 1.2s ease-in-out infinite' } : undefined} />
        {live ? '思考中…' : '思考过程'}
        <Icon.Chevron size={13} style={{ transform: open ? 'none' : 'rotate(-90deg)', transition: 'transform .15s' }} />
      </button>
      {open && (
        <div
          style={{
            ...DETAIL_INDENT,
            padding: '2px 0 2px 11px',
            fontSize: 13,
            lineHeight: 1.6,
            color: 'var(--ink-500)',
            whiteSpace: 'pre-wrap',
          }}
        >
          {text}
        </div>
      )}
    </div>
  )
}

/**
 * 正式回复前的所有过程整体折叠为一个块。
 * 这是一个纯折叠壳：展开后按原始顺序渲染 children（思考 + 工具交替出现），
 * 折叠时只显示状态行（已完成 · 耗时XX / 处理中…）+ 摘要。
 * 不合并、不重排——children 里的内容就是实际流式输出的顺序。
 */
export function PreReplyFold({
  live,
  elapsedMs,
  summary,
  children,
}: {
  live: boolean
  elapsedMs?: number
  /** 折叠态摘要文本（如 "3 次工具调用"），可选 */
  summary?: string
  /** 展开时按原始顺序渲染的内容（思考段 + 工具卡片交替） */
  children?: ReactNode
}) {
  const [override, setOverride] = useState<boolean | null>(null)

  // 运行中默认展开；用户手动切换后以其为准。
  const open = override ?? live

  const elapsed = elapsedMs ?? 0

  const label = live
    ? `处理中…`
    : `已完成${elapsed > 0 ? ` · 耗时 ${formatElapsed(elapsed)}` : ''}`

  return (
    <div
      style={{
        border: '1px solid var(--line-2)',
        borderRadius: 11,
        background: 'var(--rail)',
        marginBottom: 10,
        overflow: 'hidden',
      }}
    >
      <button
        onClick={() => setOverride(!open)}
        aria-expanded={open}
        style={{
          width: '100%',
          display: 'flex',
          alignItems: 'center',
          gap: 8,
          padding: '8px 11px',
          border: 'none',
          background: 'transparent',
          textAlign: 'left',
        }}
      >
        {live ? (
          <Icon.Clock size={14} style={{ color: 'var(--run)', flex: 'none', animation: 'ncb-spin 3s linear infinite' }} />
        ) : (
          <Icon.Bolt size={14} style={{ color: 'var(--ink-500)', flex: 'none' }} />
        )}
        <span
          style={{
            fontSize: 12.5,
            fontWeight: 600,
            color: 'var(--ink-800)',
            flex: 'none',
            ...(live ? { animation: 'ncb-blink 1.6s ease-in-out infinite' } : {}),
          }}
        >
          {label}
        </span>
        {!open && summary && (
          <span
            className="mono"
            style={{
              fontSize: 11.5,
              color: 'var(--ink-400)',
              overflow: 'hidden',
              textOverflow: 'ellipsis',
              whiteSpace: 'nowrap',
            }}
          >
            {summary}
          </span>
        )}
        <span style={{ flex: 1 }} />
        <Icon.Chevron
          size={14}
          style={{
            color: 'var(--ink-400)',
            flex: 'none',
            transform: open ? 'none' : 'rotate(-90deg)',
            transition: 'transform .15s',
          }}
        />
      </button>
      {open && children && (
        <div style={{ padding: '1px 6px 7px' }}>
          {children}
        </div>
      )}
    </div>
  )
}

function formatElapsed(ms: number): string {
  const s = Math.floor(ms / 1000)
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  return `${m}m${s % 60}s`
}

// 常驻运行态指示（参考 PilotDeck 的 live status）：只要 run 未结束就显示，让
// 用户始终知道后台仍在处理。文案随当前动作切换——正在调用某工具 / 已开始生成
// 回复 / 否则思考中——并带每秒刷新的已用时计数。
function RunLiveStatus({ run }: { run: AgentRun }) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const t = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(t)
  }, [])
  const startedMs = run.started_at ? Date.parse(run.started_at) : now
  const elapsed = Math.max(0, now - (Number.isFinite(startedMs) ? startedMs : now))
  const runningTool = Object.values(run.tool_calls).find((c) => c.status === 'running')
  // run.progress 排最前：那是引擎自己报的「我在干什么」（目前只有上下文压缩），
  // 比这里按工具/正文猜出来的准。它恰恰出现在没有工具在跑、正文也还没开始的
  // 空档——不报的话这段时间界面上只有一个「思考中…」，看着像卡住了。
  const label = run.progress
    || (runningTool ? `正在调用 ${runningTool.name}…` : run.final_answer ? '生成回复中…' : '思考中…')
  return (
    <div
      role="status"
      aria-live="polite"
      style={{ display: 'inline-flex', alignItems: 'center', gap: 8, marginTop: 4, fontSize: 12.5, color: 'var(--ink-400)' }}
    >
      <Icon.Clock size={14} style={{ color: 'var(--run)', animation: 'ncb-spin 3s linear infinite' }} />
      <span style={{ animation: 'ncb-blink 1.6s ease-in-out infinite' }}>{label}</span>
      <span className="mono" style={{ fontSize: 11, color: 'var(--ink-300)' }}>
        · {formatElapsed(elapsed)}
      </span>
    </div>
  )
}

/**
 * 「这条回复不是你问出来的」。
 *
 * 智能体的后台任务跑完后引擎会自己开一轮做汇报，那一轮没有用户提问，在时间线上
 * 直接跟着上一轮的「已完成」。不标一下的话，用户会以为是自己哪句话触发的。
 * 视觉与用户侧的「主动跟进」徽章（见 UserBubble）成对。
 */
function BackgroundReportBadge() {
  return (
    <span
      style={{
        display: 'inline-flex',
        alignItems: 'center',
        gap: 5,
        fontSize: 11.5,
        fontWeight: 600,
        color: '#00BA88',
        background: 'rgba(0,186,136,0.08)',
        borderRadius: 8,
        padding: '3px 8px',
        marginBottom: 8,
      }}
    >
      <Icon.Brain size={13} />
      后台任务完成 · 自动汇报
    </span>
  )
}

function RunMessage({ run, agent }: { run: AgentRun; agent: Agent }) {
  const segments = buildRunSegments(run)
  const running = run.status === 'running' || run.status === 'planning' || run.status === 'pending'
  const runTime = run.started_at ?? undefined

  // 过程段与正文段的切分见 splitRunSegments：中途叙述算过程，只有末尾连续的
  // 正文段才是这一轮的答复。
  const { process: processSegs, reply: replySegs, pendingApprovals: pendingApprovalSegs } =
    splitRunSegments(segments)
  const hasReply = replySegs.length > 0
  const hasPreReply = processSegs.length > 0

  // 复制只取正文段落：思考过程与工具卡片不属于用户想复制的「回复内容」
  const replyText = replySegs.map((s) => s.text).join('\n\n')

  // 计算耗时
  const elapsedMs = (() => {
    const startedMs = run.started_at ? Date.parse(run.started_at) : 0
    if (!Number.isFinite(startedMs) || startedMs === 0) return undefined
    const ends = Object.values(run.tool_calls)
      .map((c) => c.finished_at ? Date.parse(c.finished_at) : NaN)
      .filter(Number.isFinite)
    const end = ends.length > 0 ? Math.max(...ends) : (running ? Date.now() : startedMs)
    return Math.max(0, end - startedMs)
  })()

  // 折叠态摘要：折起来后仍要看得出这一轮里发生过什么（尤其是「批过东西」）
  const toolCount = Object.values(run.tool_calls).length
  const approvalCount = processSegs.filter((s) => s.kind === 'approval').length
  const noteCount = processSegs.filter((s) => s.kind === 'text').length
  const summaryParts = [
    toolCount > 0 ? `${toolCount} 次工具调用` : null,
    approvalCount > 0 ? `${approvalCount} 次授权` : null,
    noteCount > 0 ? `${noteCount} 段过程说明` : null,
  ].filter((x): x is string => !!x)
  const summary = summaryParts.length > 0 ? summaryParts.join(' · ') : undefined

  // 按原始顺序渲染过程段
  const renderProcessSeg = (seg: RunSegment) => {
    if (seg.kind === 'thinking')
      return <ThinkingBlock key={seg.key} text={seg.text} live={running && seg === processSegs[processSegs.length - 1]} />
    if (seg.kind === 'tool') {
      const tc = run.tool_calls[seg.callId]
      return tc ? <ToolCallCard key={seg.key} tc={tc} /> : null
    }
    if (seg.kind === 'handoff')
      return <HandoffLine key={seg.key} to={seg.to} reason={seg.reason} />
    if (seg.kind === 'approval') {
      const ap = run.approvals[seg.requestId]
      return ap ? <ApprovalCard key={seg.key} runId={run.id} ap={ap} /> : null
    }
    if (seg.kind === 'text') return <ProcessNote key={seg.key} text={seg.text} />
    return null
  }

  return (
    <div className="ncb-fade" style={{ marginBottom: 28 }}>
      <AgentHeader agent={agent} time={runTime} />
      <div style={{ paddingLeft: 35 }}>
        {run.trigger === 'background_report' && <BackgroundReportBadge />}
        {hasPreReply && (
          <PreReplyFold live={running} elapsedMs={elapsedMs} summary={summary}>
            {processSegs.map((seg) => renderProcessSeg(seg))}
          </PreReplyFold>
        )}
        {replySegs.map((seg) => (
          <div key={seg.key} style={{ marginBottom: 8 }}>
            <Markdown text={seg.text} />
          </div>
        ))}
        {pendingApprovalSegs.map((seg) => {
          const ap = run.approvals[seg.requestId]
          return ap ? <ApprovalCard key={seg.key} runId={run.id} ap={ap} /> : null
        })}
        {run.artifacts.length > 0 && <InlineArtifacts artifacts={run.artifacts} />}
        {/* 引用列表在流式输出结束后再展示，避免中途插入打断正文阅读 */}
        {!running && run.citations.length > 0 && <Citations items={run.citations} />}
        {running && <RunLiveStatus run={run} />}
        {run.status === 'failed' && run.error && (
          <div style={{ fontSize: 13.5, color: 'var(--danger)' }}>运行失败：{run.error}</div>
        )}
        {!running && hasReply && <MsgActions text={replyText} />}
        {runTime && !running && (
          <div className="mono" style={{ fontSize: 10.5, color: 'var(--ink-300)', marginTop: 4 }}>
            {formatMessageTime(runTime)}
          </div>
        )}
      </div>
    </div>
  )
}

function ChatItem({ item, agent }: { item: WBItem; agent: Agent }) {
  if (item.kind === 'user') return <UserBubble text={item.text} files={item.files} time={item.time} />
  if (item.kind === 'assistant-text')
    return (
      <div className="ncb-fade" style={{ marginBottom: 28 }}>
        <AgentHeader agent={agent} time={item.time} />
        <div style={{ paddingLeft: 35 }}>
          <Markdown text={item.text} />
          <MsgActions text={item.text} />
          {item.time && (
            <div className="mono" style={{ fontSize: 10.5, color: 'var(--ink-300)', marginTop: 4 }}>
              {formatMessageTime(item.time)}
            </div>
          )}
        </div>
      </div>
    )
  if (item.kind === 'loading')
    return (
      <div className="ncb-fade" style={{ marginBottom: 28 }}>
        <AgentHeader agent={agent} />
        <div style={{ paddingLeft: 35 }}>
          <ThinkingDots />
        </div>
      </div>
    )
  return <RunMessage run={item.run} agent={agent} />
}

/* ── right sidebar ── */
type SideTab = 'task' | 'art' | 'file'
function ChatSidebar({
  onClose,
  defaultTab = 'task',
  tasks,
  artifacts,
  files,
}: {
  onClose?: () => void
  defaultTab?: SideTab
  tasks: SideTask[]
  artifacts: VmArtifact[]
  files: SideFile[]
}) {
  const [tab, setTab] = useState<SideTab>(defaultTab)
  const tabs: { id: SideTab; label: string; n: number }[] = [
    { id: 'task', label: '任务', n: tasks.length },
    { id: 'art', label: '产物', n: artifacts.length },
    { id: 'file', label: '文件', n: files.length },
  ]
  return (
    <div style={{ height: '100%', display: 'flex', flexDirection: 'column', background: '#fff' }}>
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          gap: 4,
          padding: '12px 12px 10px',
          borderBottom: '1px solid var(--line)',
        }}
      >
        <div style={{ display: 'flex', gap: 2, background: 'var(--hover)', borderRadius: 9, padding: 3, flex: 1 }}>
          {tabs.map((t) => (
            <button
              key={t.id}
              onClick={() => setTab(t.id)}
              style={{
                flex: 1,
                height: 30,
                border: 'none',
                borderRadius: 7,
                cursor: 'pointer',
                fontSize: 12.5,
                fontWeight: 500,
                background: tab === t.id ? '#fff' : 'transparent',
                color: tab === t.id ? 'var(--ink-900)' : 'var(--ink-500)',
                boxShadow: tab === t.id ? 'var(--shadow-sm)' : 'none',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                gap: 5,
              }}
            >
              {t.label}
              <span className="mono" style={{ fontSize: 10, color: 'var(--ink-400)' }}>
                {t.n}
              </span>
            </button>
          ))}
        </div>
        {onClose && (
          <button
            onClick={onClose}
            title="收起"
            style={{
              border: 'none',
              background: 'transparent',
              color: 'var(--ink-400)',
              padding: 6,
              borderRadius: 7,
              display: 'flex',
              cursor: 'pointer',
            }}
          >
            <Icon.Close size={16} />
          </button>
        )}
      </div>
      <div style={{ flex: 1, overflowY: 'auto', padding: 14 }}>
        {tab === 'task' && <TasksTab tasks={tasks} />}
        {tab === 'art' && <ArtifactsTab artifacts={artifacts} />}
        {tab === 'file' && <FilesTab files={files} />}
      </div>
    </div>
  )
}

function EmptyHint({ text }: { text: string }) {
  return <div style={{ padding: '40px 8px', textAlign: 'center', fontSize: 12.5, color: 'var(--ink-400)' }}>{text}</div>
}

const TASK_STATE = {
  done: { tone: 'ok' as const, label: '完成', ic: 'Check' as IconName },
  running: { tone: 'run' as const, label: '进行中', ic: 'Clock' as IconName },
  queued: { tone: 'default' as const, label: '排队', ic: 'Clock' as IconName },
}

/** 主任务的状态徽章。子步骤不用这个 —— 那一层只给一个状态点，不再套卡片。 */
function TaskStateIcon({ state }: { state: SideTask['state'] }) {
  const SIco = Icon[TASK_STATE[state].ic]
  return (
    <span
      style={{
        width: 22,
        height: 22,
        borderRadius: 6,
        flex: 'none',
        display: 'inline-flex',
        alignItems: 'center',
        justifyContent: 'center',
        background: state === 'done' ? 'var(--ok-bg)' : state === 'running' ? 'var(--run-bg)' : 'var(--hover)',
        color: state === 'done' ? 'var(--ok)' : state === 'running' ? 'var(--run)' : 'var(--ink-400)',
      }}
    >
      {state === 'running' ? (
        <Icon.Clock size={13} style={{ animation: 'ncb-spin 3s linear infinite' }} />
      ) : (
        <SIco size={13} />
      )}
    </span>
  )
}

/** 一行子步骤：状态点 + 标题 + 摘要。 */
function SubTaskRow({ task }: { task: SideTask }) {
  return (
    <div style={{ display: 'flex', alignItems: 'flex-start', gap: 8, padding: '5px 0' }}>
      <span
        style={{
          width: 6,
          height: 6,
          borderRadius: '50%',
          flex: 'none',
          marginTop: 6,
          background:
            task.state === 'done' ? 'var(--ok)' : task.state === 'running' ? 'var(--run)' : 'var(--ink-300)',
        }}
      />
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ fontSize: 12.5, lineHeight: 1.5, color: task.state === 'queued' ? 'var(--ink-400)' : 'var(--ink-700)' }}>
          {task.title}
        </div>
        {task.meta && (
          <div className="mono" style={{ fontSize: 11, color: 'var(--ink-400)', marginTop: 2 }}>
            {task.meta}
          </div>
        )}
      </div>
    </div>
  )
}

/** 主任务卡。子步骤沿用执行过程的折叠语汇：进行中默认展开，结束后自动收起，
 *  用户手动切换后以其选择为准。 */
function TaskCard({ task }: { task: SideTask }) {
  const [override, setOverride] = useState<boolean | null>(null)
  const children = task.children ?? []
  const open = override ?? task.state === 'running'
  const s = TASK_STATE[task.state]
  return (
    <div style={{ border: '1px solid var(--line-2)', borderRadius: 11, padding: 12, background: '#fff' }}>
      <div style={{ display: 'flex', alignItems: 'flex-start', gap: 9 }}>
        <TaskStateIcon state={task.state} />
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ fontSize: 13.5, fontWeight: 500, lineHeight: 1.4 }}>{task.title}</div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginTop: 4 }}>
            <Badge tone={s.tone}>{s.label}</Badge>
            {task.meta && (
              <span className="mono" style={{ fontSize: 11, color: 'var(--ink-400)' }}>
                {task.meta}
              </span>
            )}
          </div>
        </div>
        {children.length > 0 && (
          <button
            onClick={() => setOverride(!open)}
            aria-expanded={open}
            aria-label={open ? '收起子步骤' : '展开子步骤'}
            style={{
              border: 'none',
              background: 'transparent',
              color: 'var(--ink-400)',
              padding: 2,
              flex: 'none',
              display: 'flex',
              cursor: 'pointer',
            }}
          >
            <Icon.Chevron
              size={14}
              style={{ transform: open ? 'none' : 'rotate(-90deg)', transition: 'transform .15s' }}
            />
          </button>
        )}
      </div>
      {task.state === 'running' && (
        <div style={{ marginTop: 10, height: 4, borderRadius: 3, background: 'var(--hover)', overflow: 'hidden' }}>
          <div
            style={{ width: task.pct + '%', height: '100%', background: 'var(--run)', borderRadius: 3, transition: 'width .4s' }}
          />
        </div>
      )}
      {open && children.length > 0 && (
        <div style={{ marginTop: 9, paddingTop: 7, paddingLeft: 3, borderTop: '1px solid var(--line)' }}>
          {children.map((c) => (
            <SubTaskRow key={c.id} task={c} />
          ))}
        </div>
      )}
    </div>
  )
}

function TasksTab({ tasks }: { tasks: SideTask[] }) {
  if (tasks.length === 0) return <EmptyHint text="暂无任务" />
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
      {tasks.map((t) => (
        <TaskCard key={t.id} task={t} />
      ))}
    </div>
  )
}

function ArtifactsTab({ artifacts }: { artifacts: VmArtifact[] }) {
  const [open, setOpen] = useState<string | null>(artifacts[0]?.id ?? null)
  if (artifacts.length === 0) return <EmptyHint text="暂无产物" />
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
      {artifacts.map((a) => {
        const G = Icon[a.icon]
        const exp = open === a.id
        return (
          <div
            key={a.id}
            style={{ border: '1px solid var(--line-2)', borderRadius: 11, overflow: 'hidden', background: '#fff' }}
          >
            <button
              onClick={() => setOpen(exp ? null : a.id)}
              style={{
                width: '100%',
                display: 'flex',
                alignItems: 'center',
                gap: 10,
                padding: 11,
                border: 'none',
                background: 'transparent',
                cursor: 'pointer',
                textAlign: 'left',
              }}
            >
              <span
                style={{
                  width: 30,
                  height: 30,
                  borderRadius: 8,
                  background: 'var(--hover)',
                  color: 'var(--ink-600)',
                  display: 'inline-flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  flex: 'none',
                }}
              >
                <G size={16} />
              </span>
              <span style={{ flex: 1, minWidth: 0 }}>
                <div style={{ fontSize: 13, fontWeight: 500, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                  {a.title}
                </div>
                <div className="mono" style={{ fontSize: 10.5, color: 'var(--ink-400)' }}>
                  {a.meta}
                </div>
              </span>
              <Icon.Chevron
                size={15}
                style={{ color: 'var(--ink-400)', transform: exp ? 'none' : 'rotate(-90deg)', transition: 'transform .15s' }}
              />
            </button>
            {exp && (
              <div style={{ borderTop: '1px solid var(--line)', padding: 12, background: 'var(--rail)' }}>
                {a.kind === 'image' ? (
                  <div
                    style={{
                      height: 120,
                      borderRadius: 8,
                      background: 'repeating-linear-gradient(45deg,#eee,#eee 8px,#f6f6f6 8px,#f6f6f6 16px)',
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'center',
                    }}
                  >
                    <span className="mono" style={{ fontSize: 11, color: 'var(--ink-400)' }}>
                      图片预览
                    </span>
                  </div>
                ) : (
                  <pre
                    className="mono"
                    style={{
                      margin: 0,
                      fontSize: 11.5,
                      lineHeight: 1.65,
                      color: 'var(--ink-600)',
                      whiteSpace: 'pre-wrap',
                      wordBreak: 'break-word',
                    }}
                  >
                    {a.preview || '（无预览）'}
                  </pre>
                )}
                <div style={{ display: 'flex', gap: 8, marginTop: 12 }}>
                  {a.href && (
                    <Btn size="sm" variant="ghost" onClick={() => saveBlob(a.href!, a.title)}>
                      <Icon.Download size={14} />
                      下载
                    </Btn>
                  )}
                  <Btn size="sm" variant="quiet">
                    <Icon.Copy size={14} />
                    复制
                  </Btn>
                </div>
              </div>
            )}
          </div>
        )
      })}
    </div>
  )
}

function FilesTab({ files }: { files: SideFile[] }) {
  if (files.length === 0) return <EmptyHint text="暂无文件" />
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      {files.map((f) => (
        <div
          key={f.id}
          style={{
            display: 'flex',
            alignItems: 'center',
            gap: 11,
            padding: 11,
            border: '1px solid var(--line-2)',
            borderRadius: 11,
            background: '#fff',
          }}
        >
          <span
            style={{
              width: 32,
              height: 32,
              borderRadius: 8,
              background: 'var(--hover)',
              color: 'var(--ink-600)',
              display: 'inline-flex',
              alignItems: 'center',
              justifyContent: 'center',
              flex: 'none',
            }}
          >
            <Icon.File size={16} />
          </span>
          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ fontSize: 13, fontWeight: 500, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
              {f.name}
            </div>
            <div style={{ fontSize: 11, color: 'var(--ink-400)', marginTop: 2 }}>
              <span className="mono">{[f.type, f.size].filter(Boolean).join(' · ')}</span>
              {f.by ? ` · ${f.by}` : ''}
            </div>
          </div>
          <button
            title={f.href ? '下载' : '该文件暂不可下载'}
            disabled={!f.href}
            onClick={f.href ? () => saveBlob(f.href!, f.name) : undefined}
            style={{
              border: 'none',
              background: 'transparent',
              color: 'var(--ink-400)',
              padding: 7,
              borderRadius: 8,
              display: 'flex',
              cursor: f.href ? 'pointer' : 'not-allowed',
              opacity: f.href ? 1 : 0.4,
            }}
            onMouseEnter={(e) => {
              if (!f.href) return
              e.currentTarget.style.background = 'var(--hover)'
              e.currentTarget.style.color = 'var(--ink-700)'
            }}
            onMouseLeave={(e) => {
              if (!f.href) return
              e.currentTarget.style.background = 'transparent'
              e.currentTarget.style.color = 'var(--ink-400)'
            }}
          >
            <Icon.Download size={16} />
          </button>
        </div>
      ))}
    </div>
  )
}

/* ── chat view ── */
export type ChatLayout = 'classic' | 'wide' | 'drawer'
export function ChatView({
  agent,
  title,
  items,
  layout,
  composer,
  tasks,
  artifacts,
  files,
  onAddMember,
  notice,
}: {
  agent: Agent
  title: string
  items: WBItem[]
  layout: ChatLayout
  composer: ReactNode
  tasks: SideTask[]
  artifacts: VmArtifact[]
  files: SideFile[]
  /** 省略即隐藏「添加成员」：任务会话没有可拉人的单聊对象。 */
  onAddMember?: () => void
  /** 对话流末尾的卡片位（调度确认门 / 失败兜底），随内容一起滚动。 */
  notice?: ReactNode
}) {
  const drawer = layout === 'drawer'
  const wide = layout === 'wide'
  const messagesLoading = useWorkbenchStore((s) => s.messagesLoading)
  const [sideOpen, setSideOpen] = useState(!drawer)
  useEffect(() => {
    setSideOpen(!drawer)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [layout])
  const chatMax = wide ? 640 : sideOpen ? 760 : 820

  // 自动滚动：内容变化时若已贴底则跟随；用户上滚后显示「回到底部」按钮。
  const scrollRef = useRef<HTMLDivElement>(null)
  const atBottomRef = useRef(true)
  const [showJump, setShowJump] = useState(false)
  const scrollToBottom = (smooth = false) => {
    const el = scrollRef.current
    if (el) el.scrollTo({ top: el.scrollHeight, behavior: smooth ? 'smooth' : 'auto' })
  }
  const onScroll = () => {
    const el = scrollRef.current
    if (!el) return
    const dist = el.scrollHeight - el.scrollTop - el.clientHeight
    atBottomRef.current = dist < 80
    setShowJump(dist > 80)
  }
  // 卡片出现/消失也会改变内容高度，用布尔量入依赖（ReactNode 每次渲染都是新对象，
  // 直接入依赖会导致每帧都跟随滚动）。
  const hasNotice = notice != null
  useEffect(() => {
    if (atBottomRef.current) scrollToBottom()
  }, [items, hasNotice])

  return (
    <div style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column', height: '100%', position: 'relative' }}>
      {/* top bar */}
      <div
        style={{
          height: 56,
          flex: 'none',
          display: 'flex',
          alignItems: 'center',
          gap: 12,
          padding: '0 18px',
          borderBottom: '1px solid var(--line)',
          background: '#fff',
        }}
      >
        <Avatar agent={agent} size={24} />
        <div style={{ minWidth: 0 }}>
          <div style={{ fontSize: 14.5, fontWeight: 600, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
            {title}
          </div>
        </div>
        <span style={{ fontSize: 12, color: 'var(--ink-400)', whiteSpace: 'nowrap', flex: 'none' }}>· {agent.name}</span>
        <div style={{ flex: 1 }} />
        {onAddMember && (
          <Btn size="sm" variant="ghost" onClick={onAddMember} title="添加成员，创建群组">
            <Icon.UserPlus size={16} />
            添加成员
          </Btn>
        )}
        <button
          onClick={() => setSideOpen((o) => !o)}
          title="侧边栏"
          style={{
            width: 34,
            height: 34,
            borderRadius: 9,
            border: '1px solid',
            borderColor: sideOpen ? 'var(--ink-300)' : 'var(--line-2)',
            background: sideOpen ? 'var(--hover)' : 'transparent',
            color: 'var(--ink-600)',
            display: 'inline-flex',
            alignItems: 'center',
            justifyContent: 'center',
            cursor: 'pointer',
          }}
        >
          <Icon.Sidebar size={17} />
        </button>
      </div>

      <div style={{ flex: 1, minHeight: 0, display: 'flex' }}>
        {/* chat column */}
        <div style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column' }}>
          <div ref={scrollRef} onScroll={onScroll} style={{ flex: 1, overflowY: 'auto' }}>
            <div style={{ maxWidth: chatMax, margin: '0 auto', padding: '28px 24px 8px', transition: 'max-width .2s' }}>
              {items.length === 0 && !notice ? (
                messagesLoading ? (
                  <div style={{ textAlign: 'center', marginTop: 80, color: 'var(--ink-400)', fontSize: 14, display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 8 }}>
                    <Icon.Clock size={16} style={{ color: 'var(--ink-400)', animation: 'ncb-spin 1.2s linear infinite' }} />
                    正在加载历史对话…
                  </div>
                ) : (
                  <div style={{ textAlign: 'center', marginTop: 80, color: 'var(--ink-400)', fontSize: 14 }}>
                    开始和 {agent.name} 对话吧
                  </div>
                )
              ) : (
                items.map((it) => <ChatItem key={it.id} item={it} agent={agent} />)
              )}
              {notice}
            </div>
          </div>
          <div style={{ padding: '8px 24px 18px', position: 'relative' }}>
            {showJump && (
              <button
                onClick={() => scrollToBottom(true)}
                title="回到底部"
                style={{
                  position: 'absolute',
                  top: -22,
                  left: '50%',
                  transform: 'translateX(-50%)',
                  width: 34,
                  height: 34,
                  borderRadius: '50%',
                  border: '1px solid var(--line-2)',
                  background: '#fff',
                  color: 'var(--ink-600)',
                  boxShadow: 'var(--shadow-md)',
                  display: 'inline-flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  cursor: 'pointer',
                  zIndex: 5,
                }}
              >
                <Icon.Chevron size={18} />
              </button>
            )}
            <div style={{ maxWidth: chatMax, margin: '0 auto' }}>{composer}</div>
          </div>
        </div>

        {/* docked sidebar (classic/wide) */}
        {!drawer && sideOpen && (
          <div
            className="ncb-fade"
            style={{ width: wide ? 440 : 'var(--side-w)', flex: 'none', borderLeft: '1px solid var(--line)' }}
          >
            <ChatSidebar
              defaultTab={wide ? 'art' : 'task'}
              onClose={() => setSideOpen(false)}
              tasks={tasks}
              artifacts={artifacts}
              files={files}
            />
          </div>
        )}
      </div>

      {/* drawer overlay (drawer variant) */}
      {drawer && sideOpen && (
        <>
          <div
            className="ncb-fade"
            onClick={() => setSideOpen(false)}
            style={{ position: 'absolute', inset: 0, background: 'rgba(17,24,39,.18)', zIndex: 40 }}
          />
          <div
            style={{
              position: 'absolute',
              top: 0,
              right: 0,
              bottom: 0,
              width: 380,
              background: '#fff',
              borderLeft: '1px solid var(--line)',
              boxShadow: 'var(--shadow-lg)',
              zIndex: 41,
              animation: 'ncb-slide-r .24s cubic-bezier(.2,.8,.2,1) both',
            }}
          >
            <ChatSidebar defaultTab="task" onClose={() => setSideOpen(false)} tasks={tasks} artifacts={artifacts} files={files} />
          </div>
        </>
      )}
    </div>
  )
}
