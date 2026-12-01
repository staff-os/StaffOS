// CoreFilesTab.tsx — 核心文件：浏览并编辑实例工作空间下的核心特性文件
// 接 GET /instances/{id}/files（列目录）、GET/PUT /instances/{id}/files/content（读写）。
// 不同引擎的核心文件所在目录和文件名不同：
//   openclaw / hermes → 工作空间根目录（.openclaw / .hermes），核心文件为 SOUL.md 等
//   qwenpaw           → workspaces/default 子目录，核心文件为 AGENTS/SOUL/PROFILE.md 与 agent.json / skill.json
import { useCallback, useEffect, useState } from 'react'
import { Icon } from '../icons'
import { Btn } from '../primitives'
import { api } from '@/lib/api'

interface FileItem {
  name: string
  is_dir: boolean
  size: number
  mime_type: string | null
}
interface FileListing {
  path: string
  items: FileItem[]
}
interface FileContent {
  content: string | null
  truncated?: boolean
  binary?: boolean
}

/** 每个引擎的核心文件清单及中文标签。
 *  文件名 → 标签；只有在此清单中的文件才会展示。 */
const CORE_FILES: Record<string, Record<string, string>> = {
  openclaw: {
    'SOUL.md': '灵魂',
    'IDENTITY.md': '身份',
    'AGENTS.md': '协作',
    'MEMORY.md': '记忆',
    'USER.md': '用户',
  },
  hermes: {
    'SOUL.md': '灵魂',
    'IDENTITY.md': '身份',
    'AGENTS.md': '协作',
    'MEMORY.md': '记忆',
    'USER.md': '用户',
  },
  qwenpaw: {
    // 前三个是引擎的 system_prompt_files（config.py 默认值），也是智能体模板下发人设的落点，
    // 不列出来的话模板写进去的角色设定用户既看不到也改不了
    'AGENTS.md': '协作',
    'SOUL.md': '灵魂',
    'PROFILE.md': '身份',
    'agent.json': '智能体配置',
    'skill.json': '技能清单',
  },
}

/** 每个引擎的工作空间子路径（相对于后端 allowed_root）。
 *  openclaw / hermes 的工作空间与数据根重合，传空串即可；
 *  qwenpaw 的核心文件在 workspaces/default 子目录下。 */
const WORKSPACE_SUBPATH: Record<string, string> = {
  openclaw: '',
  hermes: '',
  qwenpaw: 'workspaces/default',
}

/** 引擎展示名（用于描述文案）。 */
const ENGINE_DISPLAY: Record<string, string> = {
  openclaw: 'OpenClaw',
  hermes: 'Hermes',
  qwenpaw: 'QwenPaw',
}

function getCoreFiles(runtime: string): Record<string, string> {
  return CORE_FILES[runtime] || {}
}

function getWorkspaceSubpath(runtime: string): string {
  return WORKSPACE_SUBPATH[runtime] ?? ''
}

function sortItems(items: FileItem[], labels: Record<string, string>): FileItem[] {
  const order = Object.keys(labels)
  return [...items].sort((a, b) => {
    const ca = order.indexOf(a.name)
    const cb = order.indexOf(b.name)
    if (ca !== -1 || cb !== -1) {
      if (ca === -1) return 1
      if (cb === -1) return -1
      return ca - cb
    }
    return a.name.localeCompare(b.name)
  })
}

export function CoreFilesTab({ agentId, runtime }: { agentId: string; runtime?: string }) {
  const engine = runtime || 'openclaw'
  const labels = getCoreFiles(engine)
  const subpath = getWorkspaceSubpath(engine)
  const engineDisplay = ENGINE_DISPLAY[engine] || engine

  const [path, setPath] = useState('')
  const [items, setItems] = useState<FileItem[]>([])
  const [listErr, setListErr] = useState('')
  const [loadingList, setLoadingList] = useState(true)

  const [selected, setSelected] = useState<string | null>(null)
  const [content, setContent] = useState('')
  const [original, setOriginal] = useState('')
  const [fileState, setFileState] = useState<'idle' | 'loading' | 'truncated' | 'binary'>('idle')
  const [fileErr, setFileErr] = useState('')
  const [saving, setSaving] = useState(false)

  const fetchList = useCallback(
    async () => {
      setLoadingList(true)
      setListErr('')
      try {
        const { data } = await api.get<FileListing>(
          `/instances/${agentId}/files?path=${encodeURIComponent(subpath)}`,
        )
        // 只保留该引擎的核心特性文件，过滤掉工作目录中的其他文件和子目录
        const coreItems = (data.items || []).filter(
          (it) => !it.is_dir && it.name in labels,
        )
        setItems(sortItems(coreItems, labels))
        setPath(data.path || '')
      } catch (e) {
        setListErr(e instanceof Error ? e.message : '加载核心文件失败')
      } finally {
        setLoadingList(false)
      }
    },
    [agentId, subpath, labels],
  )

  useEffect(() => {
    setSelected(null)
    setContent('')
    setOriginal('')
    setFileState('idle')
    void fetchList()
  }, [fetchList])

  const openFile = async (item: FileItem) => {
    const full = `${path}/${item.name}`
    setSelected(full)
    setFileState('loading')
    setFileErr('')
    setContent('')
    setOriginal('')
    try {
      const { data } = await api.get<FileContent>(`/instances/${agentId}/files/content?path=${encodeURIComponent(full)}`)
      if (data.truncated) setFileState('truncated')
      else if (data.binary) setFileState('binary')
      else {
        setContent(data.content ?? '')
        setOriginal(data.content ?? '')
        setFileState('idle')
      }
    } catch (e) {
      setFileErr(e instanceof Error ? e.message : '读取文件失败')
      setFileState('idle')
    }
  }

  const save = async () => {
    if (!selected || saving || content === original) return
    setSaving(true)
    setFileErr('')
    try {
      await api.put(`/instances/${agentId}/files/content`, { path: selected, content })
      setOriginal(content)
    } catch (e) {
      setFileErr(e instanceof Error ? e.message : '保存失败')
    } finally {
      setSaving(false)
    }
  }

  const dirty = selected && fileState === 'idle' && content !== original

  const fileNames = Object.keys(labels).join(' / ')

  return (
    <div style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column', gap: 14 }}>
      <div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 7, fontSize: 13, fontWeight: 600, color: 'var(--ink-700)' }}>
          <Icon.Book size={15} />
          核心文件
        </div>
        <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 4 }}>
          编辑 <span className="mono">{engineDisplay}</span> 引擎工作空间下的核心特性文件（{fileNames} 等）。
        </div>
      </div>

      <div style={{ flex: 1, minHeight: 0, display: 'grid', gridTemplateColumns: '230px minmax(0,1fr)', gap: 16 }}>
        {/* file list */}
        <div style={{ border: '1px solid var(--line-2)', borderRadius: 12, overflow: 'hidden', display: 'flex', flexDirection: 'column' }}>
          <div style={{ flex: 1, overflowY: 'auto', padding: 6 }}>
            {loadingList ? (
              <Hint text="加载中…" />
            ) : listErr ? (
              <Hint text={listErr} danger />
            ) : items.length === 0 ? (
              <Hint text="暂无核心文件" />
            ) : (
              items.map((it) => {
                const on = selected === `${path}/${it.name}`
                const label = labels[it.name]
                return (
                  <button
                    key={it.name}
                    onClick={() => openFile(it)}
                    style={{
                      width: '100%',
                      display: 'flex',
                      alignItems: 'center',
                      gap: 9,
                      padding: '8px 9px',
                      borderRadius: 8,
                      border: 'none',
                      background: on ? 'var(--active)' : 'transparent',
                      cursor: 'pointer',
                      textAlign: 'left',
                    }}
                    onMouseEnter={(e) => { if (!on) e.currentTarget.style.background = 'var(--hover)' }}
                    onMouseLeave={(e) => { if (!on) e.currentTarget.style.background = 'transparent' }}
                  >
                    <Icon.Doc size={15} style={{ color: label ? 'var(--accent)' : 'var(--ink-400)', flex: 'none' }} />
                    <span style={{ flex: 1, minWidth: 0, fontSize: 13, fontWeight: label ? 600 : 500, color: 'var(--ink-800)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {it.name}
                    </span>
                    {label && (
                      <span className="mono" style={{ fontSize: 10, color: 'var(--ink-400)', border: '1px solid var(--line-2)', borderRadius: 5, padding: '0 5px', flex: 'none' }}>
                        {label}
                      </span>
                    )}
                  </button>
                )
              })
            )}
          </div>
        </div>

        {/* editor */}
        <div style={{ border: '1px solid var(--line-2)', borderRadius: 12, display: 'flex', flexDirection: 'column', overflow: 'hidden', background: '#fff' }}>
          {!selected ? (
            <div style={{ flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center', color: 'var(--ink-400)', fontSize: 13 }}>
              选择左侧文件以查看 / 编辑
            </div>
          ) : (
            <>
              <div style={{ flex: 'none', display: 'flex', alignItems: 'center', gap: 8, padding: '9px 12px', borderBottom: '1px solid var(--line)' }}>
                <Icon.Doc size={14} style={{ color: 'var(--ink-500)' }} />
                <span className="mono" style={{ fontSize: 12, color: 'var(--ink-700)', flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                  {selected.split('/').pop()}
                </span>
                <Btn variant="primary" size="sm" onClick={save} style={{ opacity: dirty ? 1 : 0.5 }}>
                  {saving ? '保存中…' : '保存'}
                </Btn>
              </div>
              {fileState === 'loading' ? (
                <Hint text="读取中…" />
              ) : fileState === 'binary' ? (
                <Hint text="二进制文件，无法编辑" />
              ) : fileState === 'truncated' ? (
                <Hint text="文件过大，已超出预览上限" />
              ) : (
                <textarea
                  value={content}
                  onChange={(e) => setContent(e.target.value)}
                  spellCheck={false}
                  style={{
                    flex: 1,
                    border: 'none',
                    outline: 'none',
                    resize: 'none',
                    padding: '12px 14px',
                    fontFamily: 'var(--font-mono)',
                    fontSize: 12.5,
                    lineHeight: 1.7,
                    color: 'var(--ink-800)',
                    background: 'transparent',
                  }}
                />
              )}
              {fileErr && <div style={{ flex: 'none', padding: '6px 12px', fontSize: 12, color: 'var(--danger)' }}>{fileErr}</div>}
            </>
          )}
        </div>
      </div>
    </div>
  )
}

function Hint({ text, danger }: { text: string; danger?: boolean }) {
  return (
    <div style={{ flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 24, fontSize: 12.5, color: danger ? 'var(--danger)' : 'var(--ink-400)' }}>
      {text}
    </div>
  )
}
