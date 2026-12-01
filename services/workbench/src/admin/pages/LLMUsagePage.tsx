// LLMUsagePage.tsx — 大模型用量统计页面
// 展示汇总卡片、趋势折线图、模型分布饼图、模型明细表格、AI 员工排行表格。
// 对标 Portal 的 OrgSettingsLlmUsage.vue，使用 echarts-for-react 渲染图表。
import { useState, useEffect, useMemo, type CSSProperties } from 'react'
import { BarChart3, RefreshCw, Coins, Phone, CheckCircle, Timer, Loader2 } from 'lucide-react'
import ReactECharts from 'echarts-for-react'
import { Btn } from '@/agentos/primitives'
import { PageHeader, PageContainer, LoadingState } from '../ui/pageUtils'
import { Table, Card, EmptyState, type TableColumn } from '../ui'
import { llmUsageApi } from '../api'

/* ── 类型 ── */

interface UsageSummary {
  total_tokens: number
  prompt_tokens: number
  completion_tokens: number
  total_calls: number
  success_calls: number
  error_calls: number
  avg_latency_ms: number
}
interface TimeseriesPoint { date: string; total_tokens: number; calls: number }
interface ModelUsage {
  provider: string
  model: string | null
  key_source: string | null
  total_tokens: number
  calls: number
  avg_latency_ms: number
}
interface InstanceUsage {
  instance_id: string
  instance_name: string | null
  total_tokens: number
  calls: number
}
interface LlmReport {
  summary: UsageSummary
  timeseries: TimeseriesPoint[]
  by_model: ModelUsage[]
  top_instances: InstanceUsage[]
}

/* ── 工具函数 ── */

const PALETTE = ['#10b981', '#0ea5e9', '#6366f1', '#f59e0b', '#64748b', '#ec4899']

function isoDay(d: Date): string {
  return d.toISOString().slice(0, 10)
}

function fmt(n: number): string {
  return (n ?? 0).toLocaleString()
}

function sourceLabel(src: string | null): string {
  if (src === 'org') return '组织'
  if (src === 'personal') return '个人'
  return '-'
}

function sourceBadgeStyle(src: string | null): CSSProperties {
  if (src === 'personal') {
    return { background: 'rgba(245,158,11,0.1)', color: '#d97706', padding: '2px 8px', borderRadius: 5, fontSize: 11 }
  }
  return { background: 'rgba(16,185,129,0.1)', color: '#059669', padding: '2px 8px', borderRadius: 5, fontSize: 11 }
}

/* ── 页面组件 ── */

export function LLMUsagePage() {
  const [loading, setLoading] = useState(false)
  const [report, setReport] = useState<LlmReport | null>(null)
  const [fromTime, setFromTime] = useState(isoDay(new Date(Date.now() - 29 * 86400000)))
  const [toTime, setToTime] = useState(isoDay(new Date()))

  async function load() {
    setLoading(true)
    try {
      const res = await llmUsageApi.getReport({
        from_time: fromTime,
        to_time: toTime,
      })
      setReport((res as { data: LlmReport }).data ?? null)
    } catch (e) {
      console.error('Failed to fetch usage report', e)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    load()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const hasData = (report?.summary?.total_calls ?? 0) > 0

  const summaryCards = useMemo(() => {
    const s = report?.summary
    if (!s) return []
    const rate = s.total_calls ? Math.round((s.success_calls / s.total_calls) * 100) : 0
    return [
      { icon: Coins, label: '总 Token 数', value: fmt(s.total_tokens), color: '#059669' },
      { icon: Phone, label: '总调用次数', value: fmt(s.total_calls), color: '#0ea5e9' },
      { icon: CheckCircle, label: '成功率', value: `${rate}%`, color: '#6366f1' },
      { icon: Timer, label: '平均延迟', value: `${s.avg_latency_ms} ms`, color: '#f59e0b' },
    ]
  }, [report])

  const trendOption = useMemo(() => {
    const ts = report?.timeseries ?? []
    return {
      tooltip: { trigger: 'axis' as const },
      legend: { data: ['总 Token 数', '总调用次数'], bottom: 0 },
      grid: { left: 56, right: 56, top: 24, bottom: 48 },
      xAxis: { type: 'category' as const, data: ts.map((p) => p.date) },
      yAxis: [
        { type: 'value' as const, name: 'Tokens' },
        { type: 'value' as const, name: '调用次数' },
      ],
      series: [
        {
          name: '总 Token 数',
          type: 'line' as const,
          smooth: true,
          areaStyle: { opacity: 0.12 },
          itemStyle: { color: PALETTE[0] },
          data: ts.map((p) => p.total_tokens),
        },
        {
          name: '总调用次数',
          type: 'line' as const,
          smooth: true,
          yAxisIndex: 1,
          itemStyle: { color: PALETTE[1] },
          data: ts.map((p) => p.calls),
        },
      ],
    }
  }, [report])

  const modelPieOption = useMemo(() => {
    const agg = new Map<string, number>()
    for (const m of report?.by_model ?? []) {
      const name = m.model || m.provider
      agg.set(name, (agg.get(name) ?? 0) + m.total_tokens)
    }
    return {
      tooltip: { trigger: 'item' as const, formatter: '{b}: {c} ({d}%)' },
      legend: { type: 'scroll' as const, bottom: 0 },
      color: PALETTE,
      series: [
        {
          type: 'pie' as const,
          radius: ['42%', '68%'],
          center: ['50%', '44%'],
          label: { show: false },
          data: [...agg].map(([name, value]) => ({ name, value })),
        },
      ],
    }
  }, [report])

  const modelColumns: TableColumn<ModelUsage>[] = [
    {
      key: 'provider',
      title: 'Provider',
      width: 140,
      render: (m) => <span style={{ fontSize: 13 }}>{m.provider}</span>,
    },
    {
      key: 'model',
      title: '模型',
      width: 200,
      render: (m) => (
        <span style={{ fontSize: 12, fontFamily: 'var(--font-mono)', color: 'var(--ink-500)' }}>
          {m.model || '-'}
        </span>
      ),
    },
    {
      key: 'source',
      title: 'Key 来源',
      width: 80,
      render: (m) => (
        <span style={sourceBadgeStyle(m.key_source)}>{sourceLabel(m.key_source)}</span>
      ),
    },
    {
      key: 'tokens',
      title: 'Token 数',
      width: 120,
      align: 'right',
      render: (m) => <span style={{ fontSize: 13 }}>{fmt(m.total_tokens)}</span>,
    },
    {
      key: 'calls',
      title: '调用次数',
      width: 100,
      align: 'right',
      render: (m) => <span style={{ fontSize: 13 }}>{fmt(m.calls)}</span>,
    },
    {
      key: 'latency',
      title: '平均延迟',
      width: 100,
      align: 'right',
      render: (m) => <span style={{ fontSize: 12, color: 'var(--ink-500)' }}>{m.avg_latency_ms} ms</span>,
    },
  ]

  const instanceColumns: TableColumn<InstanceUsage>[] = [
    {
      key: 'name',
      title: 'AI 员工',
      render: (ins) => <span style={{ fontSize: 13 }}>{ins.instance_name || ins.instance_id}</span>,
    },
    {
      key: 'tokens',
      title: 'Token 数',
      width: 120,
      align: 'right',
      render: (ins) => <span style={{ fontSize: 13 }}>{fmt(ins.total_tokens)}</span>,
    },
    {
      key: 'calls',
      title: '调用次数',
      width: 100,
      align: 'right',
      render: (ins) => <span style={{ fontSize: 13 }}>{fmt(ins.calls)}</span>,
    },
  ]

  return (
    <PageContainer>
      <PageHeader
        icon={<BarChart3 size={20} style={{ color: 'var(--ink-600)' }} />}
        title="大模型用量"
        description="查看组织内各 Provider 的 Token 消耗统计"
        actions={
          <div style={{ display: 'flex', gap: 8 }}>
            <Btn variant="ghost" size="md" onClick={load} disabled={loading}>
              {loading ? <Loader2 size={16} style={{ animation: 'ncb-spin .9s linear infinite' }} /> : <RefreshCw size={16} />}
              刷新
            </Btn>
          </div>
        }
      />

      {/* 筛选 */}
      <div style={{ display: 'flex', gap: 12, marginBottom: 16, alignItems: 'flex-end' }}>
        <div>
          <label style={{ fontSize: 12, color: 'var(--ink-500)', marginBottom: 4, display: 'block' }}>开始日期</label>
          <input
            type="date"
            value={fromTime}
            onChange={(e) => setFromTime(e.target.value)}
            style={{
              height: 32, padding: '0 8px', fontSize: 13,
              border: '1px solid var(--line-2)', borderRadius: 9, fontFamily: 'inherit',
              color: 'var(--ink-900)', background: '#fff',
            }}
          />
        </div>
        <div>
          <label style={{ fontSize: 12, color: 'var(--ink-500)', marginBottom: 4, display: 'block' }}>结束日期</label>
          <input
            type="date"
            value={toTime}
            onChange={(e) => setToTime(e.target.value)}
            style={{
              height: 32, padding: '0 8px', fontSize: 13,
              border: '1px solid var(--line-2)', borderRadius: 9, fontFamily: 'inherit',
              color: 'var(--ink-900)', background: '#fff',
            }}
          />
        </div>
        <Btn variant="primary" size="md" onClick={load} disabled={loading}>
          {loading ? <Loader2 size={16} style={{ animation: 'ncb-spin .9s linear infinite' }} /> : null}
          查询
        </Btn>
      </div>

      {loading ? (
        <LoadingState />
      ) : !report ? (
        <EmptyState icon={BarChart3} title="暂无数据" description="点击刷新以获取用量数据" />
      ) : (
        <>
          {/* 汇总卡片 */}
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4, 1fr)', gap: 12, marginBottom: 16 }}>
            {summaryCards.map((c) => {
              const Icon = c.icon
              return (
                <div
                  key={c.label}
                  style={{
                    display: 'flex', alignItems: 'center', gap: 14,
                    padding: 18, borderRadius: 12, border: '1px solid var(--line-2)', background: '#fff',
                  }}
                >
                  <div
                    style={{
                      display: 'flex', alignItems: 'center', justifyContent: 'center',
                      width: 44, height: 44, flex: 'none', borderRadius: 10,
                      background: `${c.color}1a`, color: c.color,
                    }}
                  >
                    <Icon size={20} />
                  </div>
                  <div style={{ minWidth: 0 }}>
                    <div style={{ fontSize: 20, fontWeight: 600, lineHeight: 1.2 }}>{c.value}</div>
                    <div style={{ fontSize: 12, color: 'var(--ink-400)' }}>{c.label}</div>
                  </div>
                </div>
              )
            })}
          </div>

          {!hasData ? (
            <EmptyState icon={BarChart3} title="当前时间范围内暂无用量数据" description="尝试调整筛选日期范围或等待 AI 员工产生新的调用记录" />
          ) : (
            <>
              {/* 趋势图 + 模型分布 */}
              <div style={{ display: 'grid', gridTemplateColumns: '2fr 1fr', gap: 12, marginBottom: 16 }}>
                <Card title="用量趋势">
                  <ReactECharts option={trendOption} style={{ height: 288 }} />
                </Card>
                <Card title="模型分布">
                  <ReactECharts option={modelPieOption} style={{ height: 288 }} />
                </Card>
              </div>

              {/* 模型明细 */}
              <div style={{ marginBottom: 16 }}>
                <div style={{ fontSize: 14, fontWeight: 600, color: 'var(--ink-700)', marginBottom: 8 }}>模型明细</div>
                <Table
                  columns={modelColumns}
                  data={report.by_model ?? []}
                  rowKey={(_, i) => String(i)}
                  emptyState={<EmptyState icon={BarChart3} title="暂无模型明细" />}
                />
              </div>

              {/* AI 员工排行 */}
              <div>
                <div style={{ fontSize: 14, fontWeight: 600, color: 'var(--ink-700)', marginBottom: 8 }}>AI 员工排行</div>
                <Table
                  columns={instanceColumns}
                  data={report.top_instances ?? []}
                  rowKey={(ins) => ins.instance_id}
                  emptyState={<EmptyState icon={BarChart3} title="暂无 AI 员工用量" />}
                />
              </div>
            </>
          )}
        </>
      )}
    </PageContainer>
  )
}
