// 输入框斜杠面板的交互：什么时候弹、选中后往输入框里放什么、动作命令为什么不会被发出去。
import { describe, expect, it, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { Composer } from './composer'
import type { ComposerProps } from './composer'
import { buildEngineSlashCommands, buildSlashCommands } from './slashCommands'
import type { PluginPick } from './data'

const skills: PluginPick[] = [
  { id: 'weekly-report', name: '写周报', icon: 'Skill', desc: '汇总本周进展' },
]
const commands = buildSlashCommands({ skills, canStop: true })

function renderComposer(over: Partial<ComposerProps> = {}) {
  const onChange = vi.fn()
  const onSend = vi.fn()
  const onSlashAction = vi.fn()
  const props: ComposerProps = {
    value: '',
    onChange,
    onSend,
    placeholder: '说点什么',
    models: [],
    pluginCatalog: [],
    model: '',
    setModel: () => {},
    plugins: [],
    setPlugins: () => {},
    perm: 'smart',
    setPerm: () => {},
    attachments: [],
    onAttach: () => {},
    onRemoveAttach: () => {},
    slashCommands: commands,
    onSlashAction,
    ...over,
  }
  const utils = render(<Composer {...props} />)
  const ta = screen.getByPlaceholderText('说点什么') as HTMLTextAreaElement
  const type = (value: string) =>
    fireEvent.change(ta, { target: { value, selectionStart: value.length } })
  return { ...utils, ta, type, onChange, onSend, onSlashAction }
}

describe('Composer 斜杠面板', () => {
  it('打出斜杠后弹面板，命令与技能分组显示', () => {
    const { type } = renderComposer()
    // 「技能」在工具栏按钮上本来就有一处，弹出面板后组标题是第二处。
    expect(screen.getAllByText('技能')).toHaveLength(1)
    type('/')
    expect(screen.getByText('命令')).toBeTruthy()
    expect(screen.getAllByText('技能')).toHaveLength(2)
    expect(screen.getByText('写周报')).toBeTruthy()
  })

  it('按查询词过滤', () => {
    const { type } = renderComposer()
    type('/wee')
    expect(screen.getByText('写周报')).toBeTruthy()
    expect(screen.queryByText('停止当前回复')).toBeNull()
  })

  it('斜杠不在开头就不弹 —— 路径不该触发面板', () => {
    const { type } = renderComposer()
    type('请把文件放到 /root')
    expect(screen.queryByText('命令')).toBeNull()
  })

  it('不传 slashCommands 时面板不存在（群聊就是这样）', () => {
    const { type } = renderComposer({ slashCommands: undefined })
    type('/')
    expect(screen.queryByText('命令')).toBeNull()
  })

  it('选中技能：把 slug 填进输入框，等用户补参数', () => {
    const { type, onChange, onSlashAction } = renderComposer()
    type('/wee')
    onChange.mockClear()
    fireEvent.mouseDown(screen.getByText('写周报'))
    expect(onChange).toHaveBeenCalledWith('/weekly-report ')
    expect(onSlashAction).not.toHaveBeenCalled()
  })

  it('选中动作命令：就地回调并清空输入框，不留在那儿等着被发出去', () => {
    const { type, onChange, onSlashAction, onSend } = renderComposer()
    type('/sto')
    onChange.mockClear()
    fireEvent.mouseDown(screen.getByText('停止当前回复'))
    expect(onSlashAction).toHaveBeenCalledWith('stop')
    expect(onChange).toHaveBeenCalledWith('')
    expect(onSend).not.toHaveBeenCalled()
  })

  it('技能面板这类命令由 Composer 自己消费，不回调外层', () => {
    const { type, onSlashAction } = renderComposer()
    type('/skills')
    fireEvent.mouseDown(screen.getByText('查看技能'))
    expect(onSlashAction).not.toHaveBeenCalled()
  })

  it('面板开着时回车是选中，不是发送', () => {
    const { ta, type, onSend, onChange } = renderComposer()
    type('/wee')
    onChange.mockClear()
    fireEvent.keyDown(ta, { key: 'Enter' })
    expect(onSend).not.toHaveBeenCalled()
    expect(onChange).toHaveBeenCalledWith('/weekly-report ')
  })

  it('Esc 关掉面板后回车照常发送', () => {
    const { ta, type, onSend } = renderComposer({ value: '你好' })
    type('/')
    fireEvent.keyDown(ta, { key: 'Escape' })
    fireEvent.keyDown(ta, { key: 'Enter' })
    expect(onSend).toHaveBeenCalled()
  })

  it('手打完整的动作命令再回车：执行动作，不当消息发出去', () => {
    const { ta, onSlashAction, onSend } = renderComposer({ value: '/stop' })
    fireEvent.keyDown(ta, { key: 'Escape' })
    fireEvent.keyDown(ta, { key: 'Enter' })
    expect(onSlashAction).toHaveBeenCalledWith('stop')
    expect(onSend).not.toHaveBeenCalled()
  })

  it('技能命令回车照常发送 —— 展开交给外层的 onSend', () => {
    const { ta, onSend } = renderComposer({ value: '/weekly-report 这周做了 A' })
    fireEvent.keyDown(ta, { key: 'Enter' })
    expect(onSend).toHaveBeenCalled()
  })
})

describe('Composer 斜杠面板 · 引擎自报命令', () => {
  const engineCommands = buildEngineSlashCommands([
    { name: 'clear', description: 'Clear the conversation context', category: 'conversation' },
    { name: 'weekly-report', description: '写周报', category: 'skill' },
  ])

  it('列引擎报的命令，按 category 分成命令与技能两组', () => {
    const { type } = renderComposer({ slashCommands: engineCommands })
    type('/')
    expect(screen.getByText('clear')).toBeTruthy()
    expect(screen.getByText('weekly-report')).toBeTruthy()
    expect(screen.getByText('命令')).toBeTruthy()
    expect(screen.getAllByText('技能')).toHaveLength(2)
  })

  it('不展示「会展开成调用指令」那行 —— 引擎命令是原样透传的', () => {
    const { type } = renderComposer({ slashCommands: engineCommands })
    type('/')
    expect(screen.queryByText('技能命令发送时会展开为对应的调用指令')).toBeNull()
  })

  it('选中只插入 token，平台不代为执行', () => {
    const { type, onChange, onSlashAction } = renderComposer({ slashCommands: engineCommands })
    type('/cle')
    onChange.mockClear()
    fireEvent.mouseDown(screen.getByText('clear'))
    expect(onChange).toHaveBeenCalledWith('/clear ')
    expect(onSlashAction).not.toHaveBeenCalled()
  })

  it('与引擎同名的命令不再被前端吃掉 —— /stop 照常发出去', () => {
    const withStop = buildEngineSlashCommands([{ name: 'stop', category: 'control' }])
    const { ta, onSend, onSlashAction } = renderComposer({
      slashCommands: withStop,
      value: '/stop',
    })
    fireEvent.keyDown(ta, { key: 'Escape' })
    fireEvent.keyDown(ta, { key: 'Enter' })
    expect(onSend).toHaveBeenCalled()
    expect(onSlashAction).not.toHaveBeenCalled()
  })
})
