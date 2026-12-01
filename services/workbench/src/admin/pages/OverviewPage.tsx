// OverviewPage.tsx — 全站运维概览
// 旧的概览页是按组织聚合用量的，多租户移除后那个口径没了，这里换成全站维度。
// 数据全部来自后端一次聚合（/platform-overview），无需连接 K8s —— 集群挂了
// 恰恰是最需要打开这一页的时候。
import { useState, useEffect } from 'react'
import {
  LayoutDashboard, RefreshCw, Loader2, Server, Boxes, Cpu, MemoryStick,
  HardDrive, Coins, Plug, Users, Building2, TriangleAlert,
} from 'lucide-react'
import type { LucideIcon } from 'lucide-react'
import { Btn } from '@/agentos/primitives'
import { Card, EmptyState } from '../ui'
import { PageHeader, PageContainer, LoadingState } from '../ui/pageUtils'
import { platformOverviewApi, type PlatformOverview } from '../api'

function fmtBytes(bytes: number): string {
  if (bytes >= 1024 ** 4) return (bytes / 1024 ** 4).toFixed(1) + ' TiB'
  if (bytes >= 1024 ** 3) return (bytes / 1024 ** 3).toFixed(1) + ' GiB'
  if (bytes >= 1024 ** 2) return (bytes / 1024 ** 2).toFixed(1) + ' MiB'
  if (bytes >= 1024) return (bytes / 1024).toFixed(1) + ' KiB'
  return bytes + ' B'
}

function fmtNum(n: number): string {
  return (n ?? 0).toLocaleString()
}

/** 实例状态的中文名。后端可能新增状态，认不出的原样显示。 */
const STATUS_LABELS: Record<string, string> = {
  creating: '创建中',
  pending: '等待调度',
  deploying: '部署中',
  running: '运行中',
  learning: '学习中',
  restarting: '重启中',
  updating: '更新中',
  rebuilding: '重建中',
  restoring: '恢复中',
  failed: '失败',
  deleting: '删除中',
}

const HEALTH_LABELS: Record<string, string> = {
  healthy: '健康',
  unhealthy: '异常',
  degraded: '降级',
  unknown: '未体检',
}

const HEALTH_TONES: Record<string, string> = {
  healthy: 'var(--ok)',
  unhealthy: 'var(--danger)',
  degraded: 'var(--run)',
  unknown: 'var(--ink-400)',
}

export function OverviewPage() {
  const [loading, setLoading] = useState(true)
  const [data, setData] = useState<PlatformOverview | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => { void load() }, [])

  async function load() {
    setLoading(true)
    setError(null)
    try {
      const res = await platformOverviewApi.get()
      setData(res.data ?? null)
    } catch (e) {
      setError(e instanceof Error ? e.message : '加载失败')
    } finally {
      setLoading(false)
    }
  }

  const header = (
    <PageHeader
      icon={<LayoutDashboard size={20} style={{ color: 'var(--ink-600)' }} />}
      title="运维概览"
      description="全站实例、集群、资源与模型调用的即时状态"
      actions={
        <Btn variant="ghost" size="md" onClick={() => void load()} disabled={loading}>
          {loading
            ? <Loader2 size={16} style={{ animation: 'ncb-spin .9s linear infinite' }} />
            : <RefreshCw size={16} />}
          刷新
        </Btn>
      }
    />
  )

  if (loading) return <PageContainer>{header}<LoadingState /></PageContainer>

  if (error || !data) {
    return (
      <PageContainer>
        {header}
        <Card>
          <EmptyState
            icon={TriangleAlert}
            title="拿不到概览数据"
            description={error ?? '后端没有返回内容'}
          />
        </Card>
      </PageContainer>
    )
  }

  const { instances, clusters, resources, collaboration, llm } = data
  const llmSuccessRate = llm.total_calls > 0
    ? ((llm.success_calls / llm.total_calls) * 100).toFixed(1) + '%'
    : '—'

  const cards: { icon: LucideIcon; label: string; value: string; hint?: string; color: string }[] = [
    {
      icon: Boxes, label: 'AI 员工', value: fmtNum(instances.total),
      hint: `${instances.running} 个运行中`, color: '#0ea5e9',
    },
    {
      icon: Plug, label: '隧道在线', value: fmtNum(instances.tunnel_connected),
      hint: instances.running > 0
        ? `占运行中的 ${Math.round((instances.tunnel_connected / instances.running) * 100)}%`
        : '当前没有运行中的员工',
      color: '#14b8a6',
    },
    {
      icon: Server, label: '集群', value: fmtNum(clusters.total),
      hint: `${clusters.by_health.healthy ?? 0} 个健康`, color: '#6366f1',
    },
    {
      icon: Cpu, label: 'CPU 申请量', value: resources.cpu_cores.toFixed(1) + ' 核',
      hint: '未回收实例的 request 合计', color: '#059669',
    },
    {
      icon: MemoryStick, label: '内存申请量', value: fmtBytes(resources.mem_bytes),
      hint: '未回收实例的 request 合计', color: '#f59e0b',
    },
    {
      icon: HardDrive, label: '存储申请量', value: fmtBytes(resources.storage_bytes),
      hint: 'PVC 声明容量合计', color: '#8b5cf6',
    },
    {
      icon: Coins, label: `Token（${llm.window_days} 天）`, value: fmtNum(llm.total_tokens),
      hint: `${fmtNum(llm.total_calls)} 次调用，成功率 ${llmSuccessRate}`, color: '#ec4899',
    },
    {
      icon: Building2, label: '办公室', value: fmtNum(collaboration.workspaces),
      hint: `${collaboration.projects} 个项目`, color: '#0891b2',
    },
    {
      icon: Users, label: '成员', value: fmtNum(collaboration.users_active),
      hint: `共 ${collaboration.users_total} 人`, color: '#7c3aed',
    },
  ]

  const failed = instances.failed
  const unhealthyClusters = (clusters.by_health.unhealthy ?? 0) + (clusters.by_health.degraded ?? 0)

  return (
    <PageContainer>
      {header}

      {/* 需要立刻处理的事排在最上面，没有就不占版面 */}
      {(failed > 0 || unhealthyClusters > 0) && (
        <div
          style={{
            display: 'flex', alignItems: 'center', gap: 10,
            padding: '12px 16px', marginBottom: 16, borderRadius: 10,
            border: '1px solid var(--danger)', background: 'var(--danger-bg)',
            color: 'var(--danger)', fontSize: 13,
          }}
        >
          <TriangleAlert size={17} style={{ flex: 'none' }} />
          <span>
            {failed > 0 && `${failed} 个 AI 员工处于失败状态`}
            {failed > 0 && unhealthyClusters > 0 && '；'}
            {unhealthyClusters > 0 && `${unhealthyClusters} 个集群体检未通过`}
            。
          </span>
        </div>
      )}

      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fill, minmax(230px, 1fr))',
          gap: 12,
          marginBottom: 16,
        }}
      >
        {cards.map((c) => {
          const Icon = c.icon
          return (
            <div
              key={c.label}
              style={{
                display: 'flex', alignItems: 'center', gap: 14,
                padding: 18, borderRadius: 12,
                border: '1px solid var(--line-2)', background: '#fff',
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
                <div style={{ fontSize: 12, color: 'var(--ink-500)' }}>{c.label}</div>
                {c.hint && (
                  <div style={{ fontSize: 11.5, color: 'var(--ink-400)', marginTop: 2 }}>{c.hint}</div>
                )}
              </div>
            </div>
          )
        })}
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(300px, 1fr))', gap: 12 }}>
        <Card title="AI 员工状态分布">
          <Breakdown
            entries={instances.by_status}
            total={instances.total}
            label={(k) => STATUS_LABELS[k] ?? k}
            color={(k) => (k === 'failed' ? 'var(--danger)' : k === 'running' ? 'var(--ok)' : 'var(--ink-400)')}
            empty="还没有部署任何 AI 员工"
          />
        </Card>

        <Card title="运行时分布">
          <Breakdown
            entries={instances.by_runtime}
            total={instances.total}
            label={(k) => k}
            color={() => 'var(--ink-600)'}
            empty="还没有部署任何 AI 员工"
          />
        </Card>

        <Card title="集群健康">
          <Breakdown
            entries={clusters.by_health}
            total={clusters.total}
            label={(k) => HEALTH_LABELS[k] ?? k}
            color={(k) => HEALTH_TONES[k] ?? 'var(--ink-400)'}
            empty="还没有接入集群"
          />
        </Card>
      </div>
    </PageContainer>
  )
}

/** 计数明细：一行一项，带占比条。 */
function Breakdown({
  entries, total, label, color, empty,
}: {
  entries: Record<string, number>
  total: number
  label: (key: string) => string
  color: (key: string) => string
  empty: string
}) {
  const items = Object.entries(entries).sort((a, b) => b[1] - a[1])
  if (items.length === 0) {
    return (
      <div style={{ padding: '28px 16px', textAlign: 'center', fontSize: 13, color: 'var(--ink-400)' }}>
        {empty}
      </div>
    )
  }
  return (
    <div style={{ padding: '4px 16px 14px' }}>
      {items.map(([key, count]) => {
        const pct = total > 0 ? (count / total) * 100 : 0
        return (
          <div key={key} style={{ marginTop: 12 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 13, marginBottom: 5 }}>
              <span style={{ color: 'var(--ink-700)' }}>{label(key)}</span>
              <span style={{ color: 'var(--ink-500)', fontVariantNumeric: 'tabular-nums' }}>{count}</span>
            </div>
            <div style={{ height: 5, borderRadius: 3, background: 'var(--hover)', overflow: 'hidden' }}>
              <div style={{ width: `${pct}%`, height: '100%', background: color(key) }} />
            </div>
          </div>
        )
      })}
    </div>
  )
}
