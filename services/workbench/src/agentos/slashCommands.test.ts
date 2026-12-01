import { describe, expect, it } from 'vitest'
import {
  buildEngineSlashCommands,
  buildSlashCommands,
  detectSlashToken,
  expandSlashMessage,
  filterSlashCommands,
  matchActionCommand,
  shouldUseEngineCommands,
  slashGroupLabel,
} from './slashCommands'
import type { PluginPick } from './data'

const skills: PluginPick[] = [
  { id: 'weekly-report', name: '写周报', icon: 'Skill', desc: '汇总本周进展' },
  { id: 'code-review', name: '代码评审', icon: 'Skill' },
]

describe('detectSlashToken', () => {
  it('刚打完斜杠时命中，查询词为空', () => {
    expect(detectSlashToken('/', 1)).toEqual({ start: 0, query: '' })
  })

  it('带查询词时返回斜杠后到光标之间的内容', () => {
    expect(detectSlashToken('/wee', 4)).toEqual({ start: 0, query: 'wee' })
  })

  it('斜杠前允许空白', () => {
    expect(detectSlashToken('  /new', 6)).toEqual({ start: 2, query: 'new' })
  })

  it('光标停在斜杠自己或它前面时不命中', () => {
    expect(detectSlashToken('/new', 0)).toBeNull()
  })

  it('token 里出现空白后收面板（命令已经打完了）', () => {
    expect(detectSlashToken('/new 参数', 7)).toBeNull()
  })

  it('路径不误触发 —— 斜杠不在开头', () => {
    expect(detectSlashToken('请把文件放到 /root 下', 12)).toBeNull()
  })

  it('日期不误触发', () => {
    expect(detectSlashToken('9/7 之前交', 3)).toBeNull()
  })

  it('非命令字符不命中（中文紧跟斜杠是在说别的事）', () => {
    expect(detectSlashToken('/写周报', 4)).toBeNull()
  })

  it('空串不命中', () => {
    expect(detectSlashToken('', 0)).toBeNull()
  })
})

describe('buildSlashCommands', () => {
  it('动作命令排在技能前面', () => {
    const list = buildSlashCommands({ skills })
    const firstSkill = list.findIndex((c) => c.kind === 'skill')
    const lastAction = list.map((c) => c.kind).lastIndexOf('action')
    expect(lastAction).toBeLessThan(firstSkill)
  })

  it('没有在途流式时不给 /stop', () => {
    expect(buildSlashCommands({ skills }).some((c) => c.id === 'stop')).toBe(false)
    expect(buildSlashCommands({ skills, canStop: true }).some((c) => c.id === 'stop')).toBe(true)
  })

  it('引擎不支持会话级换模型时不给 /model', () => {
    expect(buildSlashCommands({ skills }).some((c) => c.id === 'model')).toBe(false)
    expect(
      buildSlashCommands({ skills, canSwitchModel: true }).some((c) => c.id === 'model'),
    ).toBe(true)
  })

  it('已经在新任务页时不给 /new', () => {
    expect(buildSlashCommands({ skills, isNewView: true }).some((c) => c.id === 'new')).toBe(false)
  })

  it('技能带上 slug、中文名与简介', () => {
    const wr = buildSlashCommands({ skills }).find((c) => c.id === 'weekly-report')
    expect(wr).toMatchObject({ name: '写周报', desc: '汇总本周进展', kind: 'skill' })
  })
})

describe('buildEngineSlashCommands', () => {
  const engine = [
    { name: 'clear', description: 'Clear the conversation context', category: 'conversation' },
    { name: 'weekly-report', description: '写周报', category: 'skill' },
    { name: 'compact', description: 'Compact the context', category: 'conversation' },
  ]

  it('引擎报什么就列什么，不掺平台自己的命令', () => {
    const list = buildEngineSlashCommands(engine)
    expect(list.map((c) => c.id).sort()).toEqual(['clear', 'compact', 'weekly-report'])
    // /new /stop 是引擎的名字，平台不能再塞一份进来跟它撞
    expect(list.some((c) => c.id === 'new' || c.id === 'stop')).toBe(false)
  })

  it('一律标成 engine —— 发送时原样透传，不走展开', () => {
    expect(buildEngineSlashCommands(engine).every((c) => c.kind === 'engine')).toBe(true)
  })

  it('技能排到后面，分组标题才连得起来', () => {
    const kinds = buildEngineSlashCommands(engine).map((c) => c.category)
    expect(kinds).toEqual(['conversation', 'conversation', 'skill'])
  })

  it('容忍带前导斜杠的 name，丢掉空的', () => {
    const list = buildEngineSlashCommands([
      { name: '/clear' },
      { name: '' },
      { name: 'ok' },
    ])
    expect(list.map((c) => c.id)).toEqual(['clear', 'ok'])
  })

  it('技能类给技能图标，其余给命令图标', () => {
    const list = buildEngineSlashCommands(engine)
    expect(list.find((c) => c.id === 'weekly-report')?.icon).toBe('Skill')
    expect(list.find((c) => c.id === 'clear')?.icon).toBe('Terminal')
  })
})

describe('shouldUseEngineCommands', () => {
  it('引擎报了命令就用引擎的', () => {
    expect(shouldUseEngineCommands({ native: true, commands: [{ name: 'clear' }] })).toBe(true)
  })

  it('引擎不认斜杠就走兜底', () => {
    expect(shouldUseEngineCommands({ native: false, commands: [] })).toBe(false)
  })

  it('报了空清单也走兜底 —— 否则打 / 什么都不弹，连技能补全都没了', () => {
    expect(shouldUseEngineCommands({ native: true, commands: [] })).toBe(false)
  })
})

describe('slashGroupLabel', () => {
  it('引擎命令按 category 分组', () => {
    const [conversation, skill] = buildEngineSlashCommands([
      { name: 'clear', category: 'conversation' },
      { name: 'wr', category: 'skill' },
    ])
    expect(slashGroupLabel(conversation)).toBe('命令')
    expect(slashGroupLabel(skill)).toBe('技能')
  })

  it('兜底路径按 kind 分组', () => {
    const list = buildSlashCommands({ skills })
    expect(slashGroupLabel(list.find((c) => c.kind === 'action')!)).toBe('命令')
    expect(slashGroupLabel(list.find((c) => c.kind === 'skill')!)).toBe('技能')
  })
})

describe('filterSlashCommands', () => {
  const list = buildSlashCommands({ skills })

  it('空查询词返回全部', () => {
    expect(filterSlashCommands(list, '')).toHaveLength(list.length)
  })

  it('按 slug 匹配', () => {
    expect(filterSlashCommands(list, 'wee').map((c) => c.id)).toEqual(['weekly-report'])
  })

  it('按中文名匹配', () => {
    expect(filterSlashCommands(list, '周报').map((c) => c.id)).toEqual(['weekly-report'])
  })

  it('大小写不敏感', () => {
    expect(filterSlashCommands(list, 'WEEKLY').map((c) => c.id)).toEqual(['weekly-report'])
  })
})

describe('matchActionCommand', () => {
  const list = buildSlashCommands({ skills, canStop: true })

  it('整条输入就是动作命令时命中', () => {
    expect(matchActionCommand('/stop', list)?.id).toBe('stop')
    expect(matchActionCommand('  /stop  ', list)?.id).toBe('stop')
  })

  it('技能命令不算动作 —— 它要发出去', () => {
    expect(matchActionCommand('/weekly-report', list)).toBeNull()
  })

  it('后面跟了参数就不算（那是要发的一句话）', () => {
    expect(matchActionCommand('/stop 一下', list)).toBeNull()
  })

  it('普通消息不命中', () => {
    expect(matchActionCommand('停一下', list)).toBeNull()
    expect(matchActionCommand('/', list)).toBeNull()
  })
})

describe('expandSlashMessage', () => {
  it('带参数时展开成任务指令', () => {
    expect(expandSlashMessage('/weekly-report 这周做了 A 和 B', skills)).toBe(
      '使用「写周报」技能完成以下任务：这周做了 A 和 B',
    )
  })

  it('不带参数时只点名技能', () => {
    expect(expandSlashMessage('/weekly-report', skills)).toBe('使用「写周报」技能。')
  })

  it('参数跨行也照收', () => {
    expect(expandSlashMessage('/code-review 第一行\n第二行', skills)).toBe(
      '使用「代码评审」技能完成以下任务：第一行\n第二行',
    )
  })

  it('认不出的斜杠命令原样返回，留给引擎自己的原生命令', () => {
    expect(expandSlashMessage('/compact', skills)).toBe('/compact')
  })

  it('斜杠不在开头的普通消息一个字都不动', () => {
    expect(expandSlashMessage('请把文件放到 /root 下', skills)).toBe('请把文件放到 /root 下')
  })

  it('普通消息原样返回', () => {
    expect(expandSlashMessage('帮我写个周报', skills)).toBe('帮我写个周报')
  })
})
