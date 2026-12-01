// data.ts — AgentOS-CC 的 mock 数据（移植自 handoff 的 data.jsx）
//
// 本期为 UI/UX 复刻，使用静态 mock。下一阶段接入现有 StaffOS 后端时的
// 实体映射：
//   - Agent（AI 员工 / 智能体） → BindableInstance（/workbench/available-instances）
//   - Conversation（会话）       → WorkbenchSession（/workbench/sessions）
//   - Skill（插件·技能）         → availableSkills（/workbench/available-skills，技能市场，slug/category）
//   - Mcp（插件·MCP）            → 按实例管理，见 AgentEditPanel McpTab
//   - Model（模型）              → availableModels（/workbench/available-models）
//   - Team（团队） → Workspace（工作区）
//   - 渠道                       → 现有飞书 / 企业微信 channel（本期占位页）
//   - SideTask/Artifact/File     → 会话产物（已有 artifacts-drawer 契约）
import type { IconName } from './icons'

export interface ModelOption {
  id: string
  name: string
  desc: string
  tag: string
}

export interface AgentTask {
  t: string
  d: string
}

/** AI 员工的对话可用性。取值与后端 connection-status 一致。 */
export type AgentAvailability = 'unknown' | 'ready' | 'connecting' | 'offline'

export interface Agent {
  id: string
  name: string
  tagline: string
  icon: IconName
  bg: string
  fg: string
  /** 真实实例头像 URL（mock 数据无此字段，回退到 icon 字形）。 */
  avatarUrl?: string
  desc: string
  /** 沟通风格（专业/友好/创意/简洁/随意/专家），来自实例 agent_style。 */
  style?: string
  /** 组织内共享而来的员工（my_role=guest）：可对话、可查看配置，不可修改。 */
  readOnly?: boolean
  /** 该员工已开启组织内共享（自己有编辑权时也会为 true）。 */
  shared?: boolean
  /** 该员工已开启自动路由：平台可以把用户描述的目标自动派给它。 */
  autoDispatch?: boolean
  /** 当前用户在该员工上的角色（admin / editor / viewer / guest）。 */
  role?: string
  /** 工作引擎标识（openclaw / qwenpaw / hermes），决定核心文件所在目录与文件名。 */
  runtime?: string
  /** 平台下发的内置员工。 */
  isBuiltin?: boolean
  /** 通用助手本体：左栏「我的助理」下的固定项，dispatch 会话都归它名下。 */
  isGeneralAssistant?: boolean
  /** 隧道已连接（左栏「我的助理」那一行的在线点）。 */
  online?: boolean
  /**
   * 现在能不能跟它对话。来自后端 connection-statuses（与会话内锁输入框同源）：
   * ready 可对话 / connecting 正在启动，稍等 / offline 现在发消息一定失败 /
   * unknown 还没探到，不画状态点。
   */
  availability?: AgentAvailability
  builtin: string[]
  tasks: AgentTask[]
}

export interface Conversation {
  id: string
  agent: string
  title: string
  last: string
  time: string
  active?: boolean
  /**
   * 统一工作入口的任务会话（不绑实例）。它归在通用助手名下，但「保存为群组」这类
   * 只对调度会话成立的动作要认这一位 —— 认 `agent === 通用助手` 会把用户跟助手的
   * 普通单聊也算进去。
   */
  dispatch?: boolean
  /** 这条会话升级出来的协作群 id。非空时行上打群聊角标，点它直接进群。 */
  groupWorkspaceId?: string | null
  /** 最后一条消息的 ISO 时间，用于侧边栏统一排序。无消息时为 null。 */
  lastMessageAt?: string | null
  /** 会话创建时间的 ISO 时间。刚建好还没有消息时靠它兜底排序。 */
  createdAt?: string | null
  /** 后端报的「还有 run 没收尾」。任务列表据此在刷新后仍认得出哪条在跑。 */
  running?: boolean
}

export interface Team {
  id: string
  name: string
  role: string
  members: string[]
  desc: string
}

export type MessageBlock =
  | { type: 'text'; text: string }
  | { type: 'tool'; name: string; detail: string; state: 'done' | 'running' }
  | { type: 'list'; items: string[] }

export type ChatMessageData =
  | { role: 'user'; text: string }
  | { role: 'agent'; agent: string; blocks: MessageBlock[] }

export interface SideTask {
  id: string
  title: string
  state: 'done' | 'running' | 'queued'
  pct: number
  time: string
  meta: string
  /** 子步骤。主任务是用户提的那件事，智能体自己的拆解收在这一层里。 */
  children?: SideTask[]
}

export interface Artifact {
  id: string
  title: string
  kind: 'doc' | 'sheet' | 'image'
  icon: IconName
  meta: string
  preview: string
  /** 可下载链接（沙箱文件产物有值；纯展示型产物为空）。 */
  href?: string
}

export interface SideFile {
  id: string
  name: string
  size: string
  type: string
  by: string
  /** 可下载链接（agent 生成的文件有值；用户附件暂为空）。 */
  href?: string
}

export interface Skill {
  id: string
  name: string
  icon: IconName
  desc: string
  on: boolean
}

export interface PluginPick {
  id: string
  name: string
  icon: IconName
  mcp?: boolean
  /** 技能简介，斜杠命令面板拿它当副标题。 */
  desc?: string
}

/** 输入框里 `/` 唤起的一条候选。逻辑见 `slashCommands.ts`。 */
export interface SlashCommand {
  /** 输入 token，不含前导斜杠：`new` / `weekly-report`。 */
  id: string
  /** 展示名，技能用中文名。 */
  name: string
  desc?: string
  icon: IconName
  /**
   * - `engine` — 引擎自报的命令，选中插入 token，发送时**原样透传**，平台不解释。
   * - `action` / `skill` — 兜底路径专用（引擎不认斜杠时）：前者选中即执行、不发出去，
   *   后者发送前展开成中文指令。
   */
  kind: 'action' | 'skill' | 'engine'
  /** 引擎给的分类（`conversation` / `skill` / …），只用来分组与选图标。 */
  category?: string
}

export const MODELS: ModelOption[] = [
  { id: 'auto', name: 'Auto', desc: '按任务自动择优', tag: '推荐' },
  { id: 'deepseek', name: 'DeepSeek', desc: '深度推理 · 复杂任务', tag: '' },
  { id: 'qwen', name: 'Qwen3.6-35B-A3B', desc: '高吞吐 · 通用对话', tag: '' },
]

// subtle near-monochrome avatar tints
export const AGENTS: Agent[] = [
  {
    id: 'staffos',
    name: '安全助手',
    tagline: '安全运营 · 威胁分析',
    icon: 'Shield',
    bg: '#e7eaf0',
    fg: '#2a3340',
    desc: '面向安全团队的 AI 同事，负责告警分诊、威胁狩猎、情报检索与值班周报。',
    builtin: ['网页搜索', '终端命令', '数据库查询'],
    tasks: [
      { t: '分诊今日告警', d: '拉取 SIEM 高危告警并按可信度排序、给出处置建议' },
      { t: '排查可疑登录', d: '分析异地/异常时间登录，关联资产与历史行为' },
      { t: '检索 CVE 情报', d: '针对在用组件检索最新漏洞与可利用情况' },
      { t: '生成安全周报', d: '汇总本周事件、趋势与待办，导出可分享文档' },
    ],
  },
  {
    id: 'coder',
    name: '编程助手',
    tagline: '代码生成 · 审查 · 调试',
    icon: 'Code',
    bg: '#e9ece9',
    fg: '#33402f',
    desc: '结对编程伙伴，负责代码评审、单测补全、重构与报错定位。',
    builtin: ['代码执行', '文件读写', '网页搜索'],
    tasks: [
      { t: '代码审查', d: '审查当前 PR 的安全与可维护性问题并给出修改建议' },
      { t: '补全单元测试', d: '为指定模块生成高覆盖率单测并运行' },
      { t: '重构函数', d: '在不改变行为的前提下拆分长函数、降低复杂度' },
      { t: '解释报错', d: '粘贴堆栈，定位根因并给出最小修复' },
    ],
  },
  {
    id: 'ops',
    name: '运维助手',
    tagline: '部署 · 监控 · 故障排查',
    icon: 'Server',
    bg: '#efece6',
    fg: '#473f33',
    desc: 'SRE 助手，负责发布编排、指标分析、容量规划与故障应急。',
    builtin: ['终端命令', '数据库查询', '文件读写'],
    tasks: [
      { t: '排查服务异常', d: '结合日志与指标定位 5xx 升高的根因' },
      { t: '编写部署脚本', d: '为指定服务生成蓝绿发布的流水线脚本' },
      { t: '分析监控指标', d: '解读 CPU/内存/延迟曲线，给出扩容建议' },
      { t: '生成巡检清单', d: '输出今日值班巡检项与健康检查命令' },
    ],
  },
]

export const agentById = (id: string): Agent | undefined => AGENTS.find((a) => a.id === id)

// conversations grouped by agent
export const CONVERSATIONS: Conversation[] = [
  { id: 'c1', agent: 'staffos', title: '可疑登录排查', last: '已定位 3 个异常会话…', time: '10:24', active: true },
  { id: 'c2', agent: 'staffos', title: '本周安全态势周报', last: '周报已生成并导出', time: '昨天' },
  { id: 'c3', agent: 'staffos', title: '钓鱼邮件研判', last: '判定为高风险，建议封禁', time: '周一' },
  { id: 'c4', agent: 'coder', title: '重构鉴权中间件', last: '已拆分为 4 个函数', time: '11:02' },
  { id: 'c5', agent: 'coder', title: '修复 CI 失败', last: '缺少依赖锁文件', time: '昨天' },
  { id: 'c6', agent: 'ops', title: 'K8s 节点 NotReady', last: 'kubelet 证书过期', time: '09:48' },
  { id: 'c7', agent: 'ops', title: '连接池告警', last: '建议上调 max_conn', time: '周二' },
]

export const TEAMS: Team[] = [
  { id: 't1', name: '安全应急小组', role: 'Owner', members: ['staffos', 'ops', 'coder'], desc: '重大事件的跨职能应急编队' },
  { id: 't2', name: '发布护航', role: 'Co', members: ['coder', 'ops'], desc: '发布窗口期的联合值守' },
]

// ── chat content for active conversation (c1) ──
export const MESSAGES: ChatMessageData[] = [
  { role: 'user', text: '帮我看下今早 7 点到 9 点的可疑登录，重点是异地和非常用设备。' },
  {
    role: 'agent',
    agent: 'staffos',
    blocks: [
      { type: 'text', text: '好的，我从 SIEM 拉取了 07:00–09:00 的认证日志，并与近 30 天的基线做了关联。' },
      { type: 'tool', name: '数据库查询', detail: 'auth_logs · 1,284 行 · 218ms', state: 'done' },
      { type: 'tool', name: '网页搜索', detail: 'IP 信誉 · 3 个来源', state: 'done' },
      { type: 'text', text: '共发现 **3 个**值得关注的会话，已按可信度排序：' },
      {
        type: 'list',
        items: [
          '**账号 li.wei** — 新加坡 IP，首次出现的设备指纹，触发不可能旅行规则（高危）',
          '**账号 svc-deploy** — 凌晨密集失败后成功，疑似凭据填充（中危）',
          '**账号 zhang.m** — 异地但属常用差旅城市，行为一致（低危，建议忽略）',
        ],
      },
      { type: 'text', text: '我已生成处置建议，并把详情整理到右侧产物面板。需要我直接为前两个账号发起二次验证吗？' },
    ],
  },
]

// ── per-conversation sidebar content ──
export const SIDE_TASKS: SideTask[] = [
  { id: 'k1', title: '关联登录日志与资产', state: 'done', pct: 100, time: '10:21', meta: '1,284 条记录' },
  { id: 'k2', title: 'IP 信誉与情报富化', state: 'done', pct: 100, time: '10:22', meta: '3 个来源' },
  { id: 'k3', title: '生成处置建议草案', state: 'running', pct: 64, time: '进行中', meta: '预计 30s' },
  { id: 'k4', title: '起草值班通报', state: 'queued', pct: 0, time: '排队中', meta: '依赖上一步' },
]

export const SIDE_ARTIFACTS: Artifact[] = [
  {
    id: 'a1',
    title: '可疑登录分析.md',
    kind: 'doc',
    icon: 'Doc',
    meta: 'Markdown · 2.1 KB',
    preview:
      '## 摘要\n07:00–09:00 共 1,284 次认证，异常 3 起。\n\n- li.wei：不可能旅行（高危）\n- svc-deploy：疑似凭据填充（中危）\n…',
  },
  {
    id: 'a2',
    title: '处置建议.xlsx',
    kind: 'sheet',
    icon: 'File',
    meta: '表格 · 4 行 × 5 列',
    preview:
      '账号 | 风险 | 动作 | 负责人 | SLA\nli.wei | 高 | 强制二次验证 | 安全值班 | 15m\nsvc-deploy | 中 | 临时封禁 | 运维 | 1h',
  },
  { id: 'a3', title: '登录地理分布.png', kind: 'image', icon: 'Image', meta: '图片 · 1280×720', preview: '' },
]

export const SIDE_FILES: SideFile[] = [
  { id: 'f1', name: 'siem_auth_0700-0900.csv', size: '812 KB', type: 'CSV', by: '你 · 10:19' },
  { id: 'f2', name: 'asset_inventory.json', size: '146 KB', type: 'JSON', by: '你 · 10:19' },
  { id: 'f3', name: 'ip_reputation.txt', size: '9 KB', type: 'TXT', by: '安全助手 · 10:22' },
]

// ── skills (通用技能) ──
export const SKILLS: Skill[] = [
  { id: 's_web', name: '网页搜索', icon: 'Globe', desc: '实时检索互联网公开信息并引用来源', on: true },
  { id: 's_term', name: '终端命令', icon: 'Terminal', desc: '在受控沙箱中执行 Shell 命令', on: true },
  { id: 's_code', name: '代码执行', icon: 'Code', desc: '运行 Python / Node 片段并返回结果', on: true },
  { id: 's_file', name: '文件读写', icon: 'Folder', desc: '读取、解析与生成本地文件', on: true },
  { id: 's_db', name: '数据库查询', icon: 'Server', desc: '对接库执行只读 SQL 并富化数据', on: false },
  { id: 's_mail', name: '邮件收发', icon: 'Mail', desc: '草拟、发送与归类邮件', on: false },
  { id: 's_img', name: '图像生成', icon: 'Image', desc: '按描述生成与编辑图片', on: false },
]