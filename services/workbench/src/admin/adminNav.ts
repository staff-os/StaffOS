// adminNav.ts — 管理端左侧导航配置
// 定义各页面的菜单项、分组和图标映射。
// 图标使用 lucide-react（Workbench 已安装）。

import type { LucideIcon } from 'lucide-react'
import {
  Server,
  Package,
  GitBranch,
  BarChart3,
  Mail,
  Network,
  FolderLock,
  FolderKanban,
  ScrollText,
  Boxes,
  Container,
  LayoutDashboard,
  Bot,
  BookOpen,
  Clock,
  Building2,
  Users,
  MessageSquare,
  Workflow,
  Users2,
  Radar,
} from 'lucide-react'

export interface AdminNavItem {
  key: string
  label: string
  icon: LucideIcon
  group: string
}

export interface AdminNavGroup {
  label: string
  items: AdminNavItem[]
}

// 「必需技能」页随多租户一起下线：/orgs/{id}/required-genes 接口已随组织移除，
// 没有单租户下的等价数据源。「运维概览」换了口径重建，见 /platform-overview。
//
// 「规格预设」从这里下线（页面本身保留，可直链 /specs 访问）：统一宿主之后
// per-instance 规格不再是有意义的概念——智能体客居在共享容器里，不占独立的
// CPU/内存/存储。那套档位现在只剩一个消费者，就是宿主自己的规格，属于装完就
// 不再动的一次性配置，不该继续占日常管理的位置。
// 见 docs/统一宿主承载全部智能体方案.md §4.3。
export const adminNavGroups: AdminNavGroup[] = [
  {
    label: '总览',
    items: [
      { key: 'overview', label: '运维概览', icon: LayoutDashboard, group: '总览' },
    ],
  },
  {
    // 机构是组织架构（单位/部门 + 人员归属），不是租户 —— 业务资源仍走各自的成员制。
    // 后续与 ebp-gateway 集成后，这两页的数据由外部权威源同步而来。
    label: '组织与人员',
    items: [
      { key: 'organizations', label: '机构管理', icon: Building2, group: '组织与人员' },
      { key: 'users', label: '用户管理', icon: Users, group: '组织与人员' },
    ],
  },
  {
    label: '协作',
    items: [
      { key: 'projects', label: '项目', icon: FolderKanban, group: '协作' },
    ],
  },
  {
    label: 'AI 员工',
    items: [
      { key: 'agents', label: '智能体', icon: Bot, group: 'AI 员工' },
      { key: 'dispatch', label: '协作调度', icon: Users2, group: 'AI 员工' },
      { key: 'sops', label: 'SOP 流程', icon: Workflow, group: 'AI 员工' },
      { key: 'knowledge', label: '知识库', icon: BookOpen, group: 'AI 员工' },
      { key: 'schedules', label: '定时任务', icon: Clock, group: 'AI 员工' },
    ],
  },
  {
    label: '基础设施',
    items: [
      { key: 'clusters', label: '集群管理', icon: Server, group: '基础设施' },
      { key: 'registry', label: '镜像仓库', icon: Package, group: '基础设施' },
      { key: 'engine-versions', label: '引擎版本', icon: GitBranch, group: '基础设施' },
      { key: 'environments', label: '托管环境', icon: Container, group: '基础设施' },
      { key: 'runtime', label: '运行时平台', icon: Boxes, group: '基础设施' },
      { key: 'network', label: '网络路由', icon: Network, group: '基础设施' },
    ],
  },
  {
    label: '模型与 AI',
    items: [
      // 对话 / Embedding / Rerank 三类同属「配一个模型」这件事，合成一页、添加时选
      // 类型（参考 Dify）。散着放的结果是每加一类就有人忘了补入口 —— rerank 的后端
      // CRUD 齐全，却一直没有界面。
      { key: 'llm-keys', label: '模型服务', icon: Boxes, group: '模型与 AI' },
      { key: 'llm-usage', label: 'LLM 用量', icon: BarChart3, group: '模型与 AI' },
    ],
  },
  {
    label: '安全与运维',
    items: [
      { key: 'smtp', label: '邮件配置', icon: Mail, group: '安全与运维' },
      { key: 'files', label: '企业文件', icon: FolderLock, group: '安全与运维' },
      { key: 'sessions', label: '会话管理', icon: MessageSquare, group: '安全与运维' },
      // 与「审计日志」的分工：那边是平台写操作（谁改了什么配置），
      // 这边是智能体执行过程（这一轮调了哪些模型、跑了什么命令）。
      { key: 'traces', label: '日志审计', icon: Radar, group: '安全与运维' },
      { key: 'audit', label: '审计日志', icon: ScrollText, group: '安全与运维' },
    ],
  },
]

/** 扁平化所有菜单项，方便查找 */
export const allAdminItems: AdminNavItem[] = adminNavGroups.flatMap((g) => g.items)
