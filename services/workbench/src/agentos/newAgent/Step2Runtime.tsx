// Step2Runtime.tsx — 第 2 步 · 承载方式 / 工作引擎 / 规格 / 存储。
// 引擎卡片 GET /engines、镜像版本 GET /engine-versions?runtime=、规格 GET /spec-presets、存储滑块。
// 集群/存储类/访问模式取默认（多集群时才显示集群选择）。
//
// 默认挂进共享宿主：秒级建好，规格 / 镜像版本 / 集群全部跟随宿主，所以这三块在
// 共享模式下不显示 —— 摆出来让用户选、后端却忽略掉，比不显示更糟。勾了「独占容器」
// 才是原来那条路。引擎不支持共享（非 qwenpaw）时强制独占，由后端的 shareable 驱动。
import { useEffect, useState } from 'react'
import { Icon } from '../icons'
import { api } from '@/lib/api'
import {
  DEFAULT_SPEC_PRESETS, STORAGE_ANCHORS, STORAGE_LABELS,
  type ClusterItem, type EngineItem, type EngineVersionItem, type SpecPreset, type WizardData,
} from './types'

const selectStyle = {
  width: '100%', height: 34, border: '1px solid var(--line-2)', borderRadius: 8,
  padding: '0 10px', fontSize: 12.5, color: 'var(--ink-900)', background: '#fff',
  fontFamily: 'var(--font-mono, monospace)', cursor: 'pointer', outline: 'none',
} as const

export function Step2Runtime({
  data,
  onChange,
}: {
  data: WizardData
  onChange: (patch: Partial<WizardData>) => void
}) {
  const [engines, setEngines] = useState<EngineItem[]>([])
  const [versions, setVersions] = useState<EngineVersionItem[]>([])
  const [specs, setSpecs] = useState<SpecPreset[]>(DEFAULT_SPEC_PRESETS)
  const [clusters, setClusters] = useState<ClusterItem[]>([])
  // 平台默认挂共享宿主还是独占。拿不到（老后端 / 接口异常）按 true —— 这个能力
  // 是本轮加的，取不到多半意味着后端还是老的，那边也不会 attach
  const [defaultAttach, setDefaultAttach] = useState(true)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  // 初始化：引擎 / 规格 / 集群 / 平台默认载体。
  useEffect(() => {
    let alive = true
    setLoading(true)
    setError('')
    Promise.all([
      api.get<EngineItem[]>('/engines').catch(() => ({ data: [] as EngineItem[] })),
      api.get<SpecPreset[]>('/spec-presets').catch(() => ({ data: [] as SpecPreset[] })),
      api.get<ClusterItem[]>('/clusters').catch(() => ({ data: [] as ClusterItem[] })),
      api.get<{ shared_host_default_attach?: boolean }>('/system/capabilities')
        .catch(() => ({ data: {} as { shared_host_default_attach?: boolean } })),
    ])
      .then(([e, s, c, caps]) => {
        if (!alive) return
        const engs = e.data || []
        const specList = (s.data && s.data.length > 0 ? s.data : DEFAULT_SPEC_PRESETS)
        const conn = (c.data || []).filter((x) => x.status === 'connected' || !x.status)
        setEngines(engs)
        setSpecs(specList)
        setClusters(conn)
        const attachByDefault = caps.data?.shared_host_default_attach ?? true
        setDefaultAttach(attachByDefault)
        // 默认值（仅在未选择时设置，避免覆盖用户已选）。
        const runtime = engs.find((x) => x.runtime_id === data.runtime) ? data.runtime : (engs[0]?.runtime_id || 'qwenpaw')
        const sp = specList.find((x) => x.key === data.specKey) || specList[0]
        onChange({
          runtime,
          clusterId: data.clusterId || conn[0]?.id || '',
          specKey: sp?.key || 'small',
          spec: sp || null,
          storageGi: data.spec ? data.storageGi : (sp?.storage ?? 20),
          // 平台默认独占时把这一位坐实：向导据此要求集群与镜像版本。默认共享则
          // 保持 null（不表态），提交时不带该字段，载体仍由后端的开关说了算
          ...(data.dedicated === null && !attachByDefault ? { dedicated: true } : {}),
        })
        setLoading(false)
      })
      .catch((err) => {
        if (!alive) return
        setError(err instanceof Error ? err.message : '加载失败')
        setLoading(false)
      })
    return () => { alive = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // 引擎切换 → 拉镜像版本，默认选 is_default。
  useEffect(() => {
    if (!data.runtime) return
    api
      .get<EngineVersionItem[]>(`/engine-versions?runtime=${encodeURIComponent(data.runtime)}`)
      .then(({ data: vs }) => {
        const list = vs || []
        setVersions(list)
        const has = list.find((v) => v.image_tag === data.imageVersion)
        if (!has) {
          const def = list.find((v) => v.is_default) || list[0]
          onChange({ imageVersion: def?.image_tag || '' })
        }
      })
      .catch(() => setVersions([]))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data.runtime])

  const selectSpec = (sp: SpecPreset) => onChange({ specKey: sp.key, spec: sp, storageGi: sp.storage ?? data.storageGi })

  const storageIdx = Math.max(0, STORAGE_ANCHORS.indexOf(data.storageGi))

  // 选中引擎能否共享。老后端不返回 shareable，此时按 qwenpaw 兜底，免得整页锁死在独占
  const curEngine = engines.find((e) => e.runtime_id === data.runtime)
  const shareable = curEngine ? (curEngine.shareable ?? curEngine.runtime_id === 'qwenpaw') : true
  // 用户没表态时按平台默认显示。引擎不支持共享就只能独占，与用户勾没勾无关
  const dedicated = !shareable || (data.dedicated ?? !defaultAttach)

  // 切到不支持共享的引擎时把选择顶成独占，免得 UI 显示独占、提交时却没带这个字段
  useEffect(() => {
    if (!shareable && data.dedicated !== true) onChange({ dedicated: true })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [shareable])

  if (loading) return <Hint text="加载中…" />
  if (error) return <Hint text={error} danger />

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 24 }}>
      {dedicated && clusters.length === 0 && (
        <div style={{ padding: '10px 13px', borderRadius: 9, background: 'var(--run-bg)', color: 'var(--run)', fontSize: 12.5 }}>
          当前没有可用集群，无法创建独占容器。请联系管理员在组织设置中接入集群。
        </div>
      )}

      {/* 承载方式 */}
      <Section icon="Server" title="承载方式">
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0,1fr))', gap: 12 }}>
          <CarrierCard
            on={!dedicated}
            disabled={!shareable}
            title="共享宿主"
            badge="秒级"
            desc="挂进平台的共享容器，和其他智能体各自独立工作区。创建立等可取，不额外占资源。"
            note={!shareable ? `${curEngine?.display_name || data.runtime} 一个容器只跑一个智能体，不支持共享` : undefined}
            onClick={() => shareable && onChange({ dedicated: false })}
          />
          <CarrierCard
            on={dedicated}
            title="独占容器"
            badge="分钟级"
            desc="单独起一个容器，资源、引擎版本、重启都只影响自己。要拉镜像、等启动。"
            onClick={() => onChange({ dedicated: true })}
          />
        </div>
      </Section>

      {/* 集群（多集群时）。共享模式跟随宿主所在集群 */}
      {dedicated && clusters.length > 1 && (
        <Section icon="Server" title="目标集群">
          <select value={data.clusterId} onChange={(e) => onChange({ clusterId: e.target.value })} style={{ ...selectStyle, height: 38, fontFamily: 'var(--font-sans)', fontSize: 13.5 }}>
            {clusters.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </select>
        </Section>
      )}

      {/* 工作引擎 */}
      <Section icon="Server" title="工作引擎">
        <div style={{ display: 'grid', gridTemplateColumns: engines.length >= 3 ? 'repeat(3, minmax(0,1fr))' : `repeat(${Math.max(1, engines.length)}, minmax(0,1fr))`, gap: 12, alignItems: 'start' }}>
          {engines.map((eng) => {
            const on = data.runtime === eng.runtime_id
            return (
              <div
                key={eng.runtime_id}
                onClick={() => eng.available && onChange({ runtime: eng.runtime_id })}
                style={{
                  position: 'relative', padding: 14, borderRadius: 13, border: '1px solid',
                  borderColor: on ? 'var(--accent)' : 'var(--line-2)',
                  background: on ? 'var(--ok-bg)' : '#fff',
                  cursor: eng.available ? 'pointer' : 'not-allowed', opacity: eng.available ? 1 : 0.6,
                }}
              >
                {on && <Icon.Check size={16} style={{ position: 'absolute', top: 10, right: 10, color: 'var(--accent)' }} />}
                <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                  <span style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-900)' }}>{eng.display_name}</span>
                  {eng.display_tags?.map((t) => (
                    <span key={t} style={{ fontSize: 10, padding: '1px 5px', borderRadius: 4, background: 'var(--hover)', color: 'var(--ink-600)' }}>{t}</span>
                  ))}
                  {!eng.available && <span style={{ fontSize: 10, padding: '1px 5px', borderRadius: 4, background: 'var(--hover)', color: 'var(--ink-400)' }}>开发中</span>}
                </div>
                <div style={{ fontSize: 11.5, color: 'var(--ink-500)', lineHeight: 1.5, marginTop: 6 }}>{eng.display_description}</div>
                <div style={{ fontSize: 10, color: 'var(--ink-400)', marginTop: 7 }}>Powered by {eng.display_powered_by}</div>

                {on && (
                  <div style={{ borderTop: '1px solid var(--line-2)', marginTop: 11, paddingTop: 11 }} onClick={(e) => e.stopPropagation()}>
                    <div style={{ fontSize: 11.5, fontWeight: 600, color: 'var(--ink-500)', marginBottom: 6 }}>镜像版本</div>
                    {!dedicated ? (
                      // 同一个容器里的所有智能体共用一份镜像，版本不可能逐个不同
                      <div style={{ fontSize: 11.5, color: 'var(--ink-400)' }}>跟随共享宿主</div>
                    ) : versions.length > 0 ? (
                      <select value={data.imageVersion} onChange={(e) => onChange({ imageVersion: e.target.value })} style={selectStyle}>
                        {versions.map((v) => (
                          <option key={v.id} value={v.image_tag}>{v.image_tag}{v.is_default ? '（默认）' : ''}</option>
                        ))}
                      </select>
                    ) : (
                      <div style={{ fontSize: 11.5, color: 'var(--ink-400)' }}>暂无可用镜像版本</div>
                    )}
                  </div>
                )}
              </div>
            )
          })}
        </div>
      </Section>

      {/* 规格。共享模式下资源由宿主统一提供，per-agent 规格不是有意义的概念 */}
      {dedicated && (
      <Section icon="Sliders" title="选择规格">
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, minmax(0,1fr))', gap: 12 }}>
          {specs.map((sp) => {
            const on = data.specKey === sp.key
            return (
              <div
                key={sp.key}
                onClick={() => selectSpec(sp)}
                style={{
                  padding: 14, borderRadius: 13, border: '1px solid',
                  borderColor: on ? 'var(--accent)' : 'var(--line-2)',
                  background: on ? 'var(--ok-bg)' : '#fff', cursor: 'pointer',
                }}
              >
                <div style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-900)' }}>{sp.label || sp.key}</div>
                <div style={{ fontSize: 11.5, color: 'var(--ink-500)', lineHeight: 1.5, marginTop: 3 }}>{sp.desc}</div>
                <div style={{ display: 'flex', gap: 12, marginTop: 8, fontSize: 11.5, color: 'var(--ink-400)' }}>
                  <span>{sp.cpu} 核</span>
                  <span>{sp.memory} GB</span>
                </div>
              </div>
            )
          })}
        </div>
      </Section>
      )}

      {/* 存储空间。共享模式下工作区是宿主磁盘上的一个目录，没有独立配额 */}
      {dedicated && (
      <Section icon="Server" title="存储空间" right={<span style={{ fontSize: 12.5, color: 'var(--ink-500)' }}>当前：<b style={{ color: 'var(--ink-900)' }}>{data.storageGi}Gi</b></span>}>
        <input
          type="range" min={0} max={STORAGE_ANCHORS.length - 1} step={1} value={storageIdx}
          onChange={(e) => onChange({ storageGi: STORAGE_ANCHORS[Number(e.target.value)] ?? 20 })}
          style={{ width: '100%', accentColor: 'var(--accent)', cursor: 'pointer' }}
        />
        <div style={{ position: 'relative', height: 18, marginTop: 2 }}>
          {STORAGE_LABELS.map((label, i) => (
            <span
              key={label}
              onClick={() => onChange({ storageGi: label })}
              style={{
                position: 'absolute', cursor: 'pointer', fontSize: 11,
                color: data.storageGi === label ? 'var(--accent)' : 'var(--ink-400)',
                fontWeight: data.storageGi === label ? 600 : 400,
                left: `${(STORAGE_ANCHORS.indexOf(label) / (STORAGE_ANCHORS.length - 1)) * 100}%`,
                transform: i === 0 ? 'none' : i === STORAGE_LABELS.length - 1 ? 'translateX(-100%)' : 'translateX(-50%)',
              }}
            >
              {label}Gi
            </span>
          ))}
        </div>
      </Section>
      )}
    </div>
  )
}

function CarrierCard({
  on, disabled, title, badge, desc, note, onClick,
}: {
  on: boolean; disabled?: boolean; title: string; badge: string
  desc: string; note?: string; onClick: () => void
}) {
  return (
    <div
      onClick={onClick}
      style={{
        position: 'relative', padding: 14, borderRadius: 13, border: '1px solid',
        borderColor: on ? 'var(--accent)' : 'var(--line-2)',
        background: on ? 'var(--ok-bg)' : '#fff',
        cursor: disabled ? 'not-allowed' : 'pointer', opacity: disabled ? 0.6 : 1,
      }}
    >
      {on && <Icon.Check size={16} style={{ position: 'absolute', top: 10, right: 10, color: 'var(--accent)' }} />}
      <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
        <span style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-900)' }}>{title}</span>
        <span style={{ fontSize: 10, padding: '1px 5px', borderRadius: 4, background: 'var(--hover)', color: 'var(--ink-600)' }}>{badge}</span>
      </div>
      <div style={{ fontSize: 11.5, color: 'var(--ink-500)', lineHeight: 1.5, marginTop: 6 }}>{desc}</div>
      {note && <div style={{ fontSize: 11, color: 'var(--ink-400)', marginTop: 7 }}>{note}</div>}
    </div>
  )
}

function Section({ icon, title, right, children }: { icon: 'Server' | 'Sliders'; title: string; right?: React.ReactNode; children: React.ReactNode }) {
  const G = Icon[icon]
  return (
    <div>
      <div style={{ display: 'flex', alignItems: 'center', gap: 7, marginBottom: 11 }}>
        <G size={15} style={{ color: 'var(--ink-500)' }} />
        <span style={{ flex: 1, fontSize: 13.5, fontWeight: 600, color: 'var(--ink-800)' }}>{title}</span>
        {right}
      </div>
      {children}
    </div>
  )
}

function Hint({ text, danger }: { text: string; danger?: boolean }) {
  return <div style={{ padding: '50px 8px', textAlign: 'center', fontSize: 13, color: danger ? 'var(--danger)' : 'var(--ink-400)' }}>{text}</div>
}
