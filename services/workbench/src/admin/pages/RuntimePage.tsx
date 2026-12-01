// RuntimePage.tsx — 运行时平台页面
// 展示进程内注册表：工作引擎、计算提供程序、传输适配器、上下文桥接器、通道、
// 生命周期钩子、中间件管道。全部只读，来源是注册时写死的声明，不查库。
//
// 这个页面此前因为后端 API 从未实现而被摘掉入口（f06aa6b6）。现在接口补齐，
// 入口恢复。原本预留的「节点类型」区块**没有**恢复：后端没有节点类型注册表，
// 造一份假的比没有更糟。
import { useState, useEffect } from 'react'
import { Boxes, RefreshCw, Loader2, Network, Cpu, Cable, Radio, Webhook, GitMerge } from 'lucide-react'
import { Btn } from '@/agentos/primitives'
import { PageHeader, PageContainer, LoadingState } from '../ui/pageUtils'
import { Card, Table, EmptyState, Badge, type TableColumn } from '../ui'
import {
  runtimeApi,
  type RuntimeAdapterInfo,
  type RuntimeChannelInfo,
  type ComputeProviderInfo,
  type RuntimeInfo,
} from '../api'

const MONO: React.CSSProperties = { fontSize: 12, fontFamily: 'var(--font-mono)' }

/** 能力位的中文名。后端新增能力位而这里没跟上时，回落显示原始 key。 */
const CAPABILITY_LABELS: Record<string, string> = {
  channel_plugins: '渠道插件',
  native_memory: '自带记忆',
  canvas: '画布',
  web_ui: 'Web 控制台',
  userns_sandbox: '用户命名空间沙箱',
  inherits_org_providers: '继承机构模型配置',
  requires_companion: '需要伴生容器',
}

export function RuntimePage() {
  const [loading, setLoading] = useState(false)
  const [runtimes, setRuntimes] = useState<RuntimeInfo[]>([])
  const [computes, setComputes] = useState<ComputeProviderInfo[]>([])
  const [transports, setTransports] = useState<RuntimeAdapterInfo[]>([])
  const [bridges, setBridges] = useState<RuntimeAdapterInfo[]>([])
  const [channels, setChannels] = useState<RuntimeChannelInfo[]>([])
  const [hooks, setHooks] = useState<{ global_events: string[]; type_events: Record<string, string[]> } | null>(null)
  const [pipeline, setPipeline] = useState<{ middlewares: string[] } | null>(null)

  async function load() {
    setLoading(true)
    try {
      const [ra, cp, ta, cb, ch, hk, pl] = await Promise.all([
        runtimeApi.listRuntimes(),
        runtimeApi.listComputeProviders(),
        runtimeApi.listTransportAdapters(),
        runtimeApi.listContextBridges(),
        runtimeApi.listChannels(),
        runtimeApi.listHooks(),
        runtimeApi.getPipelineInfo(),
      ])
      setRuntimes(ra.data ?? [])
      setComputes(cp.data ?? [])
      setTransports(ta.data ?? [])
      setBridges(cb.data ?? [])
      setChannels(ch.data ?? [])
      setHooks(hk.data ?? null)
      setPipeline(pl.data ?? null)
    } catch (e) {
      console.error('Failed to fetch runtime info', e)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    load()
  }, [])

  const runtimeColumns: TableColumn<RuntimeInfo>[] = [
    { key: 'runtime_id', title: '引擎 ID', width: 130, render: (r) => <code style={MONO}>{r.runtime_id}</code> },
    { key: 'display_name', title: '名称', width: 130, render: (r) => <span style={{ fontSize: 13, fontWeight: 500 }}>{r.display_name}</span> },
    { key: 'description', title: '描述', render: (r) => <span style={{ fontSize: 12, color: 'var(--ink-500)' }}>{r.display_description || r.description}</span> },
    {
      key: 'capabilities', title: '能力', width: 280, render: (r) => {
        const on = Object.entries(r.capabilities ?? {}).filter(([, v]) => v)
        if (on.length === 0) return <span style={{ fontSize: 12, color: 'var(--ink-400)' }}>无</span>
        return (
          <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
            {on.map(([k]) => <Badge key={k}>{CAPABILITY_LABELS[k] ?? k}</Badge>)}
          </div>
        )
      },
    },
    {
      key: 'available', title: '状态', width: 80,
      render: (r) => <Badge>{r.available ? '可用' : '停用'}</Badge>,
    },
  ]

  const computeColumns: TableColumn<ComputeProviderInfo>[] = [
    { key: 'compute_id', title: '提供程序', width: 120, render: (c) => <code style={MONO}>{c.compute_id}</code> },
    { key: 'description', title: '描述', render: (c) => <span style={{ fontSize: 12, color: 'var(--ink-500)' }}>{c.description}</span> },
    {
      key: 'capabilities', title: '支持的操作', width: 320, render: (c) => (
        c.capabilities.length === 0
          ? <span style={{ fontSize: 12, color: 'var(--ink-400)' }}>无</span>
          : (
            <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
              {c.capabilities.map((cap) => <Badge key={cap}>{cap}</Badge>)}
            </div>
          )
      ),
    },
  ]

  function renderAdapterTable(title: string, icon: typeof Network, items: RuntimeAdapterInfo[]) {
    return (
      <Card title={title} style={{ marginBottom: 12 }}>
        {items.length === 0 ? (
          <EmptyState icon={icon} title={`暂无${title}`} />
        ) : (
          <Table
            columns={[
              { key: 'id', title: 'ID', width: 200, render: (a: RuntimeAdapterInfo) => <code style={MONO}>{a.id}</code> },
              { key: 'desc', title: '描述', render: (a: RuntimeAdapterInfo) => <span style={{ fontSize: 13 }}>{a.description}</span> },
            ]}
            data={items}
            rowKey={(a: RuntimeAdapterInfo) => a.id}
          />
        )}
      </Card>
    )
  }

  return (
    <PageContainer>
      <PageHeader
        icon={<Boxes size={20} style={{ color: 'var(--ink-600)' }} />}
        title="运行时平台"
        description="查看已注册的工作引擎、计算提供程序、传输与通道。托管环境的 provider 取值就来自这里"
        actions={
          <Btn variant="ghost" size="md" onClick={load} disabled={loading}>
            {loading ? <Loader2 size={16} style={{ animation: 'ncb-spin .9s linear infinite' }} /> : <RefreshCw size={16} />}
            刷新
          </Btn>
        }
      />

      {loading ? (
        <LoadingState />
      ) : (
        <>
          <Card title="工作引擎" style={{ marginBottom: 12 }}>
            {runtimes.length === 0 ? (
              <EmptyState icon={Boxes} title="暂无工作引擎" />
            ) : (
              <Table columns={runtimeColumns} data={runtimes} rowKey={(r) => r.runtime_id} />
            )}
          </Card>

          <Card title="计算提供程序" style={{ marginBottom: 12 }}>
            {computes.length === 0 ? (
              <EmptyState icon={Cpu} title="暂无计算提供程序" />
            ) : (
              <Table columns={computeColumns} data={computes} rowKey={(c) => c.compute_id} />
            )}
          </Card>

          {renderAdapterTable('传输适配器', Network, transports)}
          {renderAdapterTable('上下文桥接器', Cable, bridges)}
          {renderAdapterTable('通道', Radio, channels)}

          <Card title="生命周期钩子" style={{ marginBottom: 12 }}>
            {hooks && (hooks.global_events.length > 0 || Object.keys(hooks.type_events).length > 0) ? (
              <div style={{ padding: 4 }}>
                {hooks.global_events.length > 0 && (
                  <div style={{ marginBottom: 12 }}>
                    <div style={{ fontSize: 13, fontWeight: 600, color: 'var(--ink-700)', marginBottom: 6 }}>全局事件</div>
                    <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
                      {hooks.global_events.map((e) => <Badge key={e}>{e}</Badge>)}
                    </div>
                  </div>
                )}
                {Object.entries(hooks.type_events).map(([type, events]) => (
                  <div key={type} style={{ marginBottom: 12 }}>
                    <div style={{ fontSize: 13, fontWeight: 600, color: 'var(--ink-700)', marginBottom: 6 }}>
                      <code style={MONO}>{type}</code>
                    </div>
                    <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
                      {events.map((e) => <Badge key={e}>{e}</Badge>)}
                    </div>
                  </div>
                ))}
              </div>
            ) : (
              <EmptyState icon={Webhook} title="暂无钩子" description="当前没有插件注册生命周期钩子" />
            )}
          </Card>

          <Card title="中间件管道">
            {pipeline && pipeline.middlewares.length > 0 ? (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 4, padding: 4 }}>
                {pipeline.middlewares.map((m, i) => (
                  <div key={m} style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                    <span style={{ fontSize: 11, color: 'var(--ink-400)', width: 24, textAlign: 'right' }}>{i + 1}.</span>
                    <code style={{ ...MONO, color: 'var(--ink-700)' }}>{m}</code>
                  </div>
                ))}
              </div>
            ) : (
              <EmptyState icon={GitMerge} title="暂无中间件" />
            )}
          </Card>
        </>
      )}
    </PageContainer>
  )
}
