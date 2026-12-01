// RetrievalTab.tsx — 检索测试：左栏输入与调参、右栏结果。用知识库已保存的检索配置做初值，
// 可临时调参试跑，只影响本次查询，不写回知识库设置（写回在「设置」tab）。
import { useEffect, useState } from 'react'
import { Icon } from '../icons'
import { Badge, Btn } from '../primitives'
import * as kbApi from './api'
import { Checkbox, ErrorBar, Field, Select, Slider, errMsg } from './controls'
import type {
  AvailableRerankModel,
  KnowledgeBaseInfo,
  KnowledgeSearchHit,
  KnowledgeSearchResult,
  SearchMethod,
} from './types'

const MAX_QUERY_LEN = 500
const MAX_RECENTS = 8

const METHOD_OPTIONS: { value: SearchMethod; label: string }[] = [
  { value: 'vector', label: '向量检索' },
  { value: 'full_text', label: '全文检索' },
  { value: 'hybrid', label: '混合检索' },
]

const MODE_LABEL: Record<string, string> = {
  vector: '向量检索',
  full_text: '全文检索',
  hybrid: '混合检索',
  external: '外部知识库',
}

/** 会话内的测试记录：仅存在于当前页面，刷新即清空，用于快速回填上一次的提问。 */
type Recent = { text: string; at: number; hits: number }

export function RetrievalTab({ kb }: { kb: KnowledgeBaseInfo }) {
  const isExternal = kb.provider === 'external'
  const cfg = kb.retrieval

  const [query, setQuery] = useState('')
  const [method, setMethod] = useState<SearchMethod>(cfg.search_method)
  const [topK, setTopK] = useState(cfg.top_k)
  const [thresholdOn, setThresholdOn] = useState(cfg.score_threshold_enabled)
  const [threshold, setThreshold] = useState(cfg.score_threshold)
  const [vectorWeight, setVectorWeight] = useState(cfg.vector_weight)
  const [rerankModel, setRerankModel] = useState<string>(
    cfg.rerank_enabled && cfg.rerank_model ? cfg.rerank_model : '',
  )
  const [rerankModels, setRerankModels] = useState<AvailableRerankModel[]>([])

  const [showParams, setShowParams] = useState(false)
  const [focused, setFocused] = useState(false)
  const [recents, setRecents] = useState<Recent[]>([])
  const [result, setResult] = useState<KnowledgeSearchResult | null>(null)
  const [searching, setSearching] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (isExternal) return
    let alive = true
    kbApi
      .listRerankModels()
      .then((models) => { if (alive) setRerankModels(models) })
      .catch(() => { /* 拿不到重排模型时只是少一个可选项，不打断检索测试 */ })
    return () => { alive = false }
  }, [isExternal])

  const run = async (raw?: string) => {
    const text = raw ?? query
    const q = text.trim()
    if (!q || searching) return
    if (raw !== undefined) setQuery(raw)
    setSearching(true)
    setError('')
    try {
      const res = await kbApi.searchKb(kb.id, q, {
        limit: topK,
        similarity_threshold: thresholdOn ? threshold : undefined,
        vector_weight: isExternal ? undefined : vectorWeight,
        rerank_model: isExternal ? undefined : (rerankModel || undefined),
        search_method: isExternal ? undefined : method,
      })
      setResult(res)
      setRecents((prev) => [
        { text: q, at: Date.now(), hits: res.hits.length },
        ...prev.filter((r) => r.text !== q),
      ].slice(0, MAX_RECENTS))
    } catch (e) {
      setError(errMsg(e, '检索失败'))
      setResult(null)
    } finally {
      setSearching(false)
    }
  }

  const paramSummary = [
    isExternal ? '外部检索' : MODE_LABEL[method],
    `返回 ${topK} 条`,
    thresholdOn ? `阈值 ${threshold.toFixed(2)}` : null,
    !isExternal && method === 'hybrid' ? `向量权重 ${vectorWeight.toFixed(2)}` : null,
    rerankModel ? '已重排' : null,
  ].filter(Boolean).join(' · ')

  const canRun = query.trim().length > 0 && !searching

  return (
    <div style={{ flex: 1, display: 'flex', height: '100%', minHeight: 0 }}>
      {/* 左栏：源文本 + 参数 + 记录 */}
      <div
        style={{
          width: 400,
          flex: 'none',
          minWidth: 0,
          borderRight: '1px solid var(--line)',
          display: 'flex',
          flexDirection: 'column',
          minHeight: 0,
        }}
      >
        <div style={{ flex: 'none', padding: '20px 22px 0' }}>
          <div style={{ fontSize: 14, fontWeight: 600, color: 'var(--ink-900)' }}>检索测试</div>
          <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 3, lineHeight: 1.6 }}>
            用一段真实提问试跑，看看 AI 员工能召回哪些内容。这里的调参只作用于本次查询，不会改动知识库设置。
          </div>
        </div>

        <div
          style={{
            flex: 1,
            minHeight: 0,
            overflowY: 'auto',
            padding: '14px 22px 24px',
            display: 'flex',
            flexDirection: 'column',
            gap: 12,
          }}
        >
          {/* 源文本卡片 */}
          <div
            style={{
              border: `1px solid ${focused ? 'var(--ink-400)' : 'var(--line-2)'}`,
              borderRadius: 12,
              overflow: 'hidden',
              transition: 'border-color .14s',
            }}
          >
            <div
              style={{
                display: 'flex',
                alignItems: 'center',
                gap: 8,
                padding: '8px 10px 8px 12px',
                background: 'var(--hover)',
                borderBottom: '1px solid var(--line-2)',
              }}
            >
              <span style={{ flex: 1, fontSize: 12.5, fontWeight: 600, color: 'var(--ink-700)' }}>源文本</span>
              <Badge tone="info">{isExternal ? '外部检索' : MODE_LABEL[method]}</Badge>
              <Btn
                variant="quiet"
                size="sm"
                onClick={() => setShowParams(!showParams)}
                title="检索参数（仅本次生效）"
                style={{ padding: '0 8px' }}
              >
                <Icon.Sliders size={14} />
                <Icon.Chevron
                  size={12}
                  style={{ transform: showParams ? 'rotate(180deg)' : 'none', transition: 'transform .14s' }}
                />
              </Btn>
            </div>

            <textarea
              value={query}
              rows={7}
              maxLength={MAX_QUERY_LEN}
              placeholder="请输入文本，建议使用简短的陈述句或问句。"
              onChange={(e) => setQuery(e.target.value)}
              onFocus={() => setFocused(true)}
              onBlur={() => setFocused(false)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) void run()
              }}
              style={{
                width: '100%',
                border: 'none',
                outline: 'none',
                resize: 'none',
                padding: '12px 13px',
                fontSize: 13.5,
                lineHeight: 1.7,
                color: 'var(--ink-900)',
                background: '#fff',
                display: 'block',
              }}
            />

            <div style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '8px 10px 10px 13px' }}>
              <span className="mono" style={{ flex: 1, fontSize: 11, color: 'var(--ink-400)' }}>
                {query.length} / {MAX_QUERY_LEN}
              </span>
              <span style={{ fontSize: 11, color: 'var(--ink-400)' }}>⌘/Ctrl + Enter</span>
              <Btn
                variant="primary"
                size="sm"
                onClick={() => void run()}
                style={{ opacity: canRun ? 1 : 0.45, cursor: canRun ? 'pointer' : 'default' }}
              >
                <Icon.Search size={14} />
                {searching ? '测试中…' : '测试'}
              </Btn>
            </div>
          </div>

          {showParams && (
            <div
              style={{
                border: '1px solid var(--line-2)',
                borderRadius: 12,
                padding: '13px 14px',
                display: 'flex',
                flexDirection: 'column',
                gap: 13,
              }}
            >
              <div style={{ fontSize: 12, color: 'var(--ink-400)', lineHeight: 1.6 }}>
                以下参数仅作用于本次测试，不会写回知识库设置。
              </div>
              {!isExternal && (
                <Field label="检索方式">
                  <Select
                    value={method}
                    onChange={(v) => setMethod(v as SearchMethod)}
                    options={METHOD_OPTIONS}
                  />
                </Field>
              )}
              <Field label={`返回条数 · ${topK}`}>
                <Slider value={topK} min={1} max={20} step={1} onChange={setTopK} />
              </Field>
              <Field label={thresholdOn ? `相似度阈值 · ${threshold.toFixed(2)}` : '相似度阈值'}>
                <Checkbox checked={thresholdOn} onChange={setThresholdOn} label="启用阈值过滤" />
                <Slider
                  value={threshold}
                  min={0}
                  max={1}
                  step={0.01}
                  onChange={setThreshold}
                  disabled={!thresholdOn}
                />
              </Field>
              {!isExternal && method === 'hybrid' && (
                <Field
                  label={`向量权重 · ${vectorWeight.toFixed(2)}`}
                  hint={`关键词权重 ${(1 - vectorWeight).toFixed(2)}`}
                >
                  <Slider value={vectorWeight} min={0} max={1} step={0.05} onChange={setVectorWeight} />
                </Field>
              )}
              {!isExternal && rerankModels.length > 0 && (
                <Field label="重排模型" hint="对初筛结果二次排序，更准但更慢">
                  <Select
                    value={rerankModel}
                    onChange={setRerankModel}
                    options={[
                      { value: '', label: '不使用' },
                      ...rerankModels.map((m) => ({ value: m.model, label: m.name })),
                    ]}
                  />
                </Field>
              )}
            </div>
          )}

          {!showParams && (
            <div className="mono" style={{ fontSize: 11, color: 'var(--ink-400)', lineHeight: 1.6 }}>
              {paramSummary}
            </div>
          )}

          {error && <ErrorBar text={error} />}

          <div style={{ display: 'flex', flexDirection: 'column', gap: 7, marginTop: 2 }}>
            <div style={{ fontSize: 12.5, fontWeight: 600, color: 'var(--ink-700)' }}>本次会话记录</div>
            {recents.length === 0 ? (
              <div style={{ fontSize: 12, color: 'var(--ink-400)', lineHeight: 1.6 }}>
                测试过的提问会列在这里，点击即可重跑。
              </div>
            ) : (
              recents.map((r) => (
                <button
                  key={`${r.at}`}
                  type="button"
                  onClick={() => void run(r.text)}
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    gap: 9,
                    padding: '8px 10px',
                    border: '1px solid var(--line-2)',
                    borderRadius: 9,
                    background: '#fff',
                    cursor: 'pointer',
                    textAlign: 'left',
                  }}
                  onMouseEnter={(e) => { e.currentTarget.style.background = 'var(--hover)' }}
                  onMouseLeave={(e) => { e.currentTarget.style.background = '#fff' }}
                >
                  <Icon.Clock size={13} style={{ color: 'var(--ink-400)', flex: 'none' }} />
                  <span
                    style={{ flex: 1, minWidth: 0, fontSize: 12.5, color: 'var(--ink-700)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}
                  >
                    {r.text}
                  </span>
                  <span className="mono" style={{ fontSize: 10.5, color: 'var(--ink-400)', flex: 'none' }}>
                    {r.hits} 条 · {formatClock(r.at)}
                  </span>
                </button>
              ))
            )}
          </div>
        </div>
      </div>

      {/* 右栏：召回结果 */}
      <div
        style={{
          flex: 1,
          minWidth: 0,
          display: 'flex',
          flexDirection: 'column',
          minHeight: 0,
          background: 'var(--canvas)',
        }}
      >
        {result ? (
          <>
            <div
              style={{
                flex: 'none',
                display: 'flex',
                alignItems: 'center',
                flexWrap: 'wrap',
                gap: 8,
                padding: '14px 24px',
                borderBottom: '1px solid var(--line)',
                background: '#fff',
              }}
            >
              <span style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-900)' }}>
                命中 {result.hits.length} 条
              </span>
              {result.mode && <Badge tone="info">{MODE_LABEL[result.mode] ?? result.mode}</Badge>}
              {result.rerank_model && <Badge>重排 {result.rerank_model}</Badge>}
              {result.similarity_threshold != null && (
                <Badge>阈值 {result.similarity_threshold.toFixed(2)}</Badge>
              )}
              {result.vector_weight != null && result.mode === 'hybrid' && (
                <Badge>向量权重 {result.vector_weight.toFixed(2)}</Badge>
              )}
            </div>

            <div
              style={{
                flex: 1,
                minHeight: 0,
                overflowY: 'auto',
                padding: '18px 24px 28px',
                display: 'flex',
                flexDirection: 'column',
              }}
            >
              {result.hits.length === 0 ? (
                <ResultPlaceholder
                  title="没有命中任何内容"
                  desc="可以降低相似度阈值、改用混合检索，或确认文档已处于「就绪」状态。"
                />
              ) : (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 10, maxWidth: 780 }}>
                  {result.hits.map((h, i) => (
                    <HitCard
                      key={h.chunk_id || `${h.document_id}-${h.chunk_ordinal}`}
                      hit={h}
                      rank={i + 1}
                    />
                  ))}
                </div>
              )}
            </div>
          </>
        ) : (
          <ResultPlaceholder
            title="检索结果将展示在这里"
            desc="在左侧输入一段提问后点击「测试」，即可看到命中的分段与得分明细。"
          />
        )}
      </div>
    </div>
  )
}

function ResultPlaceholder({ title, desc }: { title: string; desc: string }) {
  return (
    <div
      style={{
        flex: 1,
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        justifyContent: 'center',
        gap: 10,
        padding: '48px 24px',
        textAlign: 'center',
      }}
    >
      <span
        style={{
          width: 52,
          height: 52,
          borderRadius: 16,
          display: 'inline-flex',
          alignItems: 'center',
          justifyContent: 'center',
          background: '#fff',
          border: '1px solid var(--line-2)',
          color: 'var(--ink-300)',
        }}
      >
        <Icon.Search size={24} />
      </span>
      <div style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-700)' }}>{title}</div>
      <div style={{ fontSize: 12.5, color: 'var(--ink-400)', maxWidth: 340, lineHeight: 1.7 }}>{desc}</div>
    </div>
  )
}

function HitCard({ hit, rank }: { hit: KnowledgeSearchHit; rank: number }) {
  const [expanded, setExpanded] = useState(false)
  const full = hit.content || hit.snippet
  const truncated = full.length > 220

  return (
    <div style={{ border: '1px solid var(--line-2)', borderRadius: 12, padding: '12px 14px', background: '#fff' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 7 }}>
        <span
          className="mono"
          style={{
            width: 20,
            height: 20,
            flex: 'none',
            borderRadius: 6,
            display: 'inline-flex',
            alignItems: 'center',
            justifyContent: 'center',
            background: 'var(--hover)',
            fontSize: 10.5,
            color: 'var(--ink-500)',
          }}
        >
          {rank}
        </span>
        <Icon.Doc size={14} style={{ color: 'var(--ink-400)', flex: 'none' }} />
        <span
          style={{ flex: 1, minWidth: 0, fontSize: 13, fontWeight: 600, color: 'var(--ink-900)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}
        >
          {hit.document_title || '未命名文档'}
        </span>
        <span className="mono" style={{ fontSize: 10.5, color: 'var(--ink-400)' }}>#{hit.chunk_ordinal + 1}</span>
        <Badge tone="ok">{hit.score.toFixed(3)}</Badge>
      </div>

      <div style={{ fontSize: 12.5, color: 'var(--ink-700)', lineHeight: 1.75, whiteSpace: 'pre-wrap' }}>
        {expanded || !truncated ? full : `${full.slice(0, 220)}…`}
      </div>
      {truncated && (
        <button
          type="button"
          onClick={() => setExpanded(!expanded)}
          style={{ marginTop: 6, background: 'none', border: 'none', padding: 0, cursor: 'pointer', fontSize: 12, color: 'var(--accent)' }}
        >
          {expanded ? '收起' : '展开全文'}
        </button>
      )}

      <div className="mono" style={{ display: 'flex', flexWrap: 'wrap', gap: 10, marginTop: 8, fontSize: 10.5, color: 'var(--ink-400)' }}>
        {hit.cosine_sim != null && <span>余弦相似度 {hit.cosine_sim.toFixed(3)}</span>}
        {hit.keyword_score != null && <span>关键词得分 {hit.keyword_score.toFixed(3)}</span>}
        {hit.rerank_score != null && <span>重排得分 {hit.rerank_score.toFixed(3)}</span>}
        {hit.keyword_hit && <span>关键词命中</span>}
      </div>
    </div>
  )
}

function formatClock(ts: number): string {
  return new Date(ts).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })
}
