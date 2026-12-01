// icons.tsx — line icon set, 24x24, currentColor, stroke 1.6
// 忠实移植自 handoff 的 icons.jsx。
import type { CSSProperties, ReactElement, ReactNode } from 'react'

export interface IcoProps {
  size?: number
  sw?: number
  fill?: string
  style?: CSSProperties
}

interface IcoBaseProps extends IcoProps {
  d?: string
  children?: ReactNode
}

const Ico = ({ d, size = 18, sw = 1.6, fill = 'none', children, style }: IcoBaseProps) => (
  <svg
    width={size}
    height={size}
    viewBox="0 0 24 24"
    fill={fill}
    stroke="currentColor"
    strokeWidth={sw}
    strokeLinecap="round"
    strokeLinejoin="round"
    style={style}
  >
    {d ? <path d={d} /> : children}
  </svg>
)

export const Icon = {
  Plus: (p: IcoProps) => (
    <Ico {...p}>
      <path d="M12 5v14M5 12h14" />
    </Ico>
  ),
  Restart: (p: IcoProps) => (
    <Ico {...p}>
      <path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8" />
      <path d="M3 3v5h5" />
    </Ico>
  ),
  NewMsg: (p: IcoProps) => (
    <Ico {...p}>
      <path d="M4 5.5A1.5 1.5 0 0 1 5.5 4h13A1.5 1.5 0 0 1 20 5.5v9A1.5 1.5 0 0 1 18.5 16H9l-4 3.5V16H5.5A1.5 1.5 0 0 1 4 14.5z" />
      <path d="M12 7v6M9 10h6" />
    </Ico>
  ),
  Agent: (p: IcoProps) => (
    <Ico {...p}>
      <rect x="5" y="8" width="14" height="11" rx="2.5" />
      <path d="M12 8V4.5M9 4h6" />
      <circle cx="9.5" cy="13" r="1.1" fill="currentColor" stroke="none" />
      <circle cx="14.5" cy="13" r="1.1" fill="currentColor" stroke="none" />
      <path d="M3.5 12v2M20.5 12v2" />
    </Ico>
  ),
  Skill: (p: IcoProps) => (
    <Ico {...p}>
      <path d="M5 7.5 9.5 4l4.5 2.6" />
      <rect x="4" y="9" width="16" height="11" rx="2.2" />
      <path d="M9 13.5 11 15l-2 1.5M13.5 16.5H16" />
    </Ico>
  ),
  Channel: (p: IcoProps) => (
    <Ico {...p}>
      <circle cx="6" cy="6" r="2.4" />
      <circle cx="18" cy="6" r="2.4" />
      <circle cx="12" cy="18" r="2.4" />
      <path d="M7.6 7.7 11 15.7M16.4 7.7 13 15.7M8 6h8" />
    </Ico>
  ),
  Search: (p: IcoProps) => (
    <Ico {...p}>
      <circle cx="11" cy="11" r="6.5" />
      <path d="m20 20-3.6-3.6" />
    </Ico>
  ),
  Chevron: (p: IcoProps) => (
    <Ico {...p}>
      <path d="m6 9 6 6 6-6" />
    </Ico>
  ),
  ChevronR: (p: IcoProps) => (
    <Ico {...p}>
      <path d="m9 6 6 6-6 6" />
    </Ico>
  ),
  ArrowUpR: (p: IcoProps) => (
    <Ico {...p}>
      <path d="M7 17 17 7M7 7h10v10" />
    </Ico>
  ),
  Switch: (p: IcoProps) => (
    <Ico {...p}>
      <path d="M4 8h13l-3-3M20 16H7l3 3" />
    </Ico>
  ),
  Sidebar: (p: IcoProps) => (
    <Ico {...p}>
      <rect x="3.5" y="4.5" width="17" height="15" rx="2.2" />
      <path d="M14.5 4.5v15" />
    </Ico>
  ),
  UserPlus: (p: IcoProps) => (
    <Ico {...p}>
      <circle cx="9.5" cy="8" r="3.2" />
      <path d="M4 19c0-3 2.5-5 5.5-5s5.5 2 5.5 5" />
      <path d="M18.5 8v6M15.5 11h6" />
    </Ico>
  ),
  User: (p: IcoProps) => (
    <Ico {...p}>
      <circle cx="12" cy="8" r="3.4" />
      <path d="M5 19.5c0-3.6 3-6 7-6s7 2.4 7 6" />
    </Ico>
  ),
  Attach: (p: IcoProps) => (
    <Ico {...p}>
      <path d="M20 11.5 12 19a4.5 4.5 0 0 1-6.4-6.4l8.2-8.2a3 3 0 0 1 4.3 4.3l-8.1 8.1a1.5 1.5 0 0 1-2.2-2.1l7.4-7.4" />
    </Ico>
  ),
  Plugin: (p: IcoProps) => (
    <Ico {...p}>
      <path d="M9 4v3M15 4v3M8 7h8a1 1 0 0 1 1 1v4a5 5 0 0 1-10 0V8a1 1 0 0 1 1-1ZM12 17v3" />
    </Ico>
  ),
  Shield: (p: IcoProps) => (
    <Ico {...p}>
      <path d="M12 3.5 19 6v5c0 4.3-2.9 7.6-7 9-4.1-1.4-7-4.7-7-9V6z" />
      <path d="m9.2 11.8 1.9 1.9 3.7-3.8" />
    </Ico>
  ),
  Send: (p: IcoProps) => (
    <Ico {...p}>
      <path d="M12 19V6M6 11l6-6 6 6" />
    </Ico>
  ),
  Help: (p: IcoProps) => (
    <Ico {...p}>
      <circle cx="12" cy="12" r="9" />
      <path d="M9.6 9.5a2.5 2.5 0 0 1 4.7 1.1c0 1.7-2.3 2-2.3 3.4" />
      <path d="M12 17.5h.01" />
    </Ico>
  ),
  Model: (p: IcoProps) => (
    <Ico {...p}>
      <path d="M12 3 20 7.5v9L12 21 4 16.5v-9z" />
      <path d="M12 12 20 7.5M12 12v9M12 12 4 7.5" />
    </Ico>
  ),
  Copy: (p: IcoProps) => (
    <Ico {...p}>
      <rect x="8.5" y="8.5" width="11" height="11" rx="2.2" />
      <path d="M5 15.5H4.5A1.5 1.5 0 0 1 3 14V5A1.5 1.5 0 0 1 4.5 3.5H13A1.5 1.5 0 0 1 14.5 5v.5" />
    </Ico>
  ),
  ThumbUp: (p: IcoProps) => (
    <Ico {...p}>
      <path d="M7 10v9H4.5A1.5 1.5 0 0 1 3 17.5V11.5A1.5 1.5 0 0 1 4.5 10ZM7 10l4-6a2 2 0 0 1 2 2v3h5a2 2 0 0 1 2 2.3l-1.2 6A2 2 0 0 1 16.8 19H7" />
    </Ico>
  ),
  ThumbDn: (p: IcoProps) => (
    <Ico {...p} style={{ transform: 'rotate(180deg)' }}>
      <path d="M7 10v9H4.5A1.5 1.5 0 0 1 3 17.5V11.5A1.5 1.5 0 0 1 4.5 10ZM7 10l4-6a2 2 0 0 1 2 2v3h5a2 2 0 0 1 2 2.3l-1.2 6A2 2 0 0 1 16.8 19H7" />
    </Ico>
  ),
  Close: (p: IcoProps) => (
    <Ico {...p}>
      <path d="m6 6 12 12M18 6 6 18" />
    </Ico>
  ),
  Dots: (p: IcoProps) => (
    <Ico {...p}>
      <circle cx="5" cy="12" r="1.3" fill="currentColor" stroke="none" />
      <circle cx="12" cy="12" r="1.3" fill="currentColor" stroke="none" />
      <circle cx="19" cy="12" r="1.3" fill="currentColor" stroke="none" />
    </Ico>
  ),
  Headset: (p: IcoProps) => (
    <Ico {...p}>
      <path d="M5 13v-1a7 7 0 0 1 14 0v1" />
      <rect x="3.5" y="13" width="3.5" height="6" rx="1.5" />
      <rect x="17" y="13" width="3.5" height="6" rx="1.5" />
      <path d="M19 19a4 4 0 0 1-4 3.5h-2" />
    </Ico>
  ),
  Task: (p: IcoProps) => (
    <Ico {...p}>
      <rect x="4" y="4" width="16" height="16" rx="2.5" />
      <path d="m8 12 2.5 2.5L16 9" />
    </Ico>
  ),
  Doc: (p: IcoProps) => (
    <Ico {...p}>
      <path d="M6 3.5h7L18.5 9v11A1.5 1.5 0 0 1 17 21.5H6A1.5 1.5 0 0 1 4.5 20V5A1.5 1.5 0 0 1 6 3.5Z" />
      <path d="M13 3.5V9h5.5M8 13h7M8 16.5h5" />
    </Ico>
  ),
  File: (p: IcoProps) => (
    <Ico {...p}>
      <path d="M6 3.5h7L18.5 9v11A1.5 1.5 0 0 1 17 21.5H6A1.5 1.5 0 0 1 4.5 20V5A1.5 1.5 0 0 1 6 3.5Z" />
      <path d="M13 3.5V9h5.5" />
    </Ico>
  ),
  Image: (p: IcoProps) => (
    <Ico {...p}>
      <rect x="4" y="5" width="16" height="14" rx="2.2" />
      <circle cx="9" cy="10" r="1.6" />
      <path d="m5 17 4.5-4 3 2.6L16 11l3 3.4" />
    </Ico>
  ),
  Download: (p: IcoProps) => (
    <Ico {...p}>
      <path d="M12 4v10m0 0 4-4m-4 4-4-4M5 19h14" />
    </Ico>
  ),
  Code: (p: IcoProps) => (
    <Ico {...p}>
      <path d="m9 8-4 4 4 4m6-8 4 4-4 4M13 6l-2 12" />
    </Ico>
  ),
  Server: (p: IcoProps) => (
    <Ico {...p}>
      <rect x="4" y="4" width="16" height="6.5" rx="1.8" />
      <rect x="4" y="13.5" width="16" height="6.5" rx="1.8" />
      <circle cx="8" cy="7.25" r="1" fill="currentColor" stroke="none" />
      <circle cx="8" cy="16.75" r="1" fill="currentColor" stroke="none" />
    </Ico>
  ),
  Globe: (p: IcoProps) => (
    <Ico {...p}>
      <circle cx="12" cy="12" r="8.5" />
      <path d="M3.5 12h17M12 3.5c2.5 2.4 2.5 14.6 0 17M12 3.5c-2.5 2.4-2.5 14.6 0 17" />
    </Ico>
  ),
  Mail: (p: IcoProps) => (
    <Ico {...p}>
      <rect x="3.5" y="5.5" width="17" height="13" rx="2.2" />
      <path d="m4.5 7 7.5 5.5L19.5 7" />
    </Ico>
  ),
  Folder: (p: IcoProps) => (
    <Ico {...p}>
      <path d="M4 6.5A1.5 1.5 0 0 1 5.5 5h3.4a1.5 1.5 0 0 1 1.06.44L11.5 7h7A1.5 1.5 0 0 1 20 8.5v9A1.5 1.5 0 0 1 18.5 19h-13A1.5 1.5 0 0 1 4 17.5z" />
    </Ico>
  ),
  Edit: (p: IcoProps) => (
    <Ico {...p}>
      <path d="M4 20h4l10-10a2 2 0 0 0-2.8-2.8L5 17.2z M13.5 6.5 17.5 10.5" />
    </Ico>
  ),
  Bolt: (p: IcoProps) => (
    <Ico {...p}>
      <path d="M13 3 5 13h5l-1 8 8-10h-5z" />
    </Ico>
  ),
  Terminal: (p: IcoProps) => (
    <Ico {...p}>
      <rect x="3.5" y="5" width="17" height="14" rx="2.2" />
      <path d="m7 10 3 2.5L7 15M12.5 15h4" />
    </Ico>
  ),
  Team: (p: IcoProps) => (
    <Ico {...p}>
      <circle cx="8.5" cy="9" r="2.6" />
      <circle cx="16" cy="9.5" r="2.2" />
      <path d="M3.5 18c0-2.6 2.2-4.5 5-4.5s5 1.9 5 4.5M14 13.8c2.4.1 4.5 1.7 4.5 4.2" />
    </Ico>
  ),
  Sparkle: (p: IcoProps) => (
    <Ico {...p}>
      <path d="M12 4c.4 2.9 1.8 4.3 4.7 4.7-2.9.4-4.3 1.8-4.7 4.7-.4-2.9-1.8-4.3-4.7-4.7C10.2 8.3 11.6 6.9 12 4Z" />
      <path d="M18 14c.2 1.4.9 2.1 2.3 2.3-1.4.2-2.1.9-2.3 2.3-.2-1.4-.9-2.1-2.3-2.3 1.4-.2 2.1-.9 2.3-2.3Z" />
    </Ico>
  ),
  Clock: (p: IcoProps) => (
    <Ico {...p}>
      <circle cx="12" cy="12" r="8" />
      <path d="M12 7.5V12l3 2" />
    </Ico>
  ),
  Check: (p: IcoProps) => (
    <Ico {...p}>
      <path d="m5 12.5 4.5 4.5L19 7" />
    </Ico>
  ),
  Stop: (p: IcoProps) => (
    <Ico {...p}>
      <rect x="6" y="6" width="12" height="12" rx="2.5" fill="currentColor" stroke="none" />
    </Ico>
  ),
  Pin: (p: IcoProps) => (
    <Ico {...p}>
      <path d="M9 3.5h6l-1 5.5 3 3v1.5H7V12l3-3z" />
      <path d="M12 13.5V20" />
    </Ico>
  ),
  Trash: (p: IcoProps) => (
    <Ico {...p}>
      <path d="M4 6.5h16M9 6.5V5a1.5 1.5 0 0 1 1.5-1.5h3A1.5 1.5 0 0 1 15 5v1.5" />
      <path d="M6.5 6.5 7.5 19a1.5 1.5 0 0 0 1.5 1.4h6a1.5 1.5 0 0 0 1.5-1.4l1-12.5" />
      <path d="M10 10v6M14 10v6" />
    </Ico>
  ),
  Sliders: (p: IcoProps) => (
    <Ico {...p}>
      <path d="M5 6h9M18 6h1M5 12h2M11 12h8M5 18h6M15 18h4" />
      <circle cx="16" cy="6" r="2" />
      <circle cx="9" cy="12" r="2" />
      <circle cx="13" cy="18" r="2" />
    </Ico>
  ),
  Book: (p: IcoProps) => (
    <Ico {...p}>
      <path d="M5 4.5h11A1.5 1.5 0 0 1 17.5 6v13.5H6.5A1.5 1.5 0 0 1 5 18z" />
      <path d="M5 18a1.5 1.5 0 0 1 1.5-1.5h11" />
      <path d="M8.5 8.5h6M8.5 11.5h6" />
    </Ico>
  ),
  Upload: (p: IcoProps) => (
    <Ico {...p}>
      <path d="M12 16V5m0 0 4 4m-4-4-4 4M5 19h14" />
    </Ico>
  ),
  Refresh: (p: IcoProps) => (
    <Ico {...p}>
      <path d="M20 11a8 8 0 0 0-14-4.5L4 8M4 4v4h4" />
      <path d="M4 13a8 8 0 0 0 14 4.5L20 16M20 20v-4h-4" />
    </Ico>
  ),
  Logout: (p: IcoProps) => (
    <Ico {...p}>
      <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" />
      <path d="M16 17l5-5-5-5M21 12H9" />
    </Ico>
  ),
  Brain: (p: IcoProps) => (
    <Ico {...p}>
      <path d="M12 5a3 3 0 0 0-3 3 3 3 0 0 0-3 3 3 3 0 0 0 1.5 2.6A3 3 0 0 0 9 18a3 3 0 0 0 3 1 3 3 0 0 0 3-1 3 3 0 0 0 1.5-4.4A3 3 0 0 0 18 11a3 3 0 0 0-3-3 3 3 0 0 0-3-3z" />
      <path d="M12 5v14" />
    </Ico>
  ),
  ClipboardList: (p: IcoProps) => (
    <Ico {...p}>
      <rect x="8" y="2" width="8" height="4" rx="1" ry="1" />
      <path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2" />
      <path d="M12 11h4" />
      <path d="M12 16h4" />
      <path d="M8 11h.01" />
      <path d="M8 16h.01" />
    </Ico>
  ),
} satisfies Record<string, (p: IcoProps) => ReactElement>

export type IconName = keyof typeof Icon
