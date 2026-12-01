// providerIcons.tsx — 供应商品牌图标。渲染为「品牌色淡底圆角方块 + 品牌标」。
// lucide 不收录品牌 logo，这里内联 SVG（无外部请求、无 emoji）。
// openai / anthropic / gemini 用官方标形；其余为按品牌视觉语言绘制的简化几何标识，
// 非官方 logo —— 拿到官方 SVG 后直接替换对应分支的 path 即可。
import type { ReactNode } from 'react'
import { PROVIDER_BRAND } from './llmProviders'

/** #RRGGBB → rgba(...)，用于品牌色淡底。 */
function tint(hex: string, alpha: number): string {
  const h = hex.replace('#', '')
  const r = parseInt(h.slice(0, 2), 16)
  const g = parseInt(h.slice(2, 4), 16)
  const b = parseInt(h.slice(4, 6), 16)
  return `rgba(${r}, ${g}, ${b}, ${alpha})`
}

function mark(provider: string, color: string): ReactNode {
  const fill = { fill: color } as const
  const stroke = { fill: 'none', stroke: color, strokeWidth: 1.9, strokeLinecap: 'round', strokeLinejoin: 'round' } as const

  switch (provider) {
    case 'openai':
      return (
        <path
          {...fill}
          d="M22.282 9.821a5.985 5.985 0 0 0-.516-4.911 6.046 6.046 0 0 0-6.51-2.9A6.065 6.065 0 0 0 4.981 4.182a5.985 5.985 0 0 0-3.998 2.9 6.046 6.046 0 0 0 .743 7.097 5.98 5.98 0 0 0 .51 4.91 6.051 6.051 0 0 0 6.515 2.9A5.985 5.985 0 0 0 13.26 24a6.056 6.056 0 0 0 5.772-4.206 5.99 5.99 0 0 0 3.998-2.9 6.056 6.056 0 0 0-.748-7.073Zm-9.022 12.608a4.476 4.476 0 0 1-2.876-1.04l.142-.08 4.778-2.759a.795.795 0 0 0 .393-.681v-6.737l2.02 1.169a.071.071 0 0 1 .038.052v5.582a4.504 4.504 0 0 1-4.495 4.494Zm-9.66-4.125a4.471 4.471 0 0 1-.535-3.014l.142.085 4.783 2.758a.771.771 0 0 0 .78 0l5.843-3.368v2.332a.08.08 0 0 1-.033.062L9.74 19.95a4.499 4.499 0 0 1-6.14-1.646ZM2.34 7.896a4.485 4.485 0 0 1 2.366-1.973V11.6a.766.766 0 0 0 .388.677l5.814 3.354-2.02 1.168a.076.076 0 0 1-.071 0l-4.83-2.786A4.504 4.504 0 0 1 2.34 7.872Zm16.597 3.856-5.833-3.388L15.12 7.2a.076.076 0 0 1 .071 0l4.83 2.791a4.494 4.494 0 0 1-.676 8.105v-5.678a.79.79 0 0 0-.407-.667Zm2.01-3.023-.141-.085-4.774-2.782a.776.776 0 0 0-.785 0L9.41 9.23V6.897a.066.066 0 0 1 .028-.061l4.83-2.787a4.499 4.499 0 0 1 6.68 4.66ZM8.307 12.863l-2.02-1.164a.08.08 0 0 1-.038-.057V6.074a4.499 4.499 0 0 1 7.376-3.454l-.142.08-4.778 2.76a.795.795 0 0 0-.393.68Zm1.097-2.365 2.602-1.5 2.607 1.5v3l-2.597 1.5-2.607-1.5Z"
        />
      )
    case 'anthropic':
      return (
        <path
          {...fill}
          d="M17.304 3.541h-3.672l6.696 16.918H24Zm-10.608 0L0 20.459h3.744l1.37-3.553h7.005l1.369 3.553h3.744L10.536 3.541Zm-.372 10.223 2.292-5.946 2.291 5.946Z"
        />
      )
    case 'gemini':
      return (
        <path
          {...fill}
          d="M12 24A14.304 14.304 0 0 0 0 12 14.304 14.304 0 0 0 12 0a14.305 14.305 0 0 0 12 12 14.305 14.305 0 0 0-12 12"
        />
      )
    case 'openrouter':
      // 简化：一进两出的分流路径，呼应「聚合转发」。
      return (
        <g {...stroke}>
          <path d="M2.5 12h5l3.5-4h4" />
          <path d="M2.5 12h5l3.5 4h4" />
          <circle cx="18.5" cy="8" r="2.6" />
          <circle cx="18.5" cy="16" r="2.6" />
        </g>
      )
    case 'deepseek':
      // 简化：鲸鱼剪影。
      return (
        <g>
          <path
            {...fill}
            d="M2.6 13.4c3.6.2 5.6-1.4 7.7-3.4 2.2-2.1 4.7-3.2 7.9-2.2.4.1.6.5.5.9-1.3 5.4-5.6 9.3-10.6 9.3-3.1 0-5.2-1.4-5.9-3.6a.72.72 0 0 1 .4-1Z"
          />
          <circle cx="15.6" cy="10.2" r="1" fill="#fff" />
          <path {...stroke} strokeWidth="1.7" d="M18.6 6.6c.9-1 1.9-1.7 3-2.1" />
        </g>
      )
    case 'minimax-openai':
    case 'minimax-anthropic':
      // 简化：等宽声波条，表示 MiniMax 的语音能力。
      return (
        <g {...fill}>
          <rect x="3" y="9.5" width="2.4" height="5" rx="1.2" />
          <rect x="7.6" y="5.5" width="2.4" height="13" rx="1.2" />
          <rect x="12.2" y="8" width="2.4" height="8" rx="1.2" />
          <rect x="16.8" y="3.5" width="2.4" height="17" rx="1.2" />
        </g>
      )
    case 'aliyun-bailian':
      // 简化：云 + 星芒，呼应百炼「云上模型服务」。
      return (
        <g>
          <path
            {...fill}
            d="M6.6 18.5h9.6a4 4 0 0 0 .5-7.97 5.6 5.6 0 0 0-10.6-1.2 4.6 4.6 0 0 0 .5 9.17Z"
          />
          <path {...fill} d="M18.8 2.2l.86 2.14 2.14.86-2.14.86-.86 2.14-.86-2.14L15.8 5.2l2.14-.86Z" />
        </g>
      )
    case 'codex':
      // 简化：终端提示符。
      return (
        <g {...stroke}>
          <rect x="2.6" y="4.2" width="18.8" height="15.6" rx="3.2" />
          <path d="M7.4 10.2 9.8 12.4l-2.4 2.2" />
          <path d="M12.8 15h4" />
        </g>
      )
    default:
      return null
  }
}

export function ProviderIcon({
  provider,
  size = 30,
}: {
  provider: string
  size?: number
}) {
  const brand = PROVIDER_BRAND[provider]
  const color = brand?.color ?? 'var(--ink-500)'
  const glyph = mark(provider, color)

  return (
    <span
      style={{
        width: size,
        height: size,
        flex: 'none',
        borderRadius: Math.round(size * 0.28),
        background: brand ? tint(brand.color, 0.1) : 'var(--hover)',
        display: 'inline-flex',
        alignItems: 'center',
        justifyContent: 'center',
      }}
    >
      {glyph ? (
        <svg viewBox="0 0 24 24" width={Math.round(size * 0.6)} height={Math.round(size * 0.6)} aria-hidden>
          {glyph}
        </svg>
      ) : (
        // 自定义供应商没有品牌可依，退回首字母。
        <span style={{ fontSize: Math.round(size * 0.42), fontWeight: 600, color: 'var(--ink-500)' }}>
          {(provider[0] || '?').toUpperCase()}
        </span>
      )}
    </span>
  )
}
