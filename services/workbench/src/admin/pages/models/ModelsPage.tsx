// ModelsPage.tsx — 「模型服务」：平台用到的三类模型集中在这一页配。
//
// 为什么合成一页：这三类之前是三种境遇 —— 对话模型有页面，embedding 直到最近才有，
// rerank 的后端 CRUD 齐全但根本没人给它做界面。散着放的结果就是「配一个模型」这件事
// 得先知道去哪儿找，而新增一类模型时又总有人忘了补入口。
//
// 交互参考 Dify：一个「添加模型」入口，先选类型再填表单。三类在后端是三套接口
// （/model-providers、/embedding-models、/rerank-models），选类型这一步就是分流。
//
// 对话模型那一档没有并进 ModelTableSection：它在后端是 provider 级的（一行一个供应商
// + allowed_models 列表 + 系统默认模型），交互形态与另两类差得远，硬套同一个组件只会
// 两边都别扭。它以整块的形式嵌在下面。
import { useCallback, useEffect, useState } from 'react'
import { Boxes, Binary, ListOrdered, Plus } from 'lucide-react'
import { Btn, Modal } from '@/agentos/primitives'
import { toast } from '../../ui'
import { PageHeader, PageContainer, LoadingState } from '../../ui/pageUtils'
import {
  embeddingModelApi, rerankModelApi,
  type EmbeddingModelConfig, type RerankModelConfig,
} from '../../api'
import { LLMProvidersSection } from './LLMProvidersSection'
import { ModelTableSection } from './ModelTableSection'

type ModelKind = 'llm' | 'embedding' | 'rerank'

const KINDS: {
  kind: ModelKind
  label: string
  icon: typeof Boxes
  blurb: string
}[] = [
  {
    kind: 'llm',
    label: '对话模型',
    icon: Boxes,
    blurb: 'AI 员工用来思考和回话的模型。按供应商配置，一份凭据下可勾选多个模型。',
  },
  {
    kind: 'embedding',
    label: 'Embedding 模型',
    icon: Binary,
    blurb: '把文本转成向量，知识库入库与检索用。平台自带一个，够小型知识库用。',
  },
  {
    kind: 'rerank',
    label: 'Rerank 模型',
    icon: ListOrdered,
    blurb: '对检索结果重新排序，把最相关的顶到前面。可选，不配则用原始向量顺序。',
  },
]

export function ModelsPage() {
  const [loading, setLoading] = useState(true)
  const [embeddings, setEmbeddings] = useState<EmbeddingModelConfig[]>([])
  const [reranks, setReranks] = useState<RerankModelConfig[]>([])

  // 「添加模型」的类型选择弹窗，以及它要拉起哪一类的表单
  const [kindPickerOpen, setKindPickerOpen] = useState(false)
  const [embeddingDialogOpen, setEmbeddingDialogOpen] = useState(false)
  const [rerankDialogOpen, setRerankDialogOpen] = useState(false)
  // 对话模型没有「弹个空表单」这一说 —— 得先挑供应商。选了这一类就把人送到那一块，
  // 递增的计数是给下游 useEffect 的触发信号（同一个值不会重复触发）。
  const [llmAddSignal, setLlmAddSignal] = useState(0)

  const reload = useCallback(async () => {
    try {
      const [emb, rer] = await Promise.all([
        embeddingModelApi.list(),
        rerankModelApi.list(),
      ])
      setEmbeddings(emb.data ?? [])
      setReranks(rer.data ?? [])
    } catch (e) {
      console.error('Failed to fetch models', e)
      toast.error('加载模型配置失败')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void reload() }, [reload])

  function pickKind(kind: ModelKind) {
    setKindPickerOpen(false)
    if (kind === 'llm') setLlmAddSignal(n => n + 1)
    else if (kind === 'embedding') setEmbeddingDialogOpen(true)
    else setRerankDialogOpen(true)
  }

  if (loading) return <PageContainer><LoadingState /></PageContainer>

  return (
    <PageContainer>
      <PageHeader
        icon={<Boxes size={20} style={{ color: 'var(--ink-600)' }} />}
        title="模型服务"
        description="对话、Embedding、Rerank 三类模型都在这里配。密钥仅保存在本平台。"
        actions={
          <Btn variant="primary" size="sm" onClick={() => setKindPickerOpen(true)}>
            <Plus size={14} style={{ marginRight: 5 }} />
            添加模型
          </Btn>
        }
      />

      <LLMProvidersSection addSignal={llmAddSignal} />

      <ModelTableSection
        title="Embedding 模型"
        description="把文本转成向量，知识库入库与检索用。不配也能用 —— 平台自带一个中文向量模型，本机 CPU 推理、不联网、不花钱，够小型知识库用；文档量大或检索要求高时在这里配一个。"
        icon={Binary}
        api={embeddingModelApi}
        rows={embeddings}
        onChanged={reload}
        dialogOpen={embeddingDialogOpen}
        onDialogOpenChange={setEmbeddingDialogOpen}
        showDimension
        emptyDescription="知识库正在用系统自带的向量模型。文档量大或检索要求高时，配一个专门的模型。"
        deleteConsequence="正在用它的知识库检索会退回关键词匹配，直到改用别的模型重新入库。"
        namePlaceholder="bge-m3（内网）"
        modelPlaceholder="bge-m3"
      />

      <ModelTableSection
        title="Rerank 模型"
        description="对向量检索的结果重新排序，把最相关的顶到前面。可选：不配就用原始的向量相似度顺序。"
        icon={ListOrdered}
        api={rerankModelApi}
        rows={reranks}
        onChanged={reload}
        dialogOpen={rerankDialogOpen}
        onDialogOpenChange={setRerankDialogOpen}
        emptyDescription="检索结果按向量相似度排序。配一个 rerank 模型能进一步提升前几条的准确率。"
        deleteConsequence="用它的知识库会退回按向量相似度排序，检索仍然可用。"
        namePlaceholder="bge-reranker-v2-m3（内网）"
        modelPlaceholder="bge-reranker-v2-m3"
      />

      {/* 类型选择：三类在后端是三套接口，这一步就是分流 */}
      <Modal open={kindPickerOpen} onClose={() => setKindPickerOpen(false)} width={440}>
        <div style={{ padding: 24 }}>
          <div style={{ fontSize: 15.5, fontWeight: 600, color: 'var(--ink-900)', marginBottom: 4 }}>
            添加模型
          </div>
          <div style={{ fontSize: 12, color: 'var(--ink-400)', marginBottom: 18 }}>
            先选类型。三类模型各有各的端点和用途，配置项也不一样。
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            {KINDS.map(({ kind, label, icon: Icon, blurb }) => (
              <button
                key={kind}
                onClick={() => pickKind(kind)}
                style={{
                  display: 'flex', alignItems: 'flex-start', gap: 11, textAlign: 'left',
                  padding: '12px 14px', borderRadius: 10, cursor: 'pointer',
                  border: '1px solid var(--line-2)', background: '#fff',
                }}
              >
                <Icon size={16} style={{ color: 'var(--ink-600)', flex: 'none', marginTop: 2 }} />
                <div style={{ minWidth: 0 }}>
                  <div style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-900)' }}>{label}</div>
                  <div style={{ fontSize: 12, color: 'var(--ink-400)', marginTop: 2, lineHeight: 1.6 }}>
                    {blurb}
                  </div>
                </div>
              </button>
            ))}
          </div>
        </div>
      </Modal>
    </PageContainer>
  )
}
