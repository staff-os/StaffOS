# AgentOS-CC — 前端设计系统规范

> 本文档描述前端的完整视觉与交互规范。**任何新页面/组件必须严格遵循本文件的 token、组件契约与代码约定**，以保证风格完全一致。

---

## 0. 设计理念

**近单色 + 功能色克制（near-monochrome, restrained functional color）**

1. **墨色为主**：界面 95% 由 `--ink-*` 灰阶与三层白/灰底构成。彩色**只用于状态语义**（成功/运行/信息/危险）与**唯一主色** `--accent`。
2. **线框而非阴影**：层级靠 `1px` 细边框 + 极浅背景切换表达；阴影只用于浮层（popover / modal / drawer）。
3. **等宽字承载数据**：ID、时间戳、token 数、参数、文件名、技术标签一律 `class="mono"`，正文用无衬线。
4. **密度偏紧**：控件高度 30/36/44，圆角 8–16，间距以 4 为基数。信息密但不拥挤。
5. **零装饰**：不用渐变背景（仅预览卡顶部一处极浅渐变）、不用 emoji、不用彩色图标堆叠、不画 SVG 插画。
6. **可折叠优先**：Agent 的思考、工具调用、技能调用等过程信息默认折叠，用户按需展开——保持主线对话干净。

---

## 1. 设计 Token（`:root`，定义于 `index.html`）

### 1.1 墨色阶（文字与图标）

| Token | 值 | 用途 |
|---|---|---|
| `--ink-900` | `#111827` | 主标题、正文、强调文字 |
| `--ink-700` | `#374151` | 次级正文、表单 label、列表项 |
| `--ink-600` | `#4b5563` | 图标默认色、quiet 按钮文字 |
| `--ink-500` | `#6b7280` | 辅助说明、未选中导航项 |
| `--ink-400` | `#9ca3af` | 时间戳、占位符、meta、最弱文字 |
| `--ink-300` | `#cbd1d9` | 分隔符号（`/`）、hover 边框 |

**规则**：正文永不低于 `--ink-700`；`--ink-400` 只用于 ≤12.5px 的 meta 文字。

### 1.2 面/线/交互底

| Token | 值 | 用途 |
|---|---|---|
| `--panel` | `#ffffff` | 卡片、浮层、内容区背景 |
| `--canvas` | `#fafafa` | 页面最外层背景、预览侧栏底 |
| `--rail` | `#fbfbfa` | 左侧栏（暖灰）、代码块底 |
| `--hover` | `#f4f4f3` | hover 态背景 |
| `--active` | `#ededec` | 选中/激活态背景 |
| `--line` | `#ececec` | 结构分隔线（区块之间、header/footer） |
| `--line-2` | `#e3e4e7` | 组件边框（卡片、输入框、按钮） |

**规则**：`--line` 用于**布局分隔**，`--line-2` 用于**组件描边**，不可混用。

### 1.3 主色

| Token | 值 | 用途 |
|---|---|---|
| `--accent` | `#D77757` （赤陶橙） | primary 按钮、团队图标块、品牌标记 |
| `--accent-ink` | `#ffffff` | 主色上的文字 |

**规则**：`--accent` 由 JS 运行时覆写（见 §7），组件内**必须写 `var(--accent)`**，不可硬编码色值。主色**只出现在**：primary 按钮、品牌 Mark、团队 22px 图标块。禁止用于文字色、边框强调、图表。

### 1.4 功能状态色（仅状态，不作装饰）

| 语义 | 前景 | 底色 | 用途 |
|---|---|---|---|
| 成功 ok | `--ok` `#3f8f5b` | `--ok-bg` `#eaf3ed` | 已完成、开关开启、已启用计数、推荐标签、在线点 |
| 运行 run | `--run` `#b07c2a` | `--run-bg` `#f6efe1` | 执行中、排队中 |
| 信息 info | `--info` `#41607f` | `--info-bg` `#eaeff4` | 问题分类标签、中性提示 |
| 危险 danger | `--danger` `#a8473f` | — | 删除项、必填星号（`#c0392b`） |

### 1.5 圆角

| Token / 值 | 用途 |
|---|---|
| `4–6px` | 微标签（Badge、Beta、tag） |
| `8px` | MenuItem、列表按钮 |
| `--radius-sm` `9px` | Btn、Rail 导航项 |
| `10px` | 输入框、图标块(36–38px)、代码块 |
| `--radius` `12px` | Popover、文件预览框、卡片小号 |
| `13–14px` | 工具/技能/模型卡片 |
| `16px` | Modal、预览卡 |
| `999px` | 胶囊 chip（风格/头像风格选择）、开关 |
| `50%` | 圆形头像、单选圆点、状态点 |

**规则**：容器越大圆角越大；同层级组件圆角必须一致。

### 1.6 阴影（仅浮层）

```
--shadow-sm: 0 1px 2px rgba(17,24,39,.05)                                    /* 预览卡 */
--shadow-md: 0 6px 24px -8px rgba(17,24,39,.18), 0 2px 6px -2px rgba(17,24,39,.08)  /* Popover */
--shadow-lg: 0 24px 60px -16px rgba(17,24,39,.30), 0 8px 20px -8px rgba(17,24,39,.14) /* Modal / Drawer */
```
primary 按钮可加 `0 2px 6px -1px rgba(63,143,91,.45)`（同色系 45% 投影）。**普通卡片不加阴影**，用边框。

### 1.7 尺寸变量

```
--rail-w: 268px   /* 左侧栏 */
--side-w: 340px   /* 会话右侧产物栏（classic） */
```

---

## 2. 字体与排版

```
--font-sans: "IBM Plex Sans", "IBM Plex Sans SC", -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif;
--font-mono: "IBM Plex Mono", ui-monospace, "SFMono-Regular", Menlo, monospace;
```
Google Fonts 引入权重：Sans `400;500;600;700`、Mono `400;500;600`、Sans SC `400;500;600;700`。

`.mono` 工具类自带 `font-feature-settings: "tnum" 1`（等宽数字）。

### 2.1 字号阶梯（px，非 rem）

| 场景 | 字号 | 字重 | 颜色 |
|---|---|---|---|
| Modal 主标题 / 页面标题 | 19 | 700 | `--ink-900` |
| 区块标题（用户信息、Core Files） | 16 | 700 | `--ink-900` |
| 预览卡名称 | 17 | 700 | `--ink-900` |
| 对话正文 | 15 | 400 | `--ink-900` |
| 卡片标题 / 导航项 / 输入值 | 14–14.5 | 600 / 500 | `--ink-900` |
| 表单 label / 折叠行 / 按钮 | 13–13.5 | 600 / 500 | `--ink-700` / `--ink-500` |
| 卡片描述 / 参数说明 | 12.5 | 400 | `--ink-400` |
| meta / 时间戳 / 工具串 | 11.5–12 | 400 | `--ink-400` |
| Badge / Beta 标签 | 10–11 | 500–600 | 按语义 |

### 2.2 行高

正文段落 `1.7`；列表项 `1.6`；折叠详情 `1.7–1.75`；代码块 `1.65`；等宽代码 `1.8`；标题 `1.1–1.2`。

### 2.3 字重

只用 `400 / 500 / 600 / 700`。**不用 300、不用 800+**。选中态导航从 500 → 600（不是 700）。

### 2.4 加粗行内语法

对话文本支持 `**粗体**`，由 `RichText` 组件解析为 `<strong style={{fontWeight:600}}>`（注意是 600 不是 bold）。

---

## 3. 布局架构

```
body (overflow:hidden, #root height:100vh)
└── flex row, height:100%
    ├── <Rail>            width: var(--rail-w) = 268px（折叠 52），bg --rail, borderRight 1px --line
    │   ├── 品牌行 + 项目切换器
    │   ├── nav 主菜单     分组标题（11.5/600/--ink-400）+ 菜单项，padding 4px 10px 6px
    │   ├── 智能体 / 群组   下划线标签（2px --ink-900）+ 新建/搜索行
    │   ├── 滚动区         选中态 --active 的挑人列表（智能体或群组）
    │   └── footer        当前用户一行，管理端/退出登录收在它的 Popover 里
    ├── <TaskListColumn>  width 292, bg --canvas, borderRight 1px --line
    │   ├── 头部          选中智能体头像 + 名字 + 管理
    │   ├── 计数行        N 个任务 + 新建
    │   └── 滚动区        该员工名下的会话卡（选中态白底 + 1px --line-2 + shadow-sm）
    └── 主内容区 flex:1, minWidth:0, bg --panel/--canvas
        ├── 顶栏          padding 0 20px, height ~56px, borderBottom 1px --line
        ├── 内容滚动区     overflowY:auto，居中列 maxWidth 640–820px
        └── composer      底部输入区
```

**硬性规则**
- 每个 flex 子项若含文字必须写 `minWidth: 0`（防溢出）。
- 固定尺寸元素写 `flex: "none"`。
- 只有内容区可滚动，`body` 永远 `overflow: hidden`。
- 内容列最大宽度：`classic` 侧栏开 760 / 关 820；`wide` 640。
- 左栏只负责「挑人」，会话不在里面：挑中的智能体名下的任务由 `TaskListColumn` 那一栏列。
  群组没有这一栏 —— 一个群就是一个群聊会话，列表里只会有它自己。

### 3.1 会话右侧栏三种形态（`chatLayout`）

| 值 | 行为 |
|---|---|
| `classic` | 停靠，宽 `--side-w` 340px，`borderLeft 1px --line` |
| `wide` | 停靠，宽 440px，默认显示产物 tab |
| `drawer` | **默认值** — 浮层抽屉，`position:absolute`，遮罩 `rgba(17,24,39,.18)` + `zIndex 40`，面板 `--shadow-lg` |

### 3.2 智能体市场（`agentos/market/`）

四类智能体资源收在一页，自带一个类别栏：

```
<MarketView>  flex row, bg #fff
├── nav 类别栏   width 226, flex:none, bg --canvas, borderRight 1px --line
│                技能 / MCP 连接 / SOP 流程 / 知识库，选中态 --active
└── 内容区       flex:1, minWidth:0
    ├── PaneHeader  标题 + 一句话说明 + 右侧搜索框，borderBottom 1px --line
    └── 滚动区      卡片网格 minmax(320~340px, 1fr)，gap 12
```

**硬性规则**
- 这一页只讲「平台上有什么」，不做归属配置：新增 MCP、编排 SOP 分别在智能体编辑面板和管理端。
- MCP 栏列的是各智能体已配置的 MCP 聚合结果（`GET /workbench/mcp-servers`），不是可安装的目录 ——
  外部技能源（`SKILL_REGISTRIES`）那套协议只认技能，平台没有全局 MCP 目录。
- 技能安装必须先选人：技能按实例安装，市场页没有「当前智能体」上下文。

---

## 4. 组件契约

所有共享基元挂载在 `window.UI`（定义于 `components.jsx`），图标在 `window.Icon`，数据在 `window.NCB`。

### 4.1 `Btn({ variant, size, onClick, title, style })`

| size | 高 | 横 padding | 字号 |
|---|---|---|---|
| `sm` | 30 | 11 | 13 |
| `md` | 36 | 14 | 13.5 |
| `lg` | 44 | 18 | 14.5 |

| variant | 背景 | 文字 | 边框 | hover |
|---|---|---|---|---|
| `primary` | `--accent` | `#fff` | `--accent` | `brightness(1.15)` |
| `ghost` | transparent | `--ink-700` | `1px --line-2` | bg `--active` |
| `subtle` | `--hover` | `--ink-700` | transparent | bg `--active` |
| `quiet` | transparent | `--ink-600` | transparent | bg `--hover` |

统一 `borderRadius: 9`、`gap: 7`、`transition: all .14s ease`、`whiteSpace: nowrap`、`flex: none`。
**图标放在文字前**，尺寸 15–16px。

### 4.2 `Avatar({ agent, size = 26, radius })`

从 `agent.icon / agent.bg / agent.fg` 渲染。默认 `borderRadius = size * 0.32`（圆角方形），传 `radius="50%"` 得圆形。内部图标 `size * 0.58`，`strokeWidth 1.7`。

**头像配色规则**：低饱和浅色底（`#dfe7e0` 类）+ 同色系深色图标（`#33402f` 类），亮度差 ≥ 55%。禁止高饱和。

### 4.3 `Badge({ tone })`

`tone: default | ok | run | info`。固定 `mono`、`fontSize 10.5`、`fontWeight 500`、`borderRadius 5`、`padding 1.5px 6px`、`whiteSpace nowrap`。

### 4.4 `Modal({ open, onClose, width = 520 })`

遮罩 `rgba(17,24,39,.28)` + `backdropFilter: blur(2px)`，`zIndex 300`，`padding 24`。
面板 `borderRadius 16`、`--shadow-lg`、`1px --line-2`、`maxHeight 86vh`。
必须支持 **Esc 关闭** + **点遮罩关闭**（内部 `onMouseDown` 阻止冒泡）。
入场动画：遮罩 `.ncb-fade`，面板 `.ncb-pop`。

**大面板结构**（如智能体编辑，`width 1000`）：
```
flex column, height: min(660px, 86vh)
├── header   padding 18px 22px, borderBottom 1px --line, flex:none
├── body     flex:1, display:flex, minHeight:0
│   ├── nav  width 192, flex:none, borderRight 1px --line, padding 14px 12px
│   └── 内容 flex:1, minWidth:0, overflowY:auto
└── footer   padding 13px 22px, borderTop 1px --line, 右对齐, gap 10, flex:none
```
Footer 固定「取消（ghost 白底 `--line-2` 边框）+ 保存（`--ok` 绿底 + 同色投影）」，高 40，圆角 10。

### 4.5 `Popover({ open, onClose, anchorRef, align, width = 240, offset = 8 })`

`position: fixed`，锚点定位，空间不足自动向上翻转。`borderRadius 12`、`--shadow-md`、`padding 6`、`zIndex 200`。必须支持 **Esc** 与 **点外部关闭**。

### 4.6 `MenuItem({ icon, label, sub, active, right, onClick })`

`padding 8px 10px`、`borderRadius 8`、`gap 10`。图标 17px `--ink-600`。label 13.5/500，sub 11.5 `--ink-400`。hover `--hover`，active `--active`。

### 4.7 开关 Toggle

尺寸 `42×24`（面板内）或 `40×23`（列表内），`borderRadius 999`。
开：`--ok`；关：`#d6d8dc`。滑块 `18px` 白色圆 + `0 1px 2px rgba(17,24,39,.25)`，`transition: left .16s ease`。

### 4.8 输入控件

```js
{ width:"100%", height:40, border:"1px solid var(--line-2)", borderRadius:10,
  padding:"0 13px", fontSize:14, color:"var(--ink-900)", outline:"none",
  background:"#fff", fontFamily:"var(--font-sans)" }
```
textarea 追加 `height:"auto"`, `padding:"11px 13px"`, `resize:"vertical"`, `lineHeight:1.6`。
label 在上方，`fontSize 13 / 600 / --ink-700 / marginBottom 9`，必填加 `<span style={{color:"#c0392b"}}>*</span>`。

### 4.9 选择态样式（三套，按场景固定）

| 场景 | 未选 | 已选 |
|---|---|---|
| **胶囊 chip（多选风格）** | `1px --line-2` + 白底 + `--ink-500` | `1px --ok` + `--ok-bg` + `--ok` 文字 |
| **胶囊 chip（单选语气）** | `1px --line-2` + 白底 + `--ink-600` | `--ink-900` 实底 + 白字 |
| **卡片单选（模型）** | `1px --line-2` + 白底 | `1px --ok` + `--ok-bg` + 右侧绿色勾选圆点 |
| **头像格子** | `2px transparent` 描边 | `2px --ok` 描边 |

### 4.10 滑块 Slider

`height 6`、`borderRadius 999`、`appearance none`，轨道用渐变表达进度：
```js
background: `linear-gradient(90deg, var(--ok) ${pct}%, var(--line-2) ${pct}%)`
```
右上角显示当前值：`mono / 13px / --ok / 600`。

---

## 5. Agent 回复的过程可视化（核心模式）

这是本产品最具辨识度的模式。Agent 消息结构：

```
[头像 26px] [名称 14/600]
  └─ 缩进 35px
     ├─ 执行过程折叠区（PreReplyFold，唯一描边容器）
     │    ├─ ThinkingBlock   "思考过程"           扁平行
     │    ├─ ProcessNote     过程叙述             13 / 1.65 / --ink-600
     │    ├─ ToolCallCard    工具 / 技能 / MCP    扁平行
     │    ├─ HandoffLine     "交给 XXX"           扁平行
     │    └─ ApprovalCard    已决议的授权 / 提问   扁平行
     ├─ 正文段落                                  15 / 1.7 / --ink-900
     ├─ ApprovalCard    还在等人的授权 / 提问      描边卡片（不进折叠区）
     ├─ InlineArtifacts / Citations
     └─ MsgActions + 时间
```

### 5.0 过程区的两条硬规则

**（1）一轮只有一个描边容器。** 折叠壳自己带 `1px --line-2` + `--rail` 底，
里面的思考 / 工具 / 换人 / 已决议审批一律是**扁平行**：无边框、无底色，靠
`.ncb-proc-row:hover { background: var(--hover) }` 表达可点。展开的详情挂在
`DETAIL_INDENT`（`marginLeft 14` + `paddingLeft 11` + `borderLeft 2px --line-2`）
这一条竖线下 —— 过程区最多「行 + 缩进」两级，禁止卡片套卡片。

**（2）只有末尾连续的正文段才是回复。** 引擎在工具之间会穿插叙述
（「正在为您查询…」「换个渠道再试」），它属于执行过程而不是答复。按段类型挑
正文会把这些叙述全部提到最终回复里：读者那边一堆前言压着结论，过程区那边被
抽走叙述只剩孤零零的工具行，两边都不连贯。切分由 `splitRunSegments` 统一负责
（`chat.tsx`，单聊 / 群聊共用）：从末尾往前吃连续的正文段作为回复，其余按原始
顺序留在折叠区。唯一例外是**还在等人的审批** —— 折起来就点不到，必须留在区外。

折叠区进行中默认展开（流式可见），结束后自动收起成一行摘要
（`N 次工具调用 · N 次授权 · N 段过程说明`），用户手动切换后以其选择为准。

### 5.1 折叠行（统一样式）

```js
{ display:"flex", alignItems:"center", gap:8, border:"none", borderRadius:7,
  background:"transparent", cursor:"pointer", padding:"4px 7px" }  // + className="ncb-proc-row"
```
左图标 15–16px → 说明文字 `12.5–13.5 / --ink-500` → `Chevron` 13–14px `--ink-400`（收起时 `rotate(-90deg)`，`transition .15s`）。
行间只留 `marginBottom: 1` —— 过程区靠密排读出「步骤流」，不是一叠卡片。

- **思考**：`Sparkle` 图标 `--ink-400`，展开内容走 `DETAIL_INDENT`，文字 `13 / 1.6 / --ink-500`。
- **过程（工具/技能）**：完成用 `Check` `--ok`，失败用 `Close` `--danger`（默认展开），进行中用 `Clock` `--run`。
  来源标签（内置 / 技能 / MCP / Shell）用 `--hover` 淡底、**不描边**；展开区同样走 `DETAIL_INDENT`。

### 5.2 单次调用行（`CallRow`）

每次调用渲染两条可折叠行，格式固定：

```
▸ tool_name / Parameters   ← 默认展开，内容为 JSON 代码块
▸ tool_name / Details      ← 默认折叠，内容为纯文本说明
07:12:04                   ← mono / 11.5 / --ink-400 / paddingLeft 19
```
工具名 `mono / 12.5 / 600 / --ink-700`；分隔 `/` 用 `--ink-300`；后缀词 `12.5 / --ink-500`。

**JSON 代码块**：
```js
{ margin:"8px 0 0 19px", background:"var(--rail)", border:"1px solid var(--line-2)",
  borderRadius:10, padding:"12px 14px", fontSize:12, lineHeight:1.65,
  color:"var(--ink-700)", whiteSpace:"pre", overflowX:"auto" }
```
用 `JSON.stringify(params, null, 2)` 渲染。

### 5.3 提问卡片（`QuestionsBlock`）

每条问题一张卡：`1px --line-2` / `borderRadius 12` / `padding 12px 14px` / 白底 / 卡间 `gap 9`。
头行：空心圆点(14px, `2px --line-2`) → 分类标签(`--info` / `--info-bg` / 11px / 600 / 圆角6) → `1/3` 序号(mono 11.5 `--ink-400`) → 右侧 Chevron。
问题正文：`14 / 1.6 / --ink-700`，`paddingLeft 23` 与标签对齐。

---

## 6. 图标系统（`icons.jsx`）

统一封装：
```jsx
const Ico = ({ size = 18, sw = 1.6, fill = "none", children, style }) => (
  <svg width={size} height={size} viewBox="0 0 24 24" fill={fill} stroke="currentColor"
    strokeWidth={sw} strokeLinecap="round" strokeLinejoin="round" style={style}>{children}</svg>
);
```

**规则**
- 线性、`24×24` viewBox、`strokeWidth 1.6`（头像内 1.7、品牌 2.4）、`currentColor` 描边。
- 常用尺寸：13（微）/ 14–15（折叠行、meta）/ 17–19（菜单、卡片）/ 20（关闭）。
- 通过 `window.Icon.名称` 访问；组件内先取 `const Ix = window.Icon;`，动态图标写 `Ix[name] || Ix.Agent` 兜底。
- 已有：`Plus NewMsg Agent Skill Channel Team Chevron Close Check Clock File Doc Folder Globe Terminal Server Code Shield Sparkle Bolt Mail Task User Headset Model Plugin UserPlus Stop Fingerprint Sliders Book Refresh Upload Box Brain Pin Trash`。
- **新增图标必须加进 `icons.jsx` 的 `Icon` 对象**，不允许在业务组件内内联 `<svg>`。

**图标块（图标 + 底色容器）三种规格**
| 尺寸 | 圆角 | 配色 |
|---|---|---|
| 22 | 7 | `--accent` 底 + 白（团队） |
| 36–38 | 10–11 | `--ink-900` 底 + 白（工具组、模型）；或 `--ok-bg` + `--ok`（已启用技能）；或 `--hover` + `--ink-400`（未启用） |
| 42–46 | 12–13 | 头像、ghost 卡片占位 |

---

## 7. 主题运行时覆写（Tweaks）

`app.jsx` 中的 tweak 值通过 CSS 变量注入，**新组件必须使用变量才能响应主题**：

```js
useEffect(() => {
  const r = document.documentElement;
  r.style.setProperty("--accent", t.accent);
  r.style.setProperty("--rail", t.railTint ? "#fbfbfa" : "#ffffff");
  document.body.style.fontSize = (15 * t.fontScale) + "px";
}, [t.accent, t.fontScale, t.railTint]);
```

默认值：
```json
{ "accent": "#D77757", "chatLayout": "drawer", "fontScale": 1, "railTint": true }
```
主色可选：`#D77757` `#1d2433` `#2f5d50` `#5b4a3f` `#111827`。

---

## 8. 动效

```css
@keyframes ncb-fade  { from{opacity:0} to{opacity:1} }
@keyframes ncb-pop   { from{opacity:0;transform:translateY(6px) scale(.98)} to{opacity:1;transform:none} }
@keyframes ncb-slide-r { from{transform:translateX(24px);opacity:0} to{transform:none;opacity:1} }
@keyframes ncb-spin  { to{transform:rotate(360deg)} }
.ncb-fade { animation: ncb-fade .22s ease both; }
.ncb-pop  { animation: ncb-pop .2s cubic-bezier(.2,.8,.2,1) both; }
```

**时长约定**：hover/背景 `.12s`–`.14s`；开关滑块与 Chevron 旋转 `.15s`–`.16s`；入场 `.2s`–`.22s`。
**缓动**：入场 `cubic-bezier(.2,.8,.2,1)`，其余 `ease`。
消息逐条用 `.ncb-fade`，浮层用 `.ncb-pop`。

---

## 9. 代码约定（严格遵守）

### 9.1 技术栈与加载

React 18.3.1 UMD + Babel standalone，**必须用固定版本与 integrity 哈希**（见 `index.html`）。脚本按依赖顺序加载：

```
tweaks-panel.jsx → icons.jsx → data.jsx → components.jsx
→ composer.jsx → chat.jsx → views.jsx → agentedit.jsx → app.jsx
```

### 9.2 跨文件共享（关键）

每个 `<script type="text/babel">` **作用域独立**，共享必须挂 `window`：

```js
// 文件末尾
window.UI    = { Mark, Logo, Avatar, Badge, Btn, Popover, MenuItem, Modal, Rail };
window.Icon  = { ... };
window.NCB   = { AGENTS, SKILLS, MODELS, TEAMS, CONversations, MESSAGES, agentById };
window.Views = Object.assign(window.Views || {}, { ... });  // 多文件追加用 Object.assign
```
消费方在文件顶部解构并**加前缀防冲突**：
```js
const { Avatar: AEAvatar, Btn: AEBtn, Modal: AEModal } = window.UI;
const Ix = window.Icon;   // 组件内部取
```

### 9.3 样式写法

- **一律内联 `style={{}}` 对象**，不用 className（除 `.mono` / `.ncb-fade` / `.ncb-pop`）。
- 共享样式常量必须**带组件前缀命名**：`aeInput`、`aeCodeBlock`、`aeRowBtn`。
  **严禁 `const styles = {...}`** —— 全局命名冲突会直接让页面崩掉。
- 颜色**只写 `var(--token)`**，不硬编码（例外：头像配色表、`#fff`、`#c0392b` 必填星号）。
- hover 用 `onMouseEnter/onMouseLeave` 直接改 `e.currentTarget.style.background`，并在 handler 里判断 `if (!active)`。

### 9.4 文件组织

单文件 **不超过 ~500 行**，超出就拆分并在 `index.html` 追加 script 标签。现有分工：

| 文件 | 职责 |
|---|---|
| `index.html` | token、全局样式、字体、动画、脚本加载 |
| `icons.jsx` | 全部线性图标 → `window.Icon` |
| `data.jsx` | mock 数据 → `window.NCB` |
| `components.jsx` | 基元 + 左侧栏 → `window.UI` |
| `composer.jsx` | 输入区 |
| `chat.jsx` | 会话视图 + 过程可视化 + 右侧栏 → `window.Chat` |
| `views.jsx` | 列表页（智能体/插件/团队/渠道）+ 弹窗 → `window.Views` |
| `agentedit.jsx` | 智能体编辑面板（5 个 tab） |
| `app.jsx` | 根组件：状态、路由、tweaks |

### 9.5 HTML/JSX 规范

- 非 void 元素显式闭合，属性用双引号。
- 兄弟组（按钮组、chip 组、卡片网格）**必须用 flex/grid + `gap`**，不靠 margin 或空白字符间距。
- 列表渲染必须给稳定 `key`。
- `<a>` 与 `a:hover` 颜色需显式定义（用 `--ink-900` / `--accent`），避免浏览器默认蓝。

### 9.6 文案规范

- 界面语言中文；技术标识（工具名、文件名、参数、模型 ID）保留英文并用 `mono`。
- 按钮用动词短语：`新建会话`、`添加成员`、`进入协作`、`换一批`、`上传自定义图片`。
- 状态文案用「已」前缀：`已思考 8s`、`已调用 1 个技能`、`已探索 2 个数据源`、`过程已完成`。
- 空状态与占位符给具体示例，不写「请输入…」这类空话。
- **不使用 emoji。**

---

## 10. 新页面检查清单

- [ ] 只用 `:root` 里已有的 token；新增颜色先加 token
- [ ] 字号在 §2.1 阶梯内，正文 ≥13px
- [ ] 卡片用 `1px --line-2` 边框而非阴影；阴影只给浮层
- [ ] 每个含文字的 flex 子项有 `minWidth: 0`，固定项有 `flex: "none"`
- [ ] 弹层支持 Esc + 点外部关闭
- [ ] hover / active 两态齐备，`transition` 时长符合 §8
- [ ] 样式常量带组件前缀，无 `const styles`
- [ ] 共享组件挂 `window.*`，消费处解构时加前缀
- [ ] 新图标已加入 `icons.jsx`，未内联 `<svg>`
- [ ] 数据类文字（ID/时间/token/参数）加了 `className="mono"`
- [ ] 无 emoji、无渐变背景、无高饱和色块
