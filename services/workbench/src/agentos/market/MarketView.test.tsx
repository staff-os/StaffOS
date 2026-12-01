// 智能体市场四栏：切类别只出对应内容；技能空列表要给出「怎么才会有」的空态而不是报错；
// MCP 栏把同名连接合成一条并列出使用者（合并本身在后端做，这里验证照实渲染）。
import { describe, expect, it, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import type { Agent } from '../data'

const skillRows = [
  { id: 's1', slug: 'llm-security-eval', name: '模型安全评测', short_description: '按维度跑一轮红队评测', category: 'security', install_count: 12 },
]
const mcpRows = [
  {
    name: 'filesystem',
    transport: 'stdio',
    target: 'npx @modelcontextprotocol/server-filesystem',
    active_count: 2,
    instances: [
      { id: 'a-sec', name: '安全助手', is_active: true },
      { id: 'a-ops', name: '运维助手', is_active: true },
    ],
  },
]
const sopRows = [
  { id: 'sop1', name: '故障应急响应', slug: 'incident', description: '从告警到复盘', status: 'published', version: '1.2', node_count: 7, updated_at: null },
]

const get = vi.fn()
vi.mock('@/lib/api', () => ({
  api: {
    get: (path: string) => get(path),
    post: vi.fn(),
    put: vi.fn(),
    delete: vi.fn(),
    upload: vi.fn(),
  },
}))

const AGENTS: Agent[] = [
  {
    id: 'a-sec', name: '安全助手', tagline: '安全', icon: 'Agent',
    bg: '#eee', fg: '#333', desc: '', builtin: [], tasks: [],
  },
]
vi.mock('../useAgentos', () => ({ useAgents: () => AGENTS }))

// 知识库那一栏整块是既有组件，这里只验证「切过去渲染的是它」。
vi.mock('../knowledge/KnowledgeView', () => ({
  KnowledgeView: () => <div>知识库列表占位</div>,
}))
vi.mock('../knowledge/KnowledgeDetail', () => ({
  KnowledgeDetail: () => <div>知识库详情占位</div>,
}))

const { MarketView } = await import('./MarketView')

beforeEach(() => {
  get.mockReset()
  get.mockImplementation((path: string) => {
    if (path.startsWith('/skills')) return Promise.resolve({ data: skillRows })
    if (path === '/workbench/mcp-servers') return Promise.resolve({ data: mcpRows })
    if (path.startsWith('/sops')) return Promise.resolve({ data: sopRows })
    return Promise.resolve({ data: [] })
  })
})

describe('MarketView', () => {
  it('默认停在技能栏，四个类别都在左边列着', async () => {
    render(<MarketView />)
    expect(screen.getByText('MCP 连接')).toBeTruthy()
    expect(screen.getByText('SOP 流程')).toBeTruthy()
    expect(screen.getByText('知识库')).toBeTruthy()
    await waitFor(() => expect(screen.getByText('模型安全评测')).toBeTruthy())
  })

  it('技能拉不到东西时给空态，而不是空白页', async () => {
    get.mockImplementation((path: string) =>
      path.startsWith('/skills') ? Promise.resolve({ data: [] }) : Promise.resolve({ data: [] }),
    )
    render(<MarketView />)
    await waitFor(() => expect(screen.getByText(/还没有可用的技能/)).toBeTruthy())
  })

  it('切到 MCP 栏：合并后的连接列出两位使用者，技能内容退场', async () => {
    render(<MarketView />)
    await waitFor(() => expect(screen.getByText('模型安全评测')).toBeTruthy())
    fireEvent.click(screen.getByText('MCP 连接'))
    await waitFor(() => expect(screen.getByText('filesystem')).toBeTruthy())
    expect(screen.getByText('安全助手、运维助手')).toBeTruthy()
    expect(screen.queryByText('模型安全评测')).toBeNull()
  })

  it('切到 SOP 栏：列出流程与节点数', async () => {
    render(<MarketView />)
    fireEvent.click(screen.getByText('SOP 流程'))
    await waitFor(() => expect(screen.getByText('故障应急响应')).toBeTruthy())
    expect(screen.getByText('7 个节点 · v1.2')).toBeTruthy()
    expect(screen.getByText('已发布')).toBeTruthy()
  })

  it('/knowledge 的旧链接进来直接落在知识库栏', async () => {
    render(<MarketView initialCat="kb" />)
    expect(screen.getByText('知识库列表占位')).toBeTruthy()
  })

  it('装技能要先挑人：点「安装到…」弹出员工选择', async () => {
    render(<MarketView />)
    await waitFor(() => expect(screen.getByText('模型安全评测')).toBeTruthy())
    fireEvent.click(screen.getByText('安装到…'))
    expect(screen.getByText('把「模型安全评测」交给谁')).toBeTruthy()
    expect(screen.getByText('安全助手')).toBeTruthy()
  })
})
