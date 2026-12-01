// slashCommands.ts — 聊天输入框的斜杠命令：token 检测、候选构造、发送前展开
//
// 两条路，取决于引擎认不认斜杠（读引擎源码得出，见 docs/聊天输入斜杠命令.md 的能力矩阵）：
//
// - **native**（qwenpaw / dataagent）：候选来自引擎自报的清单，命令文本**原样透传**，
//   平台不解释也不拦截。这两个引擎在主通路上就 dispatch 斜杠命令，QwenPaw 连
//   `/<技能名>` 都原生支持（直接读 SKILL.md 注入上下文）——平台再插一手只会把它绕开，
//   还会跟引擎的 `/new` `/stop` 撞名。
// - **兜底**（openclaw / hermes，尚无源码依据）：命令语义由平台承担 —— 动作命令在前端
//   就地执行、根本不发出去，技能命令在发送前展开成普通中文提示词，引擎收到的是它本来
//   就懂的文本。
import type { PluginPick, SlashCommand } from './data'

/** 光标前那个 `/token` 在原文里的位置与已输入的查询词。 */
export interface SlashToken {
  /** `/` 本身在原文中的下标。 */
  start: number
  /** `/` 之后到光标之间的文本，可能为空串（刚打完 `/`）。 */
  query: string
}

/** 技能命令的 token 与内置命令一样只收这套字符，与后端 `_SAFE_SKILL_NAME` 对齐。 */
const TOKEN_CHARS = /^[A-Za-z0-9_-]*$/

/**
 * 检测光标前的斜杠命令 token，命中返回位置与查询词，否则返回 null。
 *
 * **只认开头的斜杠**。`@` 补全可以拿 `lastIndexOf('@')` 满篇找，因为中文语境里很少
 * 自然打出 `@`；`/` 不是——路径（`放到 /root 下`）、日期（`9/7 之前`）、分数、URL 全
 * 带斜杠，满篇找会让面板在正常打字时反复乱弹。命令本来也只出现在消息开头。
 */
export function detectSlashToken(value: string, caret: number): SlashToken | null {
  const start = value.search(/\S/)
  if (start === -1 || value[start] !== '/') return null
  // 光标停在斜杠自己或它前面时不算 —— 那时用户还没开始写命令。
  if (caret <= start) return null
  const query = value.slice(start + 1, caret)
  if (!TOKEN_CHARS.test(query)) return null
  return { start, query }
}

/** 由 Composer 自己消费的动作 id（打开它内部的 popover），不回调外层。 */
export const COMPOSER_LOCAL_ACTIONS = new Set(['skills', 'model', 'perm'])

export interface BuildSlashOptions {
  /** 当前上下文智能体已安装且已启用的技能。 */
  skills: PluginPick[]
  /** 有在途流式输出（才给 `/stop`）。 */
  canStop?: boolean
  /** 引擎支持会话级换模型（才给 `/model`）。 */
  canSwitchModel?: boolean
  /** 正停在新任务页（此时 `/new` 无意义）。 */
  isNewView?: boolean
}

/**
 * 拼出当前上下文可用的候选：内置动作命令在前，技能命令在后。
 *
 * 按可用性过滤而不是禁用置灰 —— 面板是个几行高的列表，摆一堆点不动的条目只会让人
 * 多翻两下。
 */
export function buildSlashCommands({
  skills,
  canStop,
  canSwitchModel,
  isNewView,
}: BuildSlashOptions): SlashCommand[] {
  const out: SlashCommand[] = []
  if (!isNewView) {
    out.push({ id: 'new', name: '新建会话', desc: '与这位员工另起一段对话', icon: 'NewMsg', kind: 'action' })
  }
  if (canStop) {
    out.push({ id: 'stop', name: '停止当前回复', desc: '打断正在进行的这一轮', icon: 'Stop', kind: 'action' })
  }
  out.push({ id: 'skills', name: '查看技能', desc: '这位员工装了哪些技能', icon: 'Skill', kind: 'action' })
  if (canSwitchModel) {
    out.push({ id: 'model', name: '切换模型', desc: '换模型与思考强度', icon: 'Model', kind: 'action' })
  }
  out.push({ id: 'perm', name: '审批级别', desc: '调整工具调用要不要我确认', icon: 'Shield', kind: 'action' })
  for (const s of skills) {
    out.push({ id: s.id, name: s.name, desc: s.desc, icon: s.icon, kind: 'skill' })
  }
  return out
}

/** 引擎自报的一条命令（`GET /instances/{id}/commands` 的元素）。 */
export interface EngineCommand {
  name: string
  description?: string
  category?: string
}

/**
 * native 路径的候选：**引擎报什么就列什么**，平台不增不删。
 *
 * 不往里塞平台自己的 `/new` `/stop` —— 这两个名字引擎都有，塞进来就是同名却被前端
 * 吃掉：用户打 `/new` 以为清了上下文，引擎侧一动没动。至于「打开模型 / 技能 / 权限
 * 面板」，工具栏上本来就有按钮，不必挤进命令命名空间跟引擎抢名字。
 */
export function buildEngineSlashCommands(commands: EngineCommand[]): SlashCommand[] {
  const out: SlashCommand[] = []
  for (const c of commands) {
    const id = (c.name || '').replace(/^\//, '')
    if (!id) continue
    const category = c.category || ''
    out.push({
      id,
      name: id,
      desc: c.description || undefined,
      icon: category === 'skill' ? 'Skill' : 'Terminal',
      kind: 'engine',
      category,
    })
  }
  // 技能排到后面，让分组标题连续 —— 渲染时是按「与前一条不同组就插标题」画的。
  return out.sort((a, b) => Number(a.category === 'skill') - Number(b.category === 'skill'))
}

/**
 * 该列引擎报的命令，还是退回平台兜底。
 *
 * **空清单必须退回兜底。** 照着列成空的，用户打 `/` 什么都不弹 —— 比没这功能还糟，
 * 连兜底的技能补全都一起没了。真支持的引擎不会报空（QwenPaw 光内置会话命令就有
 * 十几条），报空只会是调不通、或这条会话还没在引擎侧落地，那正是该走兜底的时候。
 */
export function shouldUseEngineCommands(
  engine: { native: boolean; commands: unknown[] },
): boolean {
  return engine.native && engine.commands.length > 0
}

/** 候选在面板里的分组标题。 */
export function slashGroupLabel(cmd: SlashCommand): string {
  if (cmd.kind === 'skill') return '技能'
  if (cmd.kind === 'engine') return cmd.category === 'skill' ? '技能' : '命令'
  return '命令'
}

/** 按查询词过滤候选：id 与展示名都参与匹配（技能的 slug 是英文，中文名才好找）。 */
export function filterSlashCommands(commands: SlashCommand[], query: string): SlashCommand[] {
  const q = query.trim().toLowerCase()
  if (!q) return commands
  return commands.filter(
    (c) => c.id.toLowerCase().includes(q) || c.name.toLowerCase().includes(q),
  )
}

/**
 * 输入框内容整体就是一条动作命令时返回它，否则 null。
 *
 * 面板开着时回车走的是「选中候选」那条路，这里兜的是另一种：用户 Esc 关掉面板、或者
 * 直接把 `/stop` 粘贴进来再回车。少了这一层，`/stop` 会被当普通消息发给 AI 员工。
 */
export function matchActionCommand(text: string, commands: SlashCommand[]): SlashCommand | null {
  const t = text.trim()
  if (!t.startsWith('/')) return null
  const id = t.slice(1)
  if (!TOKEN_CHARS.test(id) || !id) return null
  return commands.find((c) => c.kind === 'action' && c.id === id) ?? null
}

/**
 * 发送前把开头的技能 token 展开成明确的中文指令。
 *
 *     /weekly-report 这周做了 A   →  使用「写周报」技能完成以下任务：这周做了 A
 *     /weekly-report              →  使用「写周报」技能。
 *
 * 认不出的 `/xxx` **原样返回**，不吞不报错：万一哪个引擎真有自己的原生命令，这条路
 * 得给它留着。
 */
export function expandSlashMessage(text: string, skills: PluginPick[]): string {
  const m = /^\s*\/([A-Za-z0-9_-]+)(?:\s+([\s\S]*))?$/.exec(text)
  if (!m) return text
  const skill = skills.find((s) => s.id === m[1])
  if (!skill) return text
  const rest = (m[2] ?? '').trim()
  return rest
    ? `使用「${skill.name}」技能完成以下任务：${rest}`
    : `使用「${skill.name}」技能。`
}
