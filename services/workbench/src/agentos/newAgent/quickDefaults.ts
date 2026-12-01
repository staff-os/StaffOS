// quickDefaults.ts — 快速模式的默认值解析。
// 快速模式把向导压到「选模板 → 基础信息」两步，被跳过的两项按以下规则取值：
//   集群     —— 第一个已连接的集群，与 Step2Runtime 的默认逻辑同源
//   镜像版本 —— 跟模板走：模板 preferred runtime 下 is_default 的发布版本
// 模型不在此列：所有创建路径都不下发 llm_configs，一律由后端按组织级配置补齐
// （llm_config_service._resolve_effective_llm_configs）。这里只把组织侧配了哪些
// 供应商回显给用户，一个都没有时给出警示。
import { useEffect, useState } from 'react'
import { api } from '@/lib/api'
import { PROVIDER_LABELS } from './llmProviders'
import {
  DEFAULT_SPEC_PRESETS,
  type ClusterItem, type EngineVersionItem, type SpecPreset, type WizardData,
} from './types'

export interface QuickDefaults {
  status: 'idle' | 'loading' | 'ready' | 'error'
  /** status='error' 时的缺失原因，可直接展示给用户 */
  error: string
  clusterName: string
  imageVersion: string
  spec: SpecPreset | null
  /** 组织默认模型的说明；组织没配模型时是一句提醒（不阻断创建） */
  modelHint: string
  modelMissing: boolean
  /**
   * 会不会挂进共享宿主。快速模式没有「工作引擎」步，用户无从选载体，一律走平台
   * 默认。为 true 时集群 / 镜像版本 / 规格三项都跟随宿主，展示它们只会误导。
   */
  sharedHost: boolean
}

const IDLE: QuickDefaults = {
  status: 'idle', error: '', clusterName: '', imageVersion: '', spec: null,
  modelHint: '', modelMissing: false, sharedHost: false,
}

/** 查平台已启用的供应商；查不到（未登录/接口异常）返回 null，表示不做判断。 */
async function fetchOrgProviders(): Promise<string[] | null> {
  try {
    const { data: list } = await api.get<{ provider: string }[]>(
      '/model-providers/available',
    )
    return (list || []).map((p) => p.provider)
  } catch {
    return null
  }
}

export function useQuickDefaults(
  enabled: boolean,
  data: WizardData,
  onChange: (patch: Partial<WizardData>) => void,
): QuickDefaults {
  const [state, setState] = useState<QuickDefaults>(IDLE)
  const { templateId, runtime, specKey } = data

  useEffect(() => {
    if (!enabled || !runtime) {
      setState(IDLE)
      return
    }
    let alive = true
    setState({ ...IDLE, status: 'loading' })
    Promise.all([
      api.get<ClusterItem[]>('/clusters').catch(() => ({ data: [] as ClusterItem[] })),
      api.get<SpecPreset[]>('/spec-presets').catch(() => ({ data: [] as SpecPreset[] })),
      api
        .get<EngineVersionItem[]>(`/engine-versions?runtime=${encodeURIComponent(runtime)}`)
        .catch(() => ({ data: [] as EngineVersionItem[] })),
      fetchOrgProviders(),
      api.get<{ shared_host_default_attach?: boolean }>('/system/capabilities')
        .catch(() => ({ data: {} as { shared_host_default_attach?: boolean } })),
    ]).then(([c, s, v, providers, caps]) => {
      if (!alive) return
      const cluster = (c.data || []).find((x) => x.status === 'connected' || !x.status)
      const specList = s.data && s.data.length > 0 ? s.data : DEFAULT_SPEC_PRESETS
      const spec = specList.find((x) => x.key === specKey) || specList[0] || null
      const versions = v.data || []
      const version = versions.find((x) => x.is_default) || versions[0]
      // 快速模式恒走平台默认载体：用户看不到「工作引擎」步，没机会选独占
      const sharedHost = caps.data?.shared_host_default_attach ?? false

      // 共享宿主模式下这三项都跟着宿主走，缺了也建得出来 —— 再拿它们拦着，
      // 等于让一个根本不需要集群的创建流程卡在「没有已连接的集群」上
      const missing: string[] = []
      if (!cluster) missing.push('没有已连接的集群')
      if (!version) missing.push(`工作引擎 ${runtime} 没有可用的镜像版本`)
      if (!spec) missing.push('没有可用的资源规格')
      if (!sharedHost && (!cluster || !version || !spec)) {
        setState({ ...IDLE, status: 'error', error: `${missing.join('；')}，请改用自定义配置` })
        return
      }

      onChange({
        clusterId: cluster?.id ?? '',
        imageVersion: version?.image_tag ?? '',
        specKey: spec?.key ?? '',
        spec,
        storageGi: spec?.storage ?? 20,
        kbIds: [],
      })
      const modelMissing = providers !== null && providers.length === 0
      setState({
        status: 'ready',
        error: '',
        sharedHost,
        clusterName: cluster?.name ?? '',
        imageVersion: version?.image_tag ?? '',
        spec,
        modelHint: providers === null
          ? '组织默认'
          : modelMissing
            ? '组织尚未配置大模型，请管理员到管理端「模型」配置'
            : `组织默认（${providers.map((p) => PROVIDER_LABELS[p] || p).join('、')}）`,
        modelMissing,
      })
    })
    return () => {
      alive = false
    }
    // onChange 每次渲染都是新引用，放进依赖会死循环；模板/引擎/规格变了才需要重算。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [enabled, templateId, runtime, specKey])

  return state
}
