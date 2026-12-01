// composer.tsx — 共享输入框 + 模型/技能/权限选择器
// 忠实移植自 handoff 的 composer.jsx。技能面板只做只读展示，编辑入口跳转到智能体编辑页的技能标签。
import { Fragment, useEffect, useMemo, useRef, useState } from 'react'
import type { KeyboardEvent, ReactNode, RefObject } from 'react'
import { Icon } from './icons'
import type { IconName } from './icons'
import { Popover, MenuItem, Badge } from './primitives'
import type { ModelOption, PluginPick, SlashCommand } from './data'
import {
  COMPOSER_LOCAL_ACTIONS,
  detectSlashToken,
  filterSlashCommands,
  matchActionCommand,
  slashGroupLabel,
} from './slashCommands'
import type { ApprovalLevel } from '@/store/workbench'

export interface ComposerAttachment {
  id: string
  name: string
  size: string
}

export interface ComposerProps {
  large?: boolean
  value: string
  onChange: (v: string) => void
  onSend: () => void
  placeholder: string
  models: ModelOption[]
  pluginCatalog: PluginPick[]
  model: string
  setModel: (id: string) => void
  plugins: string[]
  setPlugins: (ids: string[]) => void
  perm: ApprovalLevel
  setPerm: (id: ApprovalLevel) => void
  attachments: ComposerAttachment[]
  onAttach: (files: File[]) => void
  onRemoveAttach: (id: string) => void
  /** 正在流式输出时发送按钮变为停止按钮。 */
  sending?: boolean
  onStop?: () => void
  /** 点击「技能」面板中的「去管理」跳转到当前智能体的技能标签页。 */
  onManageSkills?: () => void
  /** AI 员工未连接：锁住输入与发送，避免用户反复输入却投递不出去。 */
  blocked?: boolean
  /** 被锁住时展示在输入框上方的原因说明。 */
  blockedHint?: string
  /** 被锁住时替换输入框占位符的文案。 */
  blockedPlaceholder?: string
  /** 后台仍在推进（员工启动/装技能中）：提示条走动效；离线则保持静态。 */
  blockedBusy?: boolean

  // ── 群聊差异开关 ───────────────────────────────────────────
  // 群里同时坐着好几位员工，模型、技能、审批级别都是「按员工」的设置，摆在这里
  // 无从谈起。用开关关掉而不是另画一个输入框 —— 两份实现只会各自长歪。
  /** 模型选择器，默认显示。 */
  showModel?: boolean
  /**
   * 模型只读：按钮变成不可点的芯片，只显示当前模型。
   *
   * 会话级换模型要引擎支持按轮次切换，目前只有 dataagent 做到了；openclaw 走的是
   * 本地 Gateway 的 `openclaw/main` 别名，qwenpaw / hermes 的模型在启动写配置时就
   * 定死了。对这些引擎照常给下拉，用户点了没反应 —— 不如直接讲清楚。
   */
  modelReadOnly?: boolean
  /** 思考强度（low / medium / high / max），空串 = 沿用引擎默认。 */
  effort?: string
  setEffort?: (v: string) => void
  /** 技能面板，默认显示。 */
  showSkills?: boolean
  /** 审批级别选择器，默认显示。 */
  showPerm?: boolean
  /** 上传附件按钮，默认显示。 */
  showAttach?: boolean
  /** 输入框上方的说明（群聊用来讲这条会发给谁）。 */
  hint?: ReactNode
  /** 悬浮在输入框上方的浮层（群聊的 @ 补全）。 */
  overlay?: ReactNode
  /** 拿到 textarea 本体：群聊要读光标位置来定位 @ token。 */
  textareaRef?: RefObject<HTMLTextAreaElement>
  /** 先于内置处理的键盘钩子，返回 true 表示已消费（内置的 Enter 发送不再执行）。 */
  onKeyDown?: (e: KeyboardEvent<HTMLTextAreaElement>) => boolean
  onBlur?: () => void

  // ── 斜杠命令 ───────────────────────────────────────────────
  /**
   * `/` 唤起的候选。不传 = 不启用斜杠面板。
   *
   * 群聊就是不传：技能是按员工的设置，群里坐着好几位，`/skills` 取谁的说不清；顺带
   * 也避免斜杠浮层与它的 `@` 补全浮层同框打架（两者都挂在 `overlay` 的位置上）。
   */
  slashCommands?: SlashCommand[]
  /** 选中 Composer 自己消费不了的动作命令时回调，见 `COMPOSER_LOCAL_ACTIONS`。 */
  onSlashAction?: (id: string) => void
}

/**
 * 思考强度的四档，取值与引擎的 `VALID_EFFORT_LEVELS` 对齐
 * （dataagent 1.4.9 的 `src/server/ws/handler.ts`）。
 *
 * 空串那一档是「不指定」——清掉之后由引擎自己决定，与没设过是同一个状态。
 */
const EFFORT_OPTIONS = [
  { value: '', label: '默认', desc: '由引擎自行决定' },
  { value: 'low', label: '低', desc: '答得快，少想' },
  { value: 'medium', label: '中', desc: '平衡' },
  { value: 'high', label: '高', desc: '多想几步，慢一些' },
  { value: 'max', label: '最高', desc: '尽可能想透，最慢' },
]

export function Composer({
  large,
  value,
  onChange,
  onSend,
  placeholder,
  models,
  pluginCatalog,
  model,
  setModel,
  plugins,
  setPlugins: _setPlugins,
  perm,
  setPerm,
  attachments,
  onAttach,
  onRemoveAttach,
  sending,
  onStop,
  onManageSkills,
  blocked,
  blockedHint,
  blockedPlaceholder,
  blockedBusy,
  showModel = true,
  modelReadOnly = false,
  effort = '',
  setEffort,
  showSkills = true,
  showPerm = true,
  showAttach = true,
  hint,
  overlay,
  textareaRef,
  onKeyDown,
  onBlur,
  slashCommands,
  onSlashAction,
}: ComposerProps) {
  // setPlugins 保留在类型中以兼容既有调用，技能已改为只读展示后不再在此处切换。
  void _setPlugins
  const [openModel, setOpenModel] = useState(false)
  const [openPlugin, setOpenPlugin] = useState(false)
  const [openPerm, setOpenPerm] = useState(false)
  const modelRef = useRef<HTMLDivElement>(null)
  const pluginRef = useRef<HTMLDivElement>(null)
  const permRef = useRef<HTMLDivElement>(null)
  const ownTaRef = useRef<HTMLTextAreaElement>(null)
  const taRef = textareaRef ?? ownTaRef
  const fileRef = useRef<HTMLInputElement>(null)
  const curModel = models.find((m) => m.id === model) || models[0]
  // id 直接采用 qwenpaw ToolExecutionLevel 的取值，一路透传到 request_context
  // 的 approval_level，中间不做映射，避免两套枚举漂移。
  const perms: { id: ApprovalLevel; label: string; desc: string }[] = [
    { id: 'smart', label: '智能审批', desc: '高风险动作前向我确认' },
    { id: 'off', label: '自动执行', desc: '允许智能体自主完成多数操作' },
    { id: 'strict', label: '严格模式', desc: '每个工具调用都要我确认' },
  ]
  const curPerm = perms.find((p) => p.id === perm) || perms[0]

  const canSend = !!value.trim() && !blocked

  // ── 斜杠命令 ───────────────────────────────────────────────
  const [slashOpen, setSlashOpen] = useState(false)
  const [slashQuery, setSlashQuery] = useState('')
  const [slashHi, setSlashHi] = useState(0)
  const slashEnabled = !!slashCommands && slashCommands.length > 0 && !blocked
  const slashItems = useMemo(
    () => (slashOpen && slashCommands ? filterSlashCommands(slashCommands, slashQuery) : []),
    [slashOpen, slashCommands, slashQuery],
  )
  const slashVisible = slashItems.length > 0
  const hi = Math.min(slashHi, Math.max(slashItems.length - 1, 0))

  function handleChange(next: string, caret: number) {
    onChange(next)
    if (!slashEnabled) return
    const tok = detectSlashToken(next, caret)
    if (!tok) {
      setSlashOpen(false)
      return
    }
    setSlashQuery(tok.query)
    setSlashHi(0)
    setSlashOpen(true)
  }

  function runSlashAction(id: string) {
    setSlashOpen(false)
    if (COMPOSER_LOCAL_ACTIONS.has(id)) {
      if (id === 'skills') setOpenPlugin(true)
      else if (id === 'model') setOpenModel(true)
      else setOpenPerm(true)
      return
    }
    onSlashAction?.(id)
  }

  function pickSlash(cmd: SlashCommand) {
    if (cmd.kind === 'action') {
      // 动作命令当场就执行完了，不留在输入框里 —— 留个 `/stop` 在那儿只会被误发出去。
      onChange('')
      runSlashAction(cmd.id)
      return
    }
    const ta = taRef.current
    const caret = ta?.selectionStart ?? value.length
    const start = detectSlashToken(value, caret)?.start ?? 0
    const before = value.slice(0, start)
    const insert = `/${cmd.id} `
    onChange(before + insert + value.slice(caret))
    setSlashOpen(false)
    requestAnimationFrame(() => {
      const pos = (before + insert).length
      ta?.focus()
      ta?.setSelectionRange(pos, pos)
    })
  }

  function handleSend() {
    if (blocked) return
    // 面板开着时回车走的是「选中候选」；这里兜的是用户 Esc 关掉面板后直接回车的情况。
    const cmd = slashCommands ? matchActionCommand(value, slashCommands) : null
    if (cmd) {
      onChange('')
      runSlashAction(cmd.id)
      return
    }
    onSend()
  }

  function autosize() {
    const el = taRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = Math.min(el.scrollHeight, 200) + 'px'
  }
  useEffect(() => {
    autosize()
  }, [value])

  return (
    <div style={{ position: 'relative' }}>
      {/* 输入框上方的说明（群聊：这条会发给谁） */}
      {hint && (
        <div style={{ display: 'flex', justifyContent: 'flex-end', marginBottom: 6, fontSize: 11.5, color: 'var(--ink-400)' }}>
          {hint}
        </div>
      )}
      {/* 浮层（群聊：@ 补全）。挂在最外层，免得被输入框的圆角裁掉。 */}
      {overlay}
      {/* 斜杠命令补全。与 @ 补全同一套定位与视觉，两者不会同框（群聊不传 slashCommands）。 */}
      {slashVisible && (
        <div
          style={{
            position: 'absolute',
            left: 0,
            right: 0,
            bottom: 'calc(100% + 6px)',
            background: '#fff',
            border: '1px solid var(--line-2)',
            borderRadius: 12,
            boxShadow: 'var(--shadow-md)',
            padding: 6,
            zIndex: 20,
          }}
        >
          <div style={{ maxHeight: 264, overflowY: 'auto' }}>
            {slashItems.map((it, i) => {
              const G = Icon[it.icon] || Icon.Terminal
              // 组标题只在换段时插一次 —— 两个 build 函数都保证同组的排在一起。
              const label = slashGroupLabel(it)
              const head = i === 0 || slashGroupLabel(slashItems[i - 1]) !== label
              return (
                <Fragment key={`${it.kind}-${it.id}`}>
                  {head && (
                    <div style={{ padding: '4px 8px', fontSize: 11, color: 'var(--ink-400)' }}>
                      {label}
                    </div>
                  )}
                  <div
                    onMouseEnter={() => setSlashHi(i)}
                    onMouseDown={(e) => { e.preventDefault(); pickSlash(it) }}
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      gap: 10,
                      padding: '8px 9px',
                      borderRadius: 9,
                      cursor: 'pointer',
                      background: i === hi ? 'var(--active)' : 'transparent',
                    }}
                  >
                    <span
                      style={{
                        width: 30,
                        height: 30,
                        borderRadius: 9,
                        background: 'var(--hover)',
                        color: 'var(--ink-500)',
                        display: 'inline-flex',
                        alignItems: 'center',
                        justifyContent: 'center',
                        flex: 'none',
                      }}
                    >
                      <G size={16} />
                    </span>
                    <span style={{ flex: 1, minWidth: 0 }}>
                      <div style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-900)' }}>{it.name}</div>
                      {it.desc && (
                        <div
                          style={{
                            fontSize: 11.5,
                            color: 'var(--ink-400)',
                            whiteSpace: 'nowrap',
                            overflow: 'hidden',
                            textOverflow: 'ellipsis',
                          }}
                        >
                          {it.desc}
                        </div>
                      )}
                    </span>
                    <span className="mono" style={{ fontSize: 11, color: 'var(--ink-400)', flex: 'none' }}>
                      /{it.id}
                    </span>
                  </div>
                </Fragment>
              )
            })}
          </div>
          {/* 技能命令发出去的不是这行 `/xxx`，把这件事讲在明处，免得用户以为引擎在解析斜杠。 */}
          {slashItems.some((it) => it.kind === 'skill') && (
            <div
              style={{
                borderTop: '1px solid var(--line-2)',
                marginTop: 4,
                padding: '7px 9px 3px',
                fontSize: 11,
                color: 'var(--ink-400)',
              }}
            >
              技能命令发送时会展开为对应的调用指令
            </div>
          )}
        </div>
      )}
    <div
      style={{
        background: '#fff',
        border: '1px solid var(--ink-300)',
        borderRadius: 16,
        boxShadow: large ? 'var(--shadow-md)' : 'var(--shadow-sm)',
        padding: large ? '16px 16px 12px' : '12px 12px 10px',
        transition: 'box-shadow .15s',
      }}
    >
      {/* attachments */}
      {attachments && attachments.length > 0 && (
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginBottom: 10 }}>
          {attachments.map((a) => (
            <div
              key={a.id}
              style={{
                display: 'flex',
                alignItems: 'center',
                gap: 8,
                padding: '6px 8px 6px 10px',
                border: '1px solid var(--line-2)',
                borderRadius: 9,
                background: 'var(--rail)',
              }}
            >
              <Icon.File size={15} style={{ color: 'var(--ink-500)' }} />
              <span style={{ fontSize: 12.5 }}>{a.name}</span>
              <span className="mono" style={{ fontSize: 10.5, color: 'var(--ink-400)' }}>
                {a.size}
              </span>
              <button
                onClick={() => onRemoveAttach(a.id)}
                style={{ border: 'none', background: 'transparent', display: 'flex', color: 'var(--ink-400)', padding: 0 }}
              >
                <Icon.Close size={13} />
              </button>
            </div>
          ))}
        </div>
      )}
      {/* 已选技能不在输入框内平铺展示（占空间）；数量见工具栏「技能」徽标，弹窗仅只读展示，需要修改请到智能体技能页面。 */}

      {blocked && blockedHint && (
        <div
          className="ncb-fade"
          style={{
            marginBottom: 10,
            padding: '7px 10px 8px',
            borderRadius: 9,
            border: '1px dashed var(--line-2)',
            background: blockedBusy ? 'var(--run-bg)' : 'var(--rail)',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: 7, fontSize: 12.5, color: 'var(--ink-600)' }}>
            {blockedBusy ? (
              <Icon.Clock size={14} style={{ color: 'var(--run)', flex: 'none', animation: 'ncb-spin 3s linear infinite' }} />
            ) : (
              <Icon.Bolt size={14} style={{ color: 'var(--ink-400)', flex: 'none' }} />
            )}
            <span style={blockedBusy ? { animation: 'ncb-blink 1.6s ease-in-out infinite' } : undefined}>
              {blockedHint}
            </span>
          </div>
          {/* 没有可报的真实进度，用不确定进度条表明后台还在推进。 */}
          {blockedBusy && (
            <div className="ncb-wait-bar" style={{ marginTop: 7 }}>
              <i />
            </div>
          )}
        </div>
      )}

      <textarea
        ref={taRef}
        value={value}
        onChange={(e) => handleChange(e.target.value, e.target.selectionStart ?? e.target.value.length)}
        onBlur={() => {
          // 点浮层里的条目会先触发 blur，晚一拍关，让 mousedown 先落地。
          if (slashOpen) setTimeout(() => setSlashOpen(false), 120)
          onBlur?.()
        }}
        onKeyDown={(e) => {
          // 外部钩子先看一眼：@ 补全打开时上下键、Enter 都归它，不能触发发送。
          if (onKeyDown?.(e)) return
          if (slashVisible) {
            if (e.key === 'ArrowDown') { e.preventDefault(); setSlashHi((h) => (h + 1) % slashItems.length); return }
            if (e.key === 'ArrowUp') { e.preventDefault(); setSlashHi((h) => (h - 1 + slashItems.length) % slashItems.length); return }
            if (e.key === 'Enter' || e.key === 'Tab') { e.preventDefault(); pickSlash(slashItems[hi]); return }
            if (e.key === 'Escape') { e.preventDefault(); setSlashOpen(false); return }
          }
          if (e.key === 'Enter' && !e.shiftKey) {
            e.preventDefault()
            handleSend()
          }
        }}
        rows={large ? 2 : 1}
        disabled={blocked}
        placeholder={blocked ? (blockedPlaceholder ?? placeholder) : placeholder}
        style={{
          width: '100%',
          border: 'none',
          outline: 'none',
          resize: 'none',
          fontSize: large ? 16 : 15,
          lineHeight: 1.55,
          color: 'var(--ink-900)',
          background: 'transparent',
          // 初始对话框默认 2 行高度。
          minHeight: large ? 54 : undefined,
          maxHeight: 200,
          padding: large ? '2px 4px 8px' : '2px 4px 6px',
          fontFamily: 'var(--font-sans)',
        }}
      />

      {/* toolbar */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginTop: 4 }}>
        <input
          ref={fileRef}
          type="file"
          multiple
          style={{ display: 'none' }}
          onChange={(e) => {
            onAttach(Array.from(e.target.files || []))
            e.target.value = ''
          }}
        />
        {showAttach && <ToolBtn icon="Plus" onClick={() => fileRef.current?.click()} title="上传文件" />}
        {showSkills && (
          <div ref={pluginRef}>
            <ToolBtn
              icon="Skill"
              label="技能"
              chevron
              active={plugins.length > 0}
              count={plugins.length}
              onClick={() => setOpenPlugin((o) => !o)}
            />
          </div>
        )}
        {showPerm && (
          <div ref={permRef}>
            <ToolBtn icon="Shield" label={curPerm.label} chevron onClick={() => setOpenPerm((o) => !o)} />
          </div>
        )}

        <div style={{ flex: 1 }} />

        {showModel && (
          <div ref={modelRef}>
            <ToolBtn
              icon="Model"
              label={curModel?.name ?? '模型'}
              chevron={!modelReadOnly}
              disabled={modelReadOnly}
              title={
                modelReadOnly
                  ? '该工作引擎的模型由管理员在管理端「模型」统一配置，不支持会话级切换'
                  : undefined
              }
              onClick={modelReadOnly ? undefined : () => setOpenModel((o) => !o)}
            />
          </div>
        )}
        {sending ? (
          <button
            onClick={onStop}
            title="停止"
            style={{
              width: 36,
              height: 36,
              borderRadius: 10,
              border: 'none',
              flex: 'none',
              background: 'var(--accent)',
              color: '#fff',
              display: 'inline-flex',
              alignItems: 'center',
              justifyContent: 'center',
              cursor: 'pointer',
              transition: 'all .15s',
            }}
          >
            <Icon.Stop size={15} />
          </button>
        ) : (
          <button
            onClick={handleSend}
            disabled={!canSend}
            title={blocked ? (blockedHint ?? '当前无法发送') : '发送'}
            style={{
              width: 36,
              height: 36,
              borderRadius: 10,
              border: 'none',
              flex: 'none',
              background: canSend ? 'var(--accent)' : 'var(--active)',
              color: canSend ? '#fff' : 'var(--ink-400)',
              display: 'inline-flex',
              alignItems: 'center',
              justifyContent: 'center',
              cursor: canSend ? 'pointer' : blocked ? 'not-allowed' : 'default',
              transition: 'all .15s',
            }}
          >
            {blockedBusy ? (
              <Icon.Clock size={16} style={{ color: 'var(--run)', animation: 'ncb-spin 3s linear infinite' }} />
            ) : (
              <Icon.Send size={17} />
            )}
          </button>
        )}
      </div>

      {/* popovers */}
      <Popover open={openModel && !modelReadOnly} onClose={() => setOpenModel(false)} anchorRef={modelRef} align="right" width={258}>
        <div style={{ padding: '4px 8px 6px', fontSize: 11, fontWeight: 600, color: 'var(--ink-400)' }}>选择模型</div>
        {models.map((m) => (
          <MenuItem
            key={m.id}
            label={m.name}
            sub={m.desc}
            active={m.id === model}
            right={
              m.tag ? (
                <Badge>{m.tag}</Badge>
              ) : m.id === model ? (
                <Icon.Check size={15} style={{ color: 'var(--ink-900)' }} />
              ) : null
            }
            onClick={() => {
              setModel(m.id)
              setOpenModel(false)
            }}
          />
        ))}
        {/* 思考强度跟着模型走——官方 Managed Agents 里它就是 model.effort 的一半，
            单开一个工具栏按钮反而把一件事拆成两处。只有支持会话级切换的引擎才给。 */}
        {setEffort && (
          <>
            <div style={{ height: 1, background: 'var(--line)', margin: '6px 0' }} />
            <div style={{ padding: '4px 8px 6px', fontSize: 11, fontWeight: 600, color: 'var(--ink-400)' }}>
              思考强度
            </div>
            {EFFORT_OPTIONS.map((o) => (
              <MenuItem
                key={o.value}
                label={o.label}
                sub={o.desc}
                active={o.value === effort}
                right={o.value === effort ? <Icon.Check size={15} style={{ color: 'var(--ink-900)' }} /> : null}
                onClick={() => {
                  setEffort(o.value)
                  setOpenModel(false)
                }}
              />
            ))}
          </>
        )}
      </Popover>

      <Popover open={openPerm} onClose={() => setOpenPerm(false)} anchorRef={permRef} width={252}>
        {perms.map((p) => (
          <MenuItem
            key={p.id}
            icon="Shield"
            label={p.label}
            sub={p.desc}
            active={p.id === perm}
            right={p.id === perm ? <Icon.Check size={15} style={{ color: 'var(--ink-900)' }} /> : null}
            onClick={() => {
              setPerm(p.id)
              setOpenPerm(false)
            }}
          />
        ))}
      </Popover>

      <Popover open={openPlugin} onClose={() => setOpenPlugin(false)} anchorRef={pluginRef} width={298}>
        <div style={{ padding: '6px 10px 8px', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <span style={{ fontSize: 11, fontWeight: 600, color: 'var(--ink-400)' }}>
            技能（{pluginCatalog.length} 已启用）
          </span>
        </div>
        <div style={{ maxHeight: 220, overflowY: 'auto' }}>
          {pluginCatalog.length === 0 && (
            <div style={{ padding: '18px 14px', textAlign: 'center', fontSize: 12.5, color: 'var(--ink-400)' }}>
              该智能体暂无已启用的技能
            </div>
          )}
          {pluginCatalog.map((p) => {
            const on = plugins.includes(p.id)
            const G = Icon[p.icon] || Icon.Skill
            return (
              <div
                key={p.id}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: 10,
                  padding: '8px 12px',
                  opacity: on ? 1 : 0.55,
                }}
              >
                <span
                  style={{
                    width: 26,
                    height: 26,
                    borderRadius: 7,
                    background: 'var(--hover)',
                    color: 'var(--ink-600)',
                    display: 'inline-flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                    flex: 'none',
                  }}
                >
                  <G size={15} />
                </span>
                <span style={{ flex: 1, minWidth: 0 }}>
                  <span style={{ display: 'block', fontSize: 13, fontWeight: 500, color: 'var(--ink-900)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                    {p.name}
                  </span>
                  <span style={{ display: 'block', fontSize: 11, color: 'var(--ink-400)', marginTop: 1 }}>
                    {p.mcp ? 'MCP 服务' : '内置技能'}
                  </span>
                </span>
                <Badge tone={on ? 'ok' : 'default'}>{on ? '已启用' : '未启用'}</Badge>
              </div>
            )
          })}
        </div>
        <div style={{ borderTop: '1px solid var(--line-2)', padding: '8px 10px' }}>
          <button
            onClick={() => {
              setOpenPlugin(false)
              onManageSkills?.()
            }}
            disabled={!onManageSkills}
            style={{
              width: '100%',
              display: 'inline-flex',
              alignItems: 'center',
              justifyContent: 'center',
              gap: 6,
              height: 34,
              borderRadius: 9,
              border: '1px solid var(--line-2)',
              background: '#fff',
              color: onManageSkills ? 'var(--ink-900)' : 'var(--ink-400)',
              fontSize: 12.5,
              fontWeight: 500,
              cursor: onManageSkills ? 'pointer' : 'not-allowed',
              transition: 'background .12s',
            }}
            onMouseEnter={(e) => {
              if (onManageSkills) e.currentTarget.style.background = 'var(--hover)'
            }}
            onMouseLeave={(e) => {
              e.currentTarget.style.background = '#fff'
            }}
          >
            <Icon.Skill size={14} style={{ color: 'var(--ink-500)' }} />
            去智能体技能页面管理
            <Icon.ArrowUpR size={12} style={{ color: 'var(--ink-400)' }} />
          </button>
        </div>
      </Popover>
    </div>
    </div>
  )
}

function ToolBtn({
  icon,
  label,
  chevron,
  onClick,
  title,
  active,
  count,
  disabled,
}: {
  icon: IconName
  label?: string
  chevron?: boolean
  onClick?: () => void
  title?: string
  active?: boolean
  count?: number
  disabled?: boolean
}) {
  const G = Icon[icon]
  const [h, setH] = useState(false)
  const hot = h && !disabled
  return (
    <button
      onClick={onClick}
      title={title}
      disabled={disabled}
      onMouseEnter={() => setH(true)}
      onMouseLeave={() => setH(false)}
      style={{
        height: 34,
        padding: label ? '0 10px' : '0 7px',
        borderRadius: 9,
        display: 'inline-flex',
        alignItems: 'center',
        gap: 6,
        border: '1px solid',
        borderColor: active ? 'var(--ink-300)' : hot ? 'var(--line-2)' : 'transparent',
        background: hot || active ? 'var(--hover)' : 'transparent',
        color: 'var(--ink-600)',
        flex: 'none',
        // 只读时不给 not-allowed：它是「这里不该点」的信号，而这颗按钮本就只是
        // 在展示当前模型，鼠标停上去看 title 就够了。
        cursor: disabled ? 'default' : 'pointer',
        opacity: disabled ? 0.72 : 1,
        transition: 'all .12s',
      }}
    >
      <G size={17} />
      {label && (
        <span style={{ fontSize: 13, fontWeight: 500, color: 'var(--ink-700)', whiteSpace: 'nowrap' }}>{label}</span>
      )}
      {count !== undefined && count > 0 && (
        <span
          className="mono"
          style={{
            fontSize: 10.5,
            color: '#fff',
            background: 'var(--accent)',
            borderRadius: 5,
            padding: '0 5px',
            lineHeight: '16px',
          }}
        >
          {count}
        </span>
      )}
      {chevron && <Icon.Chevron size={13} style={{ color: 'var(--ink-400)' }} />}
    </button>
  )
}
