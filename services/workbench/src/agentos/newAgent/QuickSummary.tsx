// QuickSummary.tsx — 快速模式下，把被跳过的三项默认值摊开给用户看。
// 默认值本身由 useQuickDefaults 解析，这里只负责展示与「改用自定义配置」的出口。
import { Icon } from '../icons'
import { Btn } from '../primitives'
import type { QuickDefaults } from './quickDefaults'

export function QuickSummary({
  quick,
  onSwitchToFull,
}: {
  quick: QuickDefaults
  onSwitchToFull: () => void
}) {
  if (quick.status === 'idle') return null

  return (
    <div style={{ border: '1px solid var(--line-2)', borderRadius: 12, padding: '13px 15px', display: 'flex', flexDirection: 'column', gap: 10 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 7 }}>
        <Icon.Bolt size={14} style={{ color: 'var(--accent)' }} />
        <span style={{ fontSize: 13, fontWeight: 600, color: 'var(--ink-900)' }}>快速创建</span>
        <div style={{ flex: 1 }} />
        <Btn variant="ghost" size="sm" onClick={onSwitchToFull}>改用自定义配置</Btn>
      </div>

      {quick.status === 'loading' && (
        <div style={{ fontSize: 12.5, color: 'var(--ink-400)' }}>正在读取默认配置…</div>
      )}

      {quick.status === 'error' && (
        <div style={{ fontSize: 12.5, color: 'var(--danger)', lineHeight: 1.6 }}>{quick.error}</div>
      )}

      {quick.status === 'ready' && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
          {quick.sharedHost ? (
            // 挂共享宿主时集群 / 镜像版本 / 规格全部跟随宿主，摆出来就是误导
            <Row label="承载方式" value="共享宿主 · 创建立等可取" />
          ) : (
            <>
              <Row label="集群" value={quick.clusterName} />
              <Row label="镜像版本" value={quick.imageVersion} />
              <Row label="资源规格" value={quick.spec ? `${quick.spec.label} · ${quick.spec.cpu}C${quick.spec.memory}G · ${quick.spec.storage}Gi` : ''} />
            </>
          )}
          <Row label="大模型" value={quick.modelHint} warn={quick.modelMissing} />
          <div style={{ fontSize: 11.5, color: 'var(--ink-400)', marginTop: 2, lineHeight: 1.6 }}>
            角色设定、技能与 MCP 按模板下发，创建后可在智能体设置里逐项调整。
          </div>
        </div>
      )}
    </div>
  )
}

function Row({ label, value, warn }: { label: string; value: string; warn?: boolean }) {
  return (
    <div style={{ display: 'flex', alignItems: 'baseline', gap: 10, fontSize: 12.5 }}>
      <span style={{ width: 60, flex: 'none', color: 'var(--ink-400)' }}>{label}</span>
      <span style={{ flex: 1, minWidth: 0, color: warn ? 'var(--run)' : 'var(--ink-800)', wordBreak: 'break-all' }}>{value}</span>
    </div>
  )
}
