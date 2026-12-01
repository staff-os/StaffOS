// Step5Knowledge.tsx — 第 5 步 · 知识库：勾选该智能体创建后可检索的知识库。
// AI员工只能检索显式关联的库（后端 permissions 对 agent 身份按关联裁决），关联后
// 清单会写进它的 system prompt，遇到公司内部问题就会先检索而不是上公网搜。
// 关联在创建成功后一次性 PUT /instances/{id}/knowledge-bases（见 NewAgentWizard 提交流程）。
import { useEffect, useState } from 'react'
import { Icon } from '../icons'
import { Badge } from '../primitives'
import * as kbApi from '../knowledge/api'
import { Checkbox, ErrorBar, Hint, TextInput, errMsg } from '../knowledge/controls'
import type { KnowledgeBaseListItem } from '../knowledge/types'
import type { WizardData } from './types'

export function Step5Knowledge({
  data,
  onChange,
}: {
  data: WizardData
  onChange: (patch: Partial<WizardData>) => void
}) {
  const [all, setAll] = useState<KnowledgeBaseListItem[]>([])
  const [keyword, setKeyword] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  useEffect(() => {
    let alive = true
    kbApi
      .listKbs()
      .then((items) => { if (alive) { setAll(items); setLoading(false) } })
      .catch((e) => { if (alive) { setError(errMsg(e, '加载知识库列表失败')); setLoading(false) } })
    return () => { alive = false }
  }, [])

  const checked = new Set(data.kbIds)
  const toggle = (id: string) => {
    const next = new Set(checked)
    if (next.has(id)) next.delete(id)
    else next.add(id)
    onChange({ kbIds: [...next] })
  }

  const kw = keyword.trim().toLowerCase()
  const visible = kw
    ? all.filter((k) => k.name.toLowerCase().includes(kw) || k.description.toLowerCase().includes(kw))
    : all

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 7, fontSize: 13, fontWeight: 600, color: 'var(--ink-700)' }}>
          <Icon.Folder size={15} />
          知识库 · 已选 {checked.size} / {all.length}
        </div>
        <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 4 }}>
          勾选的知识库会成为该智能体的检索范围，创建后自动关联。未关联的库它读不到，之后也能在知识库页增减。
        </div>
      </div>

      {error && <ErrorBar text={error} />}

      {loading ? (
        <Hint text="加载中…" />
      ) : all.length === 0 ? (
        <Hint text="还没有任何知识库。可以先创建智能体，之后在左侧「知识库」页新建再回来关联。" />
      ) : (
        <>
          <TextInput value={keyword} onChange={setKeyword} placeholder="搜索知识库" />
          <div style={{ maxHeight: '42vh', overflowY: 'auto', border: '1px solid var(--line-2)', borderRadius: 11, padding: 6 }}>
            {visible.length === 0 ? (
              <Hint text="没有匹配的知识库。" />
            ) : (
              visible.map((kb) => (
                <Checkbox
                  key={kb.id}
                  checked={checked.has(kb.id)}
                  onChange={() => toggle(kb.id)}
                  label={
                    <span style={{ display: 'flex', alignItems: 'center', gap: 7, minWidth: 0 }}>
                      <span style={{ whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{kb.name}</span>
                      {kb.provider === 'external' && <Badge tone="info">外部</Badge>}
                      <span className="mono" style={{ fontSize: 10.5, color: 'var(--ink-400)', flex: 'none' }}>
                        {kb.document_count} 篇
                      </span>
                    </span>
                  }
                />
              ))
            )}
          </div>
        </>
      )}
    </div>
  )
}
