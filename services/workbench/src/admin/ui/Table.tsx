// Table.tsx — 表格组件（列定义 + 数据 + 空状态）
import { type ReactNode, type CSSProperties } from 'react'

export interface TableColumn<T> {
  key: string
  title: string
  width?: number | string
  align?: 'left' | 'center' | 'right'
  render: (row: T, index: number) => ReactNode
}

export interface TableProps<T> {
  columns: TableColumn<T>[]
  data: T[]
  rowKey: (row: T, index: number) => string | number
  emptyState?: ReactNode
  style?: CSSProperties
}

export function Table<T>({ columns, data, rowKey, emptyState, style }: TableProps<T>) {
  if (data.length === 0 && emptyState) {
    return <>{emptyState}</>
  }

  const alignMap = {
    left: 'flex-start',
    center: 'center',
    right: 'flex-end',
  }

  return (
    <div
      style={{
        border: '1px solid var(--line-2)',
        borderRadius: 10,
        overflow: 'hidden',
        ...style,
      }}
    >
      {/* 表头 */}
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          background: 'var(--rail)',
          borderBottom: '1px solid var(--line-2)',
          padding: '0 12px',
          height: 40,
          gap: 0,
        }}
      >
        {columns.map((col) => (
          <div
            key={col.key}
            style={{
              width: col.width ?? 'auto',
              flex: col.width ? 'none' : 1,
              display: 'flex',
              justifyContent: alignMap[col.align ?? 'left'],
              fontSize: 12.5,
              fontWeight: 600,
              color: 'var(--ink-500)',
              padding: '0 8px',
            }}
          >
            {col.title}
          </div>
        ))}
      </div>
      {/* 数据行 */}
      {data.map((row, idx) => (
        <div
          key={rowKey(row, idx)}
          style={{
            display: 'flex',
            alignItems: 'center',
            padding: '0 12px',
            minHeight: 44,
            borderBottom: idx < data.length - 1 ? '1px solid var(--line)' : 'none',
            gap: 0,
          }}
        >
          {columns.map((col) => (
            <div
              key={col.key}
              style={{
                width: col.width ?? 'auto',
                flex: col.width ? 'none' : 1,
                display: 'flex',
                justifyContent: alignMap[col.align ?? 'left'],
                alignItems: 'center',
                padding: '0 8px',
                fontSize: 13.5,
                color: 'var(--ink-900)',
              }}
            >
              {col.render(row, idx)}
            </div>
          ))}
        </div>
      ))}
    </div>
  )
}
