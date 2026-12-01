// AgentTracePage.tsx — 日志审计（Agent Trace）
// 会话 → 轮次 → span → 原文的逐层钻取。回答的是「这一轮到底怎么跑出来的」，
// 与「会话管理」页看消息正文的视角互补。
import { useState, useEffect, useCallback } from 'react'
import {
  Radar, Search, ChevronLeft, ChevronRight, ChevronDown, AlertCircle,
  Wrench, Bot, MessageSquare, Brain, Flag, Loader2, Copy,
} from 'lucide-react'
import { Btn } from '@/agentos/primitives'
import { Input, Badge, EmptyState, toast } from '../ui'
import { PageHeader, PageContainer, LoadingState, formatDateTime } from '../ui/pageUtils'
import {
  agentTraceApi,
  type TraceSessionRow,
  type TraceSessionDetail,
  type TraceSpan,
  type TraceAttribution,
  type TraceRun,
  type TraceStats,
  type LlmCallDetail,
} from '../api'

const PAGE_SIZE = 20

/** span 类型 → 图标与中文名。未收录的类型显示原始 kind，不猜。 */
const SPAN_META: Record<string, { icon: typeof Wrench; label: string }> = {
  tool: { icon: Wrench, label: '工具调用' },
  llm: { icon: Bot, label: '模型调用' },
  message: { icon: MessageSquare, label: '助手消息' },
  thinking: { icon: Brain, label: '思考过程' },
  step: { icon: Flag, label: '步骤' },
  event: { icon: Flag, label: '事件' },
}

const TRIGGER_LABELS: Record<string, string> = {
  user: '用户发起',
  schedule: '定时任务',
  dispatch: '编排委派',
  background_report: '自发汇报',
  external: 'API 调用',
}

function statusTone(status: string): 'ok' | 'danger' | 'warning' | 'default' {
  if (status === 'error') return 'danger'
  if (status === 'running') return 'warning'
  if (status === 'ok') return 'ok'
  return 'default'
}

function formatDuration(ms: number | null | undefined): string {
  if (ms == null) return '-'
  if (ms < 1000) return `${ms}ms`
  if (ms < 60000) return `${(ms / 1000).toFixed(1)}s`
  return `${Math.floor(ms / 60000)}m ${Math.round((ms % 60000) / 1000)}s`
}

function formatTokens(n: number): string {
  if (n < 1000) return String(n)
  if (n < 1000000) return `${(n / 1000).toFixed(1)}k`
  return `${(n / 1000000).toFixed(1)}m`
}

// ── 统计条 ────────────────────────────────────────────────

function StatsBar({ stats }: { stats: TraceStats | null }) {
  if (!stats) return null
  const cells: Array<{ label: string; value: string; hint?: string }> = [
    { label: '会话', value: String(stats.sessions) },
    { label: 'API 调用', value: String(stats.api_calls) },
    { label: '失败', value: String(stats.failed_calls) },
    { label: '模型', value: String(stats.models) },
    {
      label: '精确归位',
      value: `${stats.exact_calls} / ${stats.api_calls}`,
      // 审计精度的直接指标。未接入会话透传的引擎、以及还跑在接入之前镜像上的
      // 实例，调用都不计入这里 —— 它们靠实例 + 时间区间推断。
      hint: '带会话标识、可一一对应的调用；其余靠实例与时间区间推断',
    },
  ]
  return (
    <div style={{
      display: 'flex', gap: 24, padding: '14px 16px', marginBottom: 16,
      border: '1px solid var(--line-2)', borderRadius: 10, background: 'var(--panel)',
    }}>
      {cells.map(c => (
        <div key={c.label} title={c.hint}>
          <div style={{ fontSize: 12, color: 'var(--ink-400)' }}>{c.label}</div>
          <div className="mono" style={{ fontSize: 18, fontWeight: 600, color: 'var(--ink-900)', marginTop: 2 }}>
            {c.value}
          </div>
        </div>
      ))}
    </div>
  )
}

// ── span 详情面板 ─────────────────────────────────────────

function BodyBlock({ title, text, sha, truncated }: {
  title: string
  text: string | null
  sha: string | null
  truncated: boolean
}) {
  const copy = () => {
    if (!text) return
    navigator.clipboard.writeText(text).then(
      () => toast.success('已复制'),
      () => toast.error('复制失败'),
    )
  }
  return (
    <div style={{ marginTop: 14 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 6 }}>
        <span style={{ fontSize: 12.5, fontWeight: 600, color: 'var(--ink-700)' }}>{title}</span>
        {truncated && <Badge tone="warning">已截断</Badge>}
        {text && (
          <Btn size="sm" variant="quiet" onClick={copy}>
            <Copy size={13} /> 复制
          </Btn>
        )}
      </div>
      {text ? (
        <pre className="mono" style={{
          margin: 0, padding: 10, borderRadius: 10, background: 'var(--rail)',
          border: '1px solid var(--line-2)', fontSize: 11.5, lineHeight: 1.7,
          maxHeight: 320, overflow: 'auto', whiteSpace: 'pre-wrap', wordBreak: 'break-all',
        }}>{text}</pre>
      ) : (
        <div style={{ fontSize: 12.5, color: 'var(--ink-400)' }}>
          {/* 「当时就没存」和「存过已被保留期清理」是两个结论，不能都显示成空白 */}
          {sha ? '原文已过保留期被清理，指纹仍在' : '未留存'}
        </div>
      )}
      {sha && (
        <div className="mono" style={{ fontSize: 11, color: 'var(--ink-400)', marginTop: 4 }}>
          sha256 {sha}
        </div>
      )}
    </div>
  )
}

function SpanDetailPanel({ span, runId }: { span: TraceSpan | null; runId: string | null }) {
  const [llmDetail, setLlmDetail] = useState<LlmCallDetail | null>(null)
  const [rawPayload, setRawPayload] = useState<unknown>(null)
  const [loading, setLoading] = useState(false)

  useEffect(() => {
    setLlmDetail(null)
    setRawPayload(null)
    if (!span) return
    setLoading(true)
    const load = span.kind === 'llm'
      ? agentTraceApi.llmCall(String(span.detail.call_id)).then(setLlmDetail)
      : runId
        ? agentTraceApi.span(runId, span.id).then(res => setRawPayload(res.payload))
        : Promise.resolve()
    load.catch(() => toast.error('加载详情失败')).finally(() => setLoading(false))
  }, [span, runId])

  if (!span) {
    return (
      <div style={{ padding: 40, textAlign: 'center', color: 'var(--ink-400)', fontSize: 13 }}>
        选择左侧任一节点查看详情
      </div>
    )
  }

  const meta = SPAN_META[span.kind]
  const Icon = meta?.icon ?? Flag

  return (
    <div style={{ padding: 16, overflow: 'auto' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 4 }}>
        <Icon size={16} color="var(--ink-600)" />
        <span style={{ fontSize: 15, fontWeight: 600, color: 'var(--ink-900)' }}>{span.title}</span>
        <Badge tone={statusTone(span.status)}>{span.status}</Badge>
      </div>
      <div className="mono" style={{ fontSize: 11.5, color: 'var(--ink-400)', marginBottom: 12 }}>
        {formatDateTime(span.started_at)} · 耗时 {formatDuration(span.duration_ms)}
      </div>

      {/* 归位依据要跟着结论一起给，否则读的人无从判断这条能不能当证据用 */}
      {span.kind === 'llm' && span.detail.attribution !== 'exact' && (
        <div style={{
          padding: '8px 10px', borderRadius: 8, marginBottom: 12, fontSize: 12,
          border: '1px solid var(--line-2)', color: 'var(--ink-600)', lineHeight: 1.6,
        }}>
          {span.detail.attribution === 'ambiguous'
            ? '归属存疑：当时该智能体同时有多路对话在跑，这条调用也可能属于其他会话。'
            : '推断归位：引擎未回传会话标识，依据「所属智能体 + 轮次时间区间」判定。'}
        </div>
      )}

      {loading && <LoadingState message="加载详情..." />}

      {llmDetail && (
        <>
          <div style={{
            display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: 12,
            padding: 12, border: '1px solid var(--line-2)', borderRadius: 10,
          }}>
            {([
              ['Provider', llmDetail.provider ?? '-'],
              ['模型', llmDetail.model ?? '-'],
              ['状态码', String(llmDetail.status_code ?? '-')],
              ['输入 tokens', formatTokens(llmDetail.prompt_tokens)],
              ['输出 tokens', formatTokens(llmDetail.completion_tokens)],
              ['耗时', formatDuration(llmDetail.latency_ms)],
              ['流式', llmDetail.is_stream ? '是' : '否'],
              ['会话键', llmDetail.session_key ?? '-'],
              ['引擎请求指纹', llmDetail.engine_trace_id ?? '-'],
            ] as const).map(([k, v]) => (
              <div key={k}>
                <div style={{ fontSize: 11.5, color: 'var(--ink-400)' }}>{k}</div>
                <div className="mono" style={{ fontSize: 12.5, color: 'var(--ink-700)', wordBreak: 'break-all' }}>{v}</div>
              </div>
            ))}
          </div>
          {llmDetail.error_message && (
            <div style={{
              marginTop: 12, padding: 10, borderRadius: 10, fontSize: 12.5,
              background: 'var(--danger-bg)', color: 'var(--danger)',
            }}>{llmDetail.error_message}</div>
          )}
          <BodyBlock
            title="请求原文"
            text={llmDetail.request_body}
            sha={llmDetail.request_body_sha256}
            truncated={llmDetail.body_truncated}
          />
          <BodyBlock
            title="响应原文"
            text={llmDetail.response_body}
            sha={llmDetail.response_body_sha256}
            truncated={llmDetail.body_truncated}
          />
        </>
      )}

      {span.kind !== 'llm' && (
        <>
          {typeof span.detail.text === 'string' && span.detail.text && (
            <pre className="mono" style={{
              margin: 0, padding: 10, borderRadius: 10, background: 'var(--rail)',
              border: '1px solid var(--line-2)', fontSize: 12, lineHeight: 1.7,
              maxHeight: 260, overflow: 'auto', whiteSpace: 'pre-wrap',
            }}>{span.detail.text}</pre>
          )}
          {rawPayload != null && (
            <BodyBlock
              title="原始数据"
              text={JSON.stringify(rawPayload, null, 2)}
              sha={null}
              truncated={false}
            />
          )}
        </>
      )}
    </div>
  )
}

// ── 轮次与 span 列表 ──────────────────────────────────────

function RunBlock({ run, selectedId, onSelect }: {
  run: TraceRun
  selectedId: string | null
  onSelect: (span: TraceSpan, runId: string) => void
}) {
  const [open, setOpen] = useState(true)

  return (
    <div style={{ borderBottom: '1px solid var(--line)' }}>
      <button
        onClick={() => setOpen(v => !v)}
        style={{
          display: 'flex', alignItems: 'center', gap: 8, width: '100%', padding: '10px 12px',
          background: 'transparent', border: 'none', cursor: 'pointer', textAlign: 'left',
        }}
      >
        {open ? <ChevronDown size={14} color="var(--ink-500)" /> : <ChevronRight size={14} color="var(--ink-500)" />}
        <span style={{ fontSize: 13, fontWeight: 600, color: 'var(--ink-900)' }}>第 {run.index} 轮</span>
        <Badge tone="default">{TRIGGER_LABELS[run.trigger] ?? run.trigger}</Badge>
        {run.failed_calls > 0 && <Badge tone="danger">{run.failed_calls} 失败</Badge>}
        <span className="mono" style={{ fontSize: 11.5, color: 'var(--ink-400)', marginLeft: 'auto' }}>
          {run.api_calls} 次调用 · {formatTokens(run.tokens.input + run.tokens.output)} tokens
        </span>
      </button>

      {open && (
        <div style={{ paddingBottom: 6 }}>
          {run.goal && (
            <div style={{
              fontSize: 12, color: 'var(--ink-500)', padding: '0 12px 8px 34px', lineHeight: 1.6,
            }}>{run.goal}</div>
          )}
          {run.spans.length === 0 ? (
            <div style={{ fontSize: 12, color: 'var(--ink-400)', padding: '0 12px 8px 34px' }}>
              这一轮没有留下事件
            </div>
          ) : run.spans.map(span => {
            const meta = SPAN_META[span.kind]
            const Icon = meta?.icon ?? Flag
            const active = selectedId === span.id
            return (
              <button
                key={span.id}
                onClick={() => onSelect(span, run.run_id)}
                style={{
                  display: 'flex', alignItems: 'center', gap: 8, width: '100%',
                  padding: '6px 12px 6px 34px', border: 'none', cursor: 'pointer',
                  textAlign: 'left', background: active ? 'var(--active)' : 'transparent',
                }}
              >
                <Icon size={13} color={span.status === 'error' ? 'var(--danger)' : 'var(--ink-600)'} />
                <span style={{
                  fontSize: 12.5, color: 'var(--ink-700)', flex: 1,
                  overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap',
                }}>{span.title}</span>
                {/* 推断来的结论要标明是推断的，比给一个看起来确定的错答案有用 */}
                {span.detail.attribution === 'ambiguous' && (
                  <Badge tone="warning" style={{ flex: 'none' }}>归属存疑</Badge>
                )}
                {span.detail.attribution === 'inferred' && (
                  <Badge tone="default" style={{ flex: 'none' }}>推断</Badge>
                )}
                {span.status === 'error' && <Badge tone="danger" style={{ flex: 'none' }}>错误</Badge>}
                <span className="mono" style={{ fontSize: 11, color: 'var(--ink-400)', flex: 'none' }}>
                  {formatDuration(span.duration_ms)}
                </span>
              </button>
            )
          })}
        </div>
      )}
    </div>
  )
}

function TraceDetailView({ sessionId, onBack }: { sessionId: string; onBack: () => void }) {
  const [detail, setDetail] = useState<TraceSessionDetail | null>(null)
  const [loading, setLoading] = useState(true)
  const [selected, setSelected] = useState<{ span: TraceSpan; runId: string | null } | null>(null)

  useEffect(() => {
    setLoading(true)
    agentTraceApi.session(sessionId)
      .then(setDetail)
      .catch(() => toast.error('加载 Trace 失败'))
      .finally(() => setLoading(false))
  }, [sessionId])

  if (loading) return <LoadingState message="加载 Trace..." />
  if (!detail) return <EmptyState title="Trace 不存在" />

  // 「引擎支持精确归位」与「这个会话真的精确归位了」是两件事：实例还跑在旧镜像上时
  // 引擎在白名单里、却一条会话标识都不回传。只看白名单会把推断出来的结论说成查证过的。
  const attributions = detail.runs
    .flatMap(r => r.spans)
    .map(sp => sp.detail.attribution)
    .filter((a): a is TraceAttribution => typeof a === 'string')
  const inferenceNotice = !detail.session_trace_supported
    ? '该会话所用引擎尚未接入会话级追踪，'
    : attributions.length > 0 && !attributions.includes('exact')
      ? '该引擎支持会话级追踪，但这个会话没有一条调用带回会话标识——通常是实例还跑在接入之前的镜像上，'
      : null

  return (
    <div>
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 14 }}>
        <Btn size="sm" variant="quiet" onClick={onBack}>
          <ChevronLeft size={14} /> 返回列表
        </Btn>
        <span style={{ fontSize: 15, fontWeight: 600, color: 'var(--ink-900)' }}>{detail.title}</span>
        <span className="mono" style={{ fontSize: 11.5, color: 'var(--ink-400)' }}>{detail.session_id}</span>
        {detail.runtime && <Badge tone="info">{detail.runtime}</Badge>}
      </div>

      {inferenceNotice && (
        <div style={{
          padding: '10px 14px', borderRadius: 10, marginBottom: 14, fontSize: 12.5,
          border: '1px solid var(--line-2)', background: 'var(--run-bg)', color: 'var(--run)',
          lineHeight: 1.7,
        }}>
          {inferenceNotice}下面的模型调用由「所属智能体 + 轮次时间区间」
          推断而来。同一智能体当时只服务这一路对话时推断可信，同时服务多路时会标为
          「归属存疑」—— 那种情况下这条调用也可能属于另一个会话。
        </div>
      )}

      <div style={{ display: 'flex', gap: 14, alignItems: 'flex-start' }}>
        <div style={{
          flex: '0 0 46%', border: '1px solid var(--line-2)', borderRadius: 10,
          background: 'var(--panel)', maxHeight: '68vh', overflow: 'auto',
        }}>
          {detail.runs.length === 0 ? (
            <EmptyState title="这个会话还没有轮次" />
          ) : detail.runs.map(run => (
            <RunBlock
              key={run.run_id}
              run={run}
              selectedId={selected?.span.id ?? null}
              onSelect={(span, runId) => setSelected({ span, runId })}
            />
          ))}

          {detail.unassigned_calls.length > 0 && (
            <div style={{ padding: '10px 12px', borderTop: '1px solid var(--line)' }}>
              <div style={{
                display: 'flex', alignItems: 'center', gap: 6, fontSize: 12.5,
                fontWeight: 600, color: 'var(--ink-700)', marginBottom: 6,
              }}>
                <AlertCircle size={13} color="var(--run)" />
                未归位调用（{detail.unassigned_calls.length}）
              </div>
              <div style={{ fontSize: 11.5, color: 'var(--ink-400)', marginBottom: 6, lineHeight: 1.6 }}>
                落不进任何一轮的时间区间，多半是调用晚于轮次收尾。
              </div>
              {detail.unassigned_calls.map(span => (
                <button
                  key={span.id}
                  onClick={() => setSelected({ span, runId: null })}
                  style={{
                    display: 'flex', alignItems: 'center', gap: 8, width: '100%', padding: '5px 0',
                    border: 'none', background: 'transparent', cursor: 'pointer', textAlign: 'left',
                  }}
                >
                  <Bot size={13} color="var(--ink-600)" />
                  <span style={{ fontSize: 12.5, color: 'var(--ink-700)', flex: 1 }}>{span.title}</span>
                  <span className="mono" style={{ fontSize: 11, color: 'var(--ink-400)' }}>
                    {formatDateTime(span.started_at)}
                  </span>
                </button>
              ))}
            </div>
          )}
        </div>

        <div style={{
          flex: 1, border: '1px solid var(--line-2)', borderRadius: 10,
          background: 'var(--panel)', maxHeight: '68vh', overflow: 'auto',
        }}>
          <SpanDetailPanel span={selected?.span ?? null} runId={selected?.runId ?? null} />
        </div>
      </div>
    </div>
  )
}

// ── 页面主体 ──────────────────────────────────────────────

export function AgentTracePage() {
  const [rows, setRows] = useState<TraceSessionRow[]>([])
  const [stats, setStats] = useState<TraceStats | null>(null)
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [keyword, setKeyword] = useState('')
  const [failedOnly, setFailedOnly] = useState(false)
  const [loading, setLoading] = useState(true)
  const [openSession, setOpenSession] = useState<string | null>(null)

  const load = useCallback(() => {
    setLoading(true)
    agentTraceApi.list({ page, page_size: PAGE_SIZE, keyword: keyword || undefined, failed_only: failedOnly })
      .then(res => {
        setRows(res.items)
        setTotal(res.total)
      })
      .catch(() => toast.error('加载审计列表失败'))
      .finally(() => setLoading(false))
  }, [page, keyword, failedOnly])

  useEffect(() => { load() }, [load])
  useEffect(() => {
    agentTraceApi.stats().then(setStats).catch(() => { /* 统计失败不挡列表 */ })
  }, [])

  if (openSession) {
    return (
      <PageContainer>
        <TraceDetailView sessionId={openSession} onBack={() => setOpenSession(null)} />
      </PageContainer>
    )
  }

  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE))

  return (
    <PageContainer>
      <PageHeader
        icon={<Radar size={20} color="var(--ink-600)" />}
        title="日志审计"
        description="从会话钻取到每一次模型请求、工具调用与 shell 执行"
      />

      <StatsBar stats={stats} />

      <div style={{ display: 'flex', gap: 10, marginBottom: 14, alignItems: 'center' }}>
        <div style={{ position: 'relative', flex: '0 0 320px' }}>
          <Search size={14} color="var(--ink-400)" style={{
            position: 'absolute', left: 10, top: '50%', transform: 'translateY(-50%)',
          }} />
          <Input
            value={keyword}
            onChange={value => { setPage(1); setKeyword(value) }}
            placeholder="搜索会话标题或 ID"
            style={{ paddingLeft: 30 }}
          />
        </div>
        <Btn
          size="sm"
          variant={failedOnly ? 'primary' : 'quiet'}
          onClick={() => { setPage(1); setFailedOnly(v => !v) }}
        >
          只看有失败的
        </Btn>
      </div>

      {loading ? (
        <LoadingState />
      ) : rows.length === 0 ? (
        <EmptyState title="没有匹配的会话" />
      ) : (
        <div style={{ border: '1px solid var(--line-2)', borderRadius: 10, background: 'var(--panel)' }}>
          {rows.map(row => (
            <button
              key={row.session_id}
              onClick={() => setOpenSession(row.session_id)}
              style={{
                display: 'flex', alignItems: 'center', gap: 14, width: '100%',
                padding: '12px 14px', border: 'none', borderBottom: '1px solid var(--line)',
                background: 'transparent', cursor: 'pointer', textAlign: 'left',
              }}
            >
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                  <span style={{
                    fontSize: 13.5, fontWeight: 600, color: 'var(--ink-900)',
                    overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap',
                  }}>{row.title}</span>
                  {row.failed_calls > 0 && <Badge tone="danger">{row.failed_calls} 失败</Badge>}
                  {row.inferred_calls > 0 && (
                    <Badge tone="warning">{row.inferred_calls} 条推断</Badge>
                  )}
                  {row.models.slice(0, 2).map(m => <Badge key={m} tone="info">{m}</Badge>)}
                  {row.models.length > 2 && <Badge tone="default">+{row.models.length - 2}</Badge>}
                </div>
                <div className="mono" style={{ fontSize: 11.5, color: 'var(--ink-400)', marginTop: 3 }}>
                  {row.session_id.slice(0, 8)} · {row.instance_display_name ?? '未绑定智能体'}
                  {row.user_name ? ` · ${row.user_name}` : ''} · {formatDateTime(row.created_at)}
                </div>
              </div>
              <div style={{ display: 'flex', gap: 22, flex: 'none' }}>
                {([
                  [String(row.run_count), '轮次'],
                  [String(row.api_calls), 'API 调用'],
                  [formatDuration(row.total_duration_ms), '耗时'],
                  [formatTokens(row.total_tokens), 'Tokens'],
                ] as const).map(([v, label]) => (
                  <div key={label} style={{ textAlign: 'right' }}>
                    <div className="mono" style={{ fontSize: 13, color: 'var(--ink-700)' }}>{v}</div>
                    <div style={{ fontSize: 11, color: 'var(--ink-400)' }}>{label}</div>
                  </div>
                ))}
              </div>
              <ChevronRight size={16} color="var(--ink-300)" style={{ flex: 'none' }} />
            </button>
          ))}
        </div>
      )}

      {total > PAGE_SIZE && (
        <div style={{
          display: 'flex', alignItems: 'center', justifyContent: 'flex-end',
          gap: 10, marginTop: 14,
        }}>
          <span className="mono" style={{ fontSize: 12, color: 'var(--ink-400)' }}>
            {page} / {totalPages}
          </span>
          <Btn size="sm" variant="quiet" disabled={page <= 1} onClick={() => setPage(p => p - 1)}>
            <ChevronLeft size={14} />
          </Btn>
          <Btn size="sm" variant="quiet" disabled={page >= totalPages} onClick={() => setPage(p => p + 1)}>
            <ChevronRight size={14} />
          </Btn>
        </div>
      )}

      {loading && rows.length > 0 && (
        <Loader2 size={14} style={{ animation: 'ncb-spin .9s linear infinite' }} />
      )}
    </PageContainer>
  )
}
