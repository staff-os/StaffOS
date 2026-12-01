// ProjectSwitcher.tsx — 左侧栏顶部的项目（工作空间）切换器。
//
// 没有隔离需求的用户只会看到一个「默认」项目，对项目概念基本无感；有隔离需求时
// 在这里切换，切换后智能体、知识库、会话、案例整体跟随（作用域见 lib/projectScope）。
import { useEffect, useMemo, useRef, useState } from 'react'
import { Icon } from '../icons'
import { Popover } from '../primitives'
import { useWorkbenchStore } from '@/store/workbench'
import { NewProjectModal } from './NewProjectModal'

export function ProjectSwitcher() {
  const projects = useWorkbenchStore((s) => s.projects)
  const currentProjectId = useWorkbenchStore((s) => s.currentProjectId)
  const fetchProjects = useWorkbenchStore((s) => s.fetchProjects)
  const switchProject = useWorkbenchStore((s) => s.switchProject)

  const [open, setOpen] = useState(false)
  const [keyword, setKeyword] = useState('')
  const [creating, setCreating] = useState(false)
  const anchorRef = useRef<HTMLButtonElement | null>(null)

  useEffect(() => {
    void fetchProjects()
  }, [fetchProjects])

  const current = projects.find((p) => p.id === currentProjectId) ?? null
  const filtered = useMemo(() => {
    const k = keyword.trim().toLowerCase()
    if (!k) return projects
    return projects.filter((p) => p.title.toLowerCase().includes(k))
  }, [projects, keyword])

  const pick = (id: string) => {
    setOpen(false)
    setKeyword('')
    void switchProject(id)
  }

  const onCreated = async (id: string) => {
    setCreating(false)
    await fetchProjects()
    void switchProject(id)
  }

  return (
    <div style={{ padding: '12px 10px 0' }}>
      <button
        ref={anchorRef}
        onClick={() => setOpen((v) => !v)}
        title="切换项目"
        style={{
          width: '100%',
          display: 'flex',
          alignItems: 'center',
          gap: 9,
          padding: '8px 10px',
          border: '1px solid var(--line)',
          borderRadius: 9,
          cursor: 'pointer',
          textAlign: 'left',
          background: open ? 'var(--active)' : 'transparent',
          color: 'var(--ink-900)',
          transition: 'background .12s',
        }}
        onMouseEnter={(e) => {
          if (!open) e.currentTarget.style.background = 'var(--hover)'
        }}
        onMouseLeave={(e) => {
          if (!open) e.currentTarget.style.background = 'transparent'
        }}
      >
        <Icon.Folder size={17} style={{ color: 'var(--ink-600)', flex: 'none' }} />
        <span
          style={{
            flex: 1,
            fontSize: 13.5,
            fontWeight: 600,
            whiteSpace: 'nowrap',
            overflow: 'hidden',
            textOverflow: 'ellipsis',
          }}
        >
          {current?.title ?? '默认'}
        </span>
        <Icon.Chevron
          size={14}
          style={{
            color: 'var(--ink-400)',
            flex: 'none',
            transform: open ? 'rotate(180deg)' : 'none',
            transition: 'transform .15s',
          }}
        />
      </button>

      <Popover open={open} onClose={() => setOpen(false)} anchorRef={anchorRef} width={232} offset={4}>
        <div style={{ padding: '8px 8px 4px' }}>
          <input
            autoFocus
            value={keyword}
            onChange={(e) => setKeyword(e.target.value)}
            placeholder="搜索项目…"
            style={{
              width: '100%',
              boxSizing: 'border-box',
              height: 30,
              border: '1px solid var(--ink-300)',
              borderRadius: 7,
              padding: '0 9px',
              fontSize: 12.5,
              color: 'var(--ink-900)',
              background: '#fff',
              outline: 'none',
              fontFamily: 'var(--font-sans)',
            }}
          />
        </div>
        <div style={{ maxHeight: 240, overflowY: 'auto', padding: '0 4px' }}>
          {filtered.length === 0 && (
            <div style={{ padding: '10px 8px', fontSize: 12.5, color: 'var(--ink-400)' }}>无匹配项目</div>
          )}
          {filtered.map((p) => {
            const on = p.id === currentProjectId
            return (
              <button
                key={p.id}
                onClick={() => pick(p.id)}
                style={{
                  width: '100%',
                  display: 'flex',
                  alignItems: 'center',
                  gap: 8,
                  padding: '7px 8px',
                  border: 'none',
                  borderRadius: 7,
                  background: 'transparent',
                  cursor: 'pointer',
                  textAlign: 'left',
                  color: 'var(--ink-800)',
                }}
                onMouseEnter={(e) => (e.currentTarget.style.background = 'var(--hover)')}
                onMouseLeave={(e) => (e.currentTarget.style.background = 'transparent')}
              >
                <span
                  style={{
                    flex: 1,
                    fontSize: 13,
                    fontWeight: on ? 600 : 500,
                    whiteSpace: 'nowrap',
                    overflow: 'hidden',
                    textOverflow: 'ellipsis',
                  }}
                >
                  {p.title}
                </span>
                {p.status === 'archived' && (
                  <span style={{ fontSize: 10.5, color: 'var(--ink-400)', flex: 'none' }}>已归档</span>
                )}
                {on && <Icon.Check size={14} style={{ color: 'var(--ink-700)', flex: 'none' }} />}
              </button>
            )
          })}
        </div>
        <div style={{ borderTop: '1px solid var(--line)', padding: 4, marginTop: 4 }}>
          <button
            onClick={() => {
              setOpen(false)
              setCreating(true)
            }}
            style={{
              width: '100%',
              display: 'flex',
              alignItems: 'center',
              gap: 8,
              padding: '7px 8px',
              border: 'none',
              borderRadius: 7,
              background: 'transparent',
              cursor: 'pointer',
              textAlign: 'left',
              color: 'var(--ink-700)',
              fontSize: 13,
              fontWeight: 500,
            }}
            onMouseEnter={(e) => (e.currentTarget.style.background = 'var(--hover)')}
            onMouseLeave={(e) => (e.currentTarget.style.background = 'transparent')}
          >
            <Icon.Plus size={15} style={{ flex: 'none' }} />
            创建项目
          </button>
        </div>
      </Popover>

      <NewProjectModal
        open={creating}
        onClose={() => setCreating(false)}
        onCreated={(id) => void onCreated(id)}
      />
    </div>
  )
}
