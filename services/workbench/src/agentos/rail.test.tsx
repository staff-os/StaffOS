// 左栏拆成「挑人」+「挑任务」两栏之后的骨架：智能体 / 群组两个标签各列什么，
// 任务栏只列当前选中那位名下的会话，以及群组标签下不出现任务栏。
import { afterEach, describe, expect, it, vi } from 'vitest'
import { render, screen, fireEvent, within } from '@testing-library/react'
import type { Agent, Conversation } from './data'
import type { TeamVm } from './adapters'

function mkAgent(over: Partial<Agent> & { id: string; name: string }): Agent {
  return {
    tagline: '测试岗位',
    icon: 'Agent',
    bg: '#e7eaf0',
    fg: '#2a3340',
    desc: '',
    builtin: [],
    tasks: [],
    ...over,
  }
}

function mkConvo(over: Partial<Conversation> & { id: string; agent: string; title: string }): Conversation {
  return { last: '最后一条消息', time: '10:24', ...over }
}

const AGENTS: Agent[] = [
  mkAgent({ id: 'a-sec', name: '安全助手' }),
  mkAgent({ id: 'a-ops', name: '运维助手' }),
]

const CONVOS: Conversation[] = [
  mkConvo({ id: 'c1', agent: 'a-sec', title: '可疑登录排查' }),
  mkConvo({ id: 'c2', agent: 'a-sec', title: '钓鱼邮件研判' }),
  mkConvo({ id: 'c3', agent: 'a-ops', title: '节点 NotReady' }),
]

const TEAMS: TeamVm[] = [
  {
    id: 't1',
    name: '安全应急小组',
    desc: '',
    role: 'Owner',
    members: AGENTS,
    memberCount: 2,
    coordinatorId: null,
    lastMessageAt: null,
  },
]

vi.mock('./useAgentos', () => ({
  useAgents: () => AGENTS,
  // running 随会话列表从后端下来（哪条还有 run 没收尾），用例里按需摆进去。
  useConversations: () => CONVOS.map((c) => ({ ...c, running: stub.backendRunning.includes(c.id) })),
  useTeams: () => TEAMS,
}))
vi.mock('@/stores/auth', () => ({
  useAuthStore: (selector: (s: unknown) => unknown) =>
    selector({ user: { name: '周敏', email: 'zhoumin@example.com', avatar_url: null } }),
}))
// 任务栏自己会读 streamingSessions（本端这一刻在流的会话），用例里按需摆进去。
const stub = vi.hoisted(() => ({
  streamingSessions: [] as string[],
  backendRunning: [] as string[],
}))
vi.mock('@/store/workbench', () => ({
  useWorkbenchStore: Object.assign(
    (selector: (s: unknown) => unknown) =>
      selector({ projects: [], currentProjectId: null, streamingSessions: stub.streamingSessions }),
    { getState: () => ({ renameSession: vi.fn(), deleteSession: vi.fn() }) },
  ),
}))
vi.mock('./teamsStore', () => ({
  useTeamsStore: Object.assign(() => undefined, { getState: () => ({ fetchTeams: vi.fn() }) }),
}))
vi.mock('@/lib/api', () => ({ api: { get: vi.fn(), put: vi.fn(), delete: vi.fn(), post: vi.fn() } }))
vi.mock('./project/ProjectSwitcher', () => ({ ProjectSwitcher: () => null }))

const { Rail } = await import('./rail')

/** 左栏（挑人）与任务栏（挑任务）分开查 —— 选中的员工名字两边都会出现。 */
function panes(container: HTMLElement) {
  return {
    rail: container.querySelector('aside') as HTMLElement,
    tasks: container.querySelector('section') as HTMLElement | null,
  }
}

function renderRail(over: Record<string, unknown> = {}) {
  return render(
    <Rail
      view="new"
      activeConvo=""
      onNav={vi.fn()}
      onOpenConvo={vi.fn()}
      onOpenTeam={vi.fn()}
      onCreateTeam={vi.fn()}
      onNewTaskForAgent={vi.fn()}
      onManageAgent={vi.fn()}
      activeTeam={null}
      isAdmin={false}
      onLogout={vi.fn()}
      {...over}
    />,
  )
}

afterEach(() => {
  stub.streamingSessions = []
  stub.backendRunning = []
})

describe('Rail', () => {
  it('菜单按「工作 / 智能体资源」分组，知识库并进市场页', () => {
    renderRail()
    expect(screen.getByText('工作')).toBeTruthy()
    expect(screen.getByText('智能体资源')).toBeTruthy()
    expect(screen.getByText('新任务')).toBeTruthy()
    // 知识库不再单列入口，它是市场页的一栏
    expect(screen.getByText('智能体市场')).toBeTruthy()
    expect(screen.queryByText('知识库')).toBeNull()
    // 管理页入口跟下面那个「智能体」标签不能重名，否则同一个词两个意思
    expect(screen.getByText('智能体管理')).toBeTruthy()
    expect(screen.getAllByText('智能体')).toHaveLength(1)
  })

  it('没挑人时不出现任务栏 —— 左栏只列人', () => {
    const { container } = renderRail()
    const { rail, tasks } = panes(container)
    expect(within(rail).getByText('安全助手')).toBeTruthy()
    expect(within(rail).getByText('运维助手')).toBeTruthy()
    expect(tasks).toBeNull()
  })

  it('点中某位智能体，任务栏才出现，且只列他名下的会话', () => {
    const { container } = renderRail()
    fireEvent.click(within(panes(container).rail).getByText('安全助手'))
    const tasks = panes(container).tasks!
    expect(tasks).not.toBeNull()
    expect(within(tasks).getByText('可疑登录排查')).toBeTruthy()
    expect(within(tasks).getByText('钓鱼邮件研判')).toBeTruthy()
    expect(within(tasks).queryByText('节点 NotReady')).toBeNull()
    expect(within(tasks).getByText('2 个任务')).toBeTruthy()
  })

  it('切换智能体后任务栏跟着换人', () => {
    const { container } = renderRail()
    fireEvent.click(within(panes(container).rail).getByText('安全助手'))
    fireEvent.click(within(panes(container).rail).getByText('运维助手'))
    const tasks = panes(container).tasks!
    expect(within(tasks).getByText('节点 NotReady')).toBeTruthy()
    expect(within(tasks).queryByText('可疑登录排查')).toBeNull()
    expect(within(tasks).getByText('1 个任务')).toBeTruthy()
  })

  it('点菜单换页时任务栏收起来 —— 它只属于被挑中的那位员工', () => {
    const { container } = renderRail()
    fireEvent.click(within(panes(container).rail).getByText('安全助手'))
    expect(panes(container).tasks).not.toBeNull()
    fireEvent.click(within(panes(container).rail).getByText('智能体市场'))
    expect(panes(container).tasks).toBeNull()
  })

  it('群组标签列出群组，且不出现任务栏 —— 一个群就是一个群聊会话', () => {
    const { container } = renderRail()
    fireEvent.click(within(panes(container).rail).getByText('安全助手'))
    fireEvent.click(screen.getByText('群组'))
    expect(screen.getByText('安全应急小组')).toBeTruthy()
    expect(screen.getByText('2 名成员')).toBeTruthy()
    expect(screen.queryByText('可疑登录排查')).toBeNull()
    expect(screen.queryByText('个任务')).toBeNull()
  })

  it('打开的会话属于谁，左栏就跟着切到谁', () => {
    renderRail({ view: 'chat', activeConvo: 'c3' })
    expect(screen.getByText('节点 NotReady')).toBeTruthy()
    expect(screen.queryByText('可疑登录排查')).toBeNull()
  })

  it('底部只有一行当前用户，管理端与退出登录收在菜单里', () => {
    renderRail({ isAdmin: true })
    expect(screen.getByText('周敏')).toBeTruthy()
    // 菜单未展开时两项都不在
    expect(screen.queryByText('管理端')).toBeNull()
    expect(screen.queryByText('退出登录')).toBeNull()
    fireEvent.click(screen.getByText('周敏'))
    expect(screen.getByText('管理端')).toBeTruthy()
    expect(screen.getByText('退出登录')).toBeTruthy()
  })

  // 长任务一跑几十分钟，用户早切去看别的了。列表上不标一下，回头分不出哪条还在跑。
  it('在跑的任务打「执行中」角标，并在列头报数', () => {
    stub.streamingSessions = ['c1']
    const { container } = renderRail()
    fireEvent.click(within(panes(container).rail).getByText('安全助手'))
    const tasks = panes(container).tasks!
    expect(within(tasks).getByText('执行中')).toBeTruthy()
    expect(tasks.textContent).toContain('2 个任务 · 1 个执行中')
    // 角标顶掉的是时间那一格，没跑的那条仍显示时间
    expect(within(tasks).getAllByText('10:24')).toHaveLength(1)
  })

  // 刷新一下 streamingSessions 就空了，这时只剩后端那一位撑着标识。
  it('后端报的在跑（刷新后接手的那种）同样打角标', () => {
    stub.backendRunning = ['c2']
    const { container } = renderRail()
    fireEvent.click(within(panes(container).rail).getByText('安全助手'))
    const tasks = panes(container).tasks!
    expect(within(tasks).getByText('执行中')).toBeTruthy()
    expect(tasks.textContent).toContain('2 个任务 · 1 个执行中')
  })

  it('同一条会话两边都报在跑时只算一次', () => {
    stub.streamingSessions = ['c1']
    stub.backendRunning = ['c1']
    const { container } = renderRail()
    fireEvent.click(within(panes(container).rail).getByText('安全助手'))
    expect(panes(container).tasks!.textContent).toContain('2 个任务 · 1 个执行中')
  })

  it('没有在跑的任务时不出现角标', () => {
    const { container } = renderRail()
    fireEvent.click(within(panes(container).rail).getByText('安全助手'))
    const tasks = panes(container).tasks!
    expect(within(tasks).queryByText('执行中')).toBeNull()
    expect(within(tasks).getAllByText('10:24')).toHaveLength(2)
  })

  it('非管理员的菜单里没有管理端', () => {
    renderRail({ isAdmin: false })
    fireEvent.click(screen.getByText('周敏'))
    expect(screen.queryByText('管理端')).toBeNull()
    expect(screen.getByText('退出登录')).toBeTruthy()
  })
})
