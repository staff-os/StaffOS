import { UserMessageAttachments } from "@/components/assistant-ui/attachment";
import { MarkdownText } from "@/components/assistant-ui/markdown-text";
import {
  budgetExhausted,
  configDrifted,
  currentInstance,
  currentSession,
  isComposerBlocked,
  useWorkbenchStore,
} from "@/store/workbench";
import { useAgentRunStore } from "@/store/agentRun";
import { PlanTimeline } from "@/components/chat/plan-timeline";
import { TaskCard } from "@/components/chat/task-card";
import { ComposerToolbar } from "@/components/chat/composer-toolbar";
import {
  AttachButton,
  ComposerAttachments as WorkbenchAttachments,
} from "@/components/chat/composer-attachments";
import {
  Reasoning,
  ReasoningContent,
  ReasoningRoot,
  ReasoningText,
  ReasoningTrigger,
} from "@/components/assistant-ui/reasoning";
import {
  ToolGroupContent,
  ToolGroupRoot,
  ToolGroupTrigger,
} from "@/components/assistant-ui/tool-group";
import { ToolFallback } from "@/components/assistant-ui/tool-fallback";
import { TooltipIconButton } from "@/components/assistant-ui/tooltip-icon-button";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import {
  ActionBarMorePrimitive,
  ActionBarPrimitive,
  AuiIf,
  BranchPickerPrimitive,
  ComposerPrimitive,
  ErrorPrimitive,
  groupPartByType,
  MessagePrimitive,
  SuggestionPrimitive,
  ThreadPrimitive,
  useAuiState,
} from "@assistant-ui/react";
import {
  ArrowDownIcon,
  ArrowUpIcon,
  CheckIcon,
  ChevronLeftIcon,
  ChevronRightIcon,
  CopyIcon,
  DownloadIcon,
  FileIcon,
  InfoIcon,
  Loader2Icon,
  MoreHorizontalIcon,
  PencilIcon,
  RefreshCwIcon,
  SquareIcon,
} from "lucide-react";
import type { FC } from "react";
import { downloadFile } from "@/lib/api";

export const Thread: FC = () => {
  return (
    <ThreadPrimitive.Root
      className="aui-root aui-thread-root bg-background @container flex h-full flex-col"
      style={{
        ["--thread-max-width" as string]: "44rem",
        ["--composer-radius" as string]: "24px",
        ["--composer-padding" as string]: "10px",
      }}
    >
      <ThreadPrimitive.Viewport
        turnAnchor="top"
        data-slot="aui_thread-viewport"
        className="relative flex flex-1 flex-col overflow-x-auto overflow-y-scroll scroll-smooth"
      >
        <div className="mx-auto flex w-full max-w-(--thread-max-width) flex-1 flex-col px-4 pt-4">
          <AuiIf condition={(s) => s.thread.isEmpty}>
            <ThreadWelcome />
          </AuiIf>

          {/* Task Progress 可视化（assistant-ui 无原生概念，绑定当前 run 的 plan） */}
          <PlanTimeline />

          <div
            data-slot="aui_message-group"
            className="mb-10 flex flex-col gap-y-8 empty:hidden"
          >
            <ThreadPrimitive.Messages>
              {() => <ThreadMessage />}
            </ThreadPrimitive.Messages>
          </div>

          <ThreadPrimitive.ViewportFooter className="aui-thread-viewport-footer bg-background sticky bottom-0 mt-auto flex flex-col gap-4 overflow-visible rounded-t-(--composer-radius) pb-4 md:pb-6">
            <ThreadScrollToBottom />
            <Composer />
          </ThreadPrimitive.ViewportFooter>
        </div>
      </ThreadPrimitive.Viewport>
    </ThreadPrimitive.Root>
  );
};

const ThreadMessage: FC = () => {
  const role = useAuiState((s) => s.message.role);
  const isEditing = useAuiState((s) => s.message.composer.isEditing);

  if (isEditing) return <EditComposer />;
  if (role === "user") return <UserMessage />;
  return <AssistantMessage />;
};

const ThreadScrollToBottom: FC = () => {
  return (
    <ThreadPrimitive.ScrollToBottom asChild>
      <TooltipIconButton
        tooltip="Scroll to bottom"
        variant="outline"
        className="aui-thread-scroll-to-bottom dark:border-border dark:bg-background dark:hover:bg-accent absolute -top-12 z-10 self-center rounded-full p-4 disabled:invisible"
      >
        <ArrowDownIcon />
      </TooltipIconButton>
    </ThreadPrimitive.ScrollToBottom>
  );
};

const ThreadWelcome: FC = () => {
  return (
    <div className="aui-thread-welcome-root my-auto flex grow flex-col">
      <div className="aui-thread-welcome-center flex w-full grow flex-col items-center justify-center">
        <div className="aui-thread-welcome-message flex size-full flex-col justify-center px-4">
          <h1 className="aui-thread-welcome-message-inner fade-in slide-in-from-bottom-1 animate-in fill-mode-both text-2xl font-semibold duration-200">
            你好，我是你的 AI 员工
          </h1>
          <p className="aui-thread-welcome-message-inner fade-in slide-in-from-bottom-1 animate-in fill-mode-both text-muted-foreground text-xl delay-75 duration-200">
            告诉我你的目标，我会规划步骤、调用技能并产出可下载的成果。
          </p>
        </div>
      </div>
      <ThreadSuggestions />
    </div>
  );
};

const ThreadSuggestions: FC = () => {
  return (
    <div className="aui-thread-welcome-suggestions grid w-full gap-2 pb-4 @md:grid-cols-2">
      <ThreadPrimitive.Suggestions>
        {() => <ThreadSuggestionItem />}
      </ThreadPrimitive.Suggestions>
    </div>
  );
};

const ThreadSuggestionItem: FC = () => {
  // Suggestions send immediately on click — gate them the same as the composer.
  const blocked = useInstanceBlocked();
  return (
    <div className="aui-thread-welcome-suggestion-display fade-in slide-in-from-bottom-2 animate-in fill-mode-both duration-200 nth-[n+3]:hidden @md:nth-[n+3]:block">
      <SuggestionPrimitive.Trigger send asChild>
        <Button
          {...(blocked ? { disabled: true } : {})}
          variant="ghost"
          className="aui-thread-welcome-suggestion bg-background hover:bg-muted h-auto w-full flex-wrap items-start justify-start gap-1 rounded-3xl border px-4 py-3 text-start text-sm transition-colors @md:flex-col"
        >
          <SuggestionPrimitive.Title className="aui-thread-welcome-suggestion-text-1 font-medium" />
          <SuggestionPrimitive.Description className="aui-thread-welcome-suggestion-text-2 text-muted-foreground empty:hidden" />
        </Button>
      </SuggestionPrimitive.Trigger>
    </div>
  );
};

// True while the bound instance has not proven a live tunnel: block sending so
// the user's input can't be swallowed by an unreachable agent.
function useInstanceBlocked(): boolean {
  const status = useWorkbenchStore((s) => s.instanceConnectionStatus);
  const overBudget = useWorkbenchStore(budgetExhausted);
  // 超预算与未连接都锁输入，但成因相反：未连接会自己好，超预算不会 —— 得有人
  // 去把上限调高。两种情况的提示文案在 ConnectionHint 里分开写。
  return isComposerBlocked(status) || overBudget;
}

const ConnectionHint: FC = () => {
  const status = useWorkbenchStore((s) => s.instanceConnectionStatus);
  const overBudget = useWorkbenchStore(budgetExhausted);
  const budget = useWorkbenchStore((s) => currentSession(s)?.budget_tokens ?? 0);
  const used = useWorkbenchStore((s) => currentSession(s)?.budget_tokens_used ?? 0);
  const drifted = useWorkbenchStore(configDrifted);
  const pinnedVersion = useWorkbenchStore(
    (s) => currentSession(s)?.agent_config_version ?? null,
  );
  const currentVersion = useWorkbenchStore(
    (s) => currentSession(s)?.agent_config_current_version ?? null,
  );
  // 预算优先于连接状态：它是「不会自己好」的那一个，先说清楚怎么解除。
  if (overBudget)
    return (
      <div className="border-destructive/40 bg-destructive/10 text-destructive rounded-lg border border-dashed px-3 py-1.5 text-xs">
        本会话 token 预算已用尽（{used.toLocaleString("zh-CN")} /{" "}
        {budget.toLocaleString("zh-CN")}），在上方「预算」里调高上限后可继续。
      </div>
    );
  if (status === "connecting")
    return (
      <div className="flex items-center gap-2 rounded-lg border border-dashed bg-muted px-3 py-1.5 text-xs text-muted-foreground">
        <Loader2Icon className="size-3.5 shrink-0 animate-spin" />
        <span>AI 员工学习中…</span>
      </div>
    );
  if (status === "offline")
    return (
      <div className="border-destructive/40 bg-destructive/10 text-destructive rounded-lg border border-dashed px-3 py-1.5 text-xs">
        AI 员工未连接，正在重连…
      </div>
    );
  // 配置漂移排在最后：它不挡任何操作，只是让人在回看这段对话时知道
  // 「当时的它和现在的它不是同一个配置」。所以用中性色，不用 destructive。
  if (drifted)
    return (
      <div className="flex items-center gap-2 rounded-lg border border-dashed bg-muted px-3 py-1.5 text-xs text-muted-foreground">
        <InfoIcon className="size-3.5 shrink-0" />
        <span>
          这位 AI 员工的配置在本会话开始后有过改动（本会话记录于 v{pinnedVersion}
          ，当前 v{currentVersion}）。
        </span>
      </div>
    );
  return null;
};

const Composer: FC = () => {
  const blocked = useInstanceBlocked();
  const overBudget = useWorkbenchStore(budgetExhausted);
  return (
    <ComposerPrimitive.Root className="aui-composer-root relative flex w-full flex-col gap-2">
      <ComposerToolbar />
      <ConnectionHint />
      <div
        data-slot="aui_composer-shell"
        className="bg-background focus-within:border-ring/75 focus-within:ring-ring/20 flex w-full flex-col gap-2 rounded-(--composer-radius) border p-(--composer-padding) transition-shadow focus-within:ring-2"
      >
        <WorkbenchAttachments />
        <ComposerPrimitive.Input
          placeholder={
            overBudget
              ? "token 预算已用尽"
              : blocked
                ? "AI 员工学习中…"
                : "给 AI 员工发消息…"
          }
          className="aui-composer-input placeholder:text-muted-foreground/80 max-h-32 min-h-10 w-full resize-none bg-transparent px-1.75 py-1 text-sm outline-none disabled:cursor-not-allowed disabled:opacity-60"
          rows={1}
          autoFocus
          disabled={blocked}
          aria-label="Message input"
        />
        <ComposerAction />
      </div>
    </ComposerPrimitive.Root>
  );
};

const ComposerAction: FC = () => {
  const blocked = useInstanceBlocked();
  const overBudget = useWorkbenchStore(budgetExhausted);
  return (
    <div className="aui-composer-action-wrapper relative flex items-center justify-between">
      <AttachButton />
      <AuiIf condition={(s) => !s.thread.isRunning}>
        <ComposerPrimitive.Send asChild>
          <TooltipIconButton
            tooltip={
              overBudget
                ? "token 预算已用尽，调高上限后可继续"
                : blocked
                  ? "AI 员工未连接，暂无法发送"
                  : "Send message"
            }
            side="bottom"
            type="button"
            variant="default"
            size="icon"
            // asChild 模式下子组件 props 会覆盖原语计算的 disabled（空输入禁发），
            // 仅在未连接时显式传入，避免误放开空输入的发送。
            {...(blocked ? { disabled: true } : {})}
            className="aui-composer-send size-8 rounded-full"
            aria-label="Send message"
          >
            <ArrowUpIcon className="aui-composer-send-icon size-4" />
          </TooltipIconButton>
        </ComposerPrimitive.Send>
      </AuiIf>
      <AuiIf condition={(s) => s.thread.isRunning}>
        <ComposerPrimitive.Cancel asChild>
          <Button
            type="button"
            variant="default"
            size="icon"
            className="aui-composer-cancel size-8 rounded-full"
            aria-label="Stop generating"
          >
            <SquareIcon className="aui-composer-cancel-icon size-3 fill-current" />
          </Button>
        </ComposerPrimitive.Cancel>
      </AuiIf>
    </div>
  );
};

const MessageError: FC = () => {
  return (
    <MessagePrimitive.Error>
      <ErrorPrimitive.Root className="aui-message-error-root border-destructive bg-destructive/10 text-destructive dark:bg-destructive/5 mt-2 rounded-md border p-3 text-sm dark:text-red-200">
        <ErrorPrimitive.Message className="aui-message-error-message line-clamp-2" />
      </ErrorPrimitive.Root>
    </MessagePrimitive.Error>
  );
};

// Employee identity row (avatar + name) shown above each assistant message.
const AssistantIdentity: FC = () => {
  const instance = useWorkbenchStore(currentInstance);
  const name = instance?.display_name || instance?.name || "AI 助手";
  return (
    <div className="mb-1.5 flex items-center gap-2 px-2">
      <span
        className="flex h-6 w-6 shrink-0 items-center justify-center overflow-hidden rounded-full text-[11px] font-semibold text-white"
        style={{ background: instance?.theme_color || "var(--accent)" }}
      >
        {instance?.avatar_url ? (
          <img src={instance.avatar_url} alt="" className="h-full w-full object-cover" />
        ) : (
          name.slice(0, 1).toUpperCase()
        )}
      </span>
      <span className="text-[13px] font-medium text-[var(--text-1)]">{name}</span>
    </div>
  );
};

// Animated "thinking" dots for an assistant turn that is running but has not
// emitted any visible content yet (the loading placeholder or a just-started run).
const AgentTypingDots: FC = () => (
  <div className="flex items-center gap-1 py-1" aria-label="思考中">
    <span className="h-1.5 w-1.5 animate-bounce rounded-full bg-[var(--text-3)] [animation-delay:-0.3s]" />
    <span className="h-1.5 w-1.5 animate-bounce rounded-full bg-[var(--text-3)] [animation-delay:-0.15s]" />
    <span className="h-1.5 w-1.5 animate-bounce rounded-full bg-[var(--text-3)]" />
  </div>
);

const AssistantMessage: FC = () => {
  // reserves space for action bar and compensates with `-mb` for consistent msg spacing
  // keeps hovered action bar from shifting layout (autohide doesn't support absolute positioning well)
  // for pt-[n] use -mb-[n + 6] & min-h-[n + 6] to preserve compensation
  const ACTION_BAR_PT = "pt-1.5";
  const ACTION_BAR_HEIGHT = `-mb-7.5 min-h-7.5 ${ACTION_BAR_PT}`;

  // Show typing dots while this turn is running but has produced no *visible*
  // output yet. Thinking text renders in a Reasoning block (auto-expanded while
  // thinking, collapses once done), so a thinking-only run keeps the dots until
  // a tool call or the final answer appears for a consistent running signal.
  // Message id equals the run id (see runToThreadMessage);
  // the synthetic loading bubble uses a `loading-` id that has no run.
  const messageId = useAuiState((s) => s.message.id);
  const showDots = useAgentRunStore((s) => {
    if (typeof messageId === "string" && messageId.startsWith("loading-")) return true;
    const r = s.runs[messageId as string];
    if (!r) return false;
    const running =
      r.status === "pending" || r.status === "planning" || r.status === "running";
    const noVisibleOutput =
      Object.keys(r.tool_calls).length === 0 && !r.final_answer;
    return running && noVisibleOutput;
  });

  return (
    <MessagePrimitive.Root
      data-slot="aui_assistant-message-root"
      data-role="assistant"
      className="fade-in slide-in-from-bottom-1 animate-in relative duration-150"
    >
      <AssistantIdentity />
      <div
        data-slot="aui_assistant-message-content"
        // [contain-intrinsic-size:auto_24px] fixes issue #4104, don't change without checking for regressions
        className="text-foreground px-2 leading-relaxed wrap-break-word [contain-intrinsic-size:auto_24px] [content-visibility:auto]"
      >
        {showDots && <AgentTypingDots />}
        <MessagePrimitive.GroupedParts
          groupBy={groupPartByType({
            reasoning: ["group-chainOfThought", "group-reasoning"],
            "tool-call": ["group-chainOfThought", "group-tool"],
            "mcp-app": [],
          })}
        >
          {({ part, children }) => {
            switch (part.type) {
              case "group-chainOfThought":
                return <div data-slot="aui_chain-of-thought">{children}</div>;
              case "group-reasoning": {
                const running = part.status.type === "running";
                return (
                  // 思考进行中自动展开，让推理实时可见；完成后折叠（历史消息 running=false）。
                  <ReasoningRoot defaultOpen={running}>
                    <ReasoningTrigger active={running} />
                    <ReasoningContent aria-busy={running}>
                      <ReasoningText>{children}</ReasoningText>
                    </ReasoningContent>
                  </ReasoningRoot>
                );
              }
              case "group-tool":
                return (
                  <ToolGroupRoot defaultOpen={true}>
                    <ToolGroupTrigger
                      count={part.indices.length}
                      active={part.status.type === "running"}
                    />
                    <ToolGroupContent>{children}</ToolGroupContent>
                  </ToolGroupRoot>
                );
              case "text":
                return <MarkdownText />;
              case "reasoning":
                return <Reasoning {...part} />;
              case "tool-call":
                return part.toolUI ?? <ToolFallback {...part} />;
              default:
                return null;
            }
          }}
        </MessagePrimitive.GroupedParts>
        <MessageError />
        <InlineTasks />
        <InlineArtifacts />
      </div>

      <div
        data-slot="aui_assistant-message-footer"
        className={cn("ms-2 flex items-center", ACTION_BAR_HEIGHT)}
      >
        <BranchPicker />
        <AssistantActionBar />
      </div>
    </MessagePrimitive.Root>
  );
};

/** Format bytes into human-readable file size. */
function formatFileSize(bytes: number | null | undefined): string {
  if (!bytes || bytes <= 0) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/** Fetch a sandbox file with auth headers and trigger a browser download. */
async function saveBlob(href: string, fallbackName: string): Promise<void> {
  try {
    const { blob, filename } = await downloadFile(href);
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename || fallbackName;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  } catch {
    // Download failed (e.g. instance not running / file not found).
  }
}

/** Inline artifact download chips rendered directly in the assistant message,
 *  so users can download generated files without navigating to the side panel. */
const InlineArtifacts: FC = () => {
  const messageId = useAuiState((s) => s.message.id);
  const artifacts = useAgentRunStore((s) => {
    if (typeof messageId !== "string" || messageId.startsWith("loading-")) return [];
    return s.runs[messageId]?.artifacts ?? [];
  });
  const downloadable = artifacts.filter((a) => a.url);
  if (downloadable.length === 0) return null;
  return (
    <div className="mt-3 flex flex-wrap gap-2">
      {downloadable.map((a) => {
        const sizeStr = formatFileSize(a.size);
        return (
          <button
            key={a.id}
            type="button"
            onClick={() => void saveBlob(a.url!, a.name)}
            title={`下载 ${a.name}`}
            className="inline-flex items-center gap-2 rounded-lg border border-[var(--border)] bg-[var(--panel-2)] px-3 py-1.5 text-[13px] text-[var(--text-1)] transition-colors hover:border-[var(--accent)] hover:bg-[var(--hover)]"
          >
            <FileIcon size={14} className="shrink-0 text-[var(--text-2)]" />
            <span className="max-w-[200px] truncate font-medium">{a.name}</span>
            {sizeStr && (
              <span className="shrink-0 font-mono text-[11px] text-[var(--text-3)]">
                {sizeStr}
              </span>
            )}
            <DownloadIcon size={13} className="shrink-0 text-[var(--accent)]" />
          </button>
        );
      })}
    </div>
  );
};

/** 本轮对话里创建或推进的任务卡片。
 *
 *  只读当前消息对应 run 的快照，不读工作区全局任务——历史消息下的卡片应当停在
 *  它当时的样子，而不是被后续几轮的状态变化改写。 */
const InlineTasks: FC = () => {
  const messageId = useAuiState((s) => s.message.id);
  const tasks = useAgentRunStore((s) => {
    if (typeof messageId !== "string" || messageId.startsWith("loading-")) return undefined;
    return s.runs[messageId]?.tasks;
  });
  const list = tasks ? Object.values(tasks) : [];
  if (list.length === 0) return null;
  return (
    <div className="mt-3 space-y-1.5">
      {list.map((t) => (
        <TaskCard key={t.id} task={t} />
      ))}
    </div>
  );
};

const AssistantActionBar: FC = () => {
  return (
    <ActionBarPrimitive.Root
      hideWhenRunning
      autohide="not-last"
      className="aui-assistant-action-bar-root text-muted-foreground col-start-3 row-start-2 -ms-1 flex gap-1"
    >
      <ActionBarPrimitive.Copy asChild>
        <TooltipIconButton tooltip="Copy">
          <AuiIf condition={(s) => s.message.isCopied}>
            <CheckIcon />
          </AuiIf>
          <AuiIf condition={(s) => !s.message.isCopied}>
            <CopyIcon />
          </AuiIf>
        </TooltipIconButton>
      </ActionBarPrimitive.Copy>
      <ActionBarPrimitive.Reload asChild>
        <TooltipIconButton tooltip="Refresh">
          <RefreshCwIcon />
        </TooltipIconButton>
      </ActionBarPrimitive.Reload>
      <ActionBarMorePrimitive.Root>
        <ActionBarMorePrimitive.Trigger asChild>
          <TooltipIconButton
            tooltip="More"
            className="data-[state=open]:bg-accent"
          >
            <MoreHorizontalIcon />
          </TooltipIconButton>
        </ActionBarMorePrimitive.Trigger>
        <ActionBarMorePrimitive.Content
          side="bottom"
          align="start"
          className="aui-action-bar-more-content bg-popover text-popover-foreground z-50 min-w-32 overflow-hidden rounded-md border p-1 shadow-md"
        >
          <ActionBarPrimitive.ExportMarkdown asChild>
            <ActionBarMorePrimitive.Item className="aui-action-bar-more-item hover:bg-accent hover:text-accent-foreground focus:bg-accent focus:text-accent-foreground flex cursor-pointer items-center gap-2 rounded-sm px-2 py-1.5 text-sm outline-none select-none">
              <DownloadIcon className="size-4" />
              Export as Markdown
            </ActionBarMorePrimitive.Item>
          </ActionBarPrimitive.ExportMarkdown>
        </ActionBarMorePrimitive.Content>
      </ActionBarMorePrimitive.Root>
    </ActionBarPrimitive.Root>
  );
};

// User identity row (name + avatar of the logged-in user), flush to the far
// right: name then avatar, avatar at the rightmost edge.
const UserIdentity: FC = () => {
  const user = useWorkbenchStore((s) => s.currentUser);
  const name = user?.name || "我";
  return (
    <div className="mb-1 flex items-center gap-2">
      <span className="max-w-[200px] truncate text-[13px] font-medium text-[var(--text-1)]">
        {name}
      </span>
      <span className="flex h-6 w-6 shrink-0 items-center justify-center overflow-hidden rounded-full bg-[var(--accent)] text-[11px] font-semibold text-white">
        {user?.avatar_url ? (
          <img src={user.avatar_url} alt="" className="h-full w-full object-cover" />
        ) : (
          name.slice(0, 1).toUpperCase()
        )}
      </span>
    </div>
  );
};

const UserMessage: FC = () => {
  return (
    <MessagePrimitive.Root
      data-slot="aui_user-message-root"
      data-role="user"
      className="fade-in slide-in-from-bottom-1 animate-in flex flex-col items-end px-2 duration-150 [contain-intrinsic-size:auto_60px] [content-visibility:auto]"
    >
      <UserIdentity />
      <UserMessageAttachments />

      <div className="aui-user-message-content-wrapper relative max-w-[85%] min-w-0">
        <div className="aui-user-message-content peer bg-muted text-foreground rounded-2xl px-4 py-2.5 wrap-break-word empty:hidden">
          <MessagePrimitive.Parts />
        </div>
        <div className="aui-user-action-bar-wrapper absolute start-0 top-1/2 -translate-x-full -translate-y-1/2 pe-2 peer-empty:hidden">
          <UserActionBar />
        </div>
      </div>

      <BranchPicker
        data-slot="aui_user-branch-picker"
        className="mt-1 -me-1 justify-end"
      />
    </MessagePrimitive.Root>
  );
};

const UserActionBar: FC = () => {
  return (
    <ActionBarPrimitive.Root
      hideWhenRunning
      autohide="not-last"
      className="aui-user-action-bar-root flex flex-col items-end"
    >
      <ActionBarPrimitive.Edit asChild>
        <TooltipIconButton tooltip="Edit" className="aui-user-action-edit p-4">
          <PencilIcon />
        </TooltipIconButton>
      </ActionBarPrimitive.Edit>
    </ActionBarPrimitive.Root>
  );
};

const EditComposer: FC = () => {
  return (
    <MessagePrimitive.Root
      data-slot="aui_edit-composer-wrapper"
      className="flex flex-col px-2"
    >
      <ComposerPrimitive.Root className="aui-edit-composer-root bg-muted ms-auto flex w-full max-w-[85%] flex-col rounded-2xl">
        <ComposerPrimitive.Input
          className="aui-edit-composer-input text-foreground min-h-14 w-full resize-none bg-transparent p-4 text-sm outline-none"
          autoFocus
        />
        <div className="aui-edit-composer-footer mx-3 mb-3 flex items-center gap-2 self-end">
          <ComposerPrimitive.Cancel asChild>
            <Button variant="ghost" size="sm">
              Cancel
            </Button>
          </ComposerPrimitive.Cancel>
          <ComposerPrimitive.Send asChild>
            <Button size="sm">Update</Button>
          </ComposerPrimitive.Send>
        </div>
      </ComposerPrimitive.Root>
    </MessagePrimitive.Root>
  );
};

const BranchPicker: FC<BranchPickerPrimitive.Root.Props> = ({
  className,
  ...rest
}) => {
  return (
    <BranchPickerPrimitive.Root
      hideWhenSingleBranch
      className={cn(
        "aui-branch-picker-root text-muted-foreground -ms-2 me-2 inline-flex items-center text-xs",
        className,
      )}
      {...rest}
    >
      <BranchPickerPrimitive.Previous asChild>
        <TooltipIconButton tooltip="Previous">
          <ChevronLeftIcon />
        </TooltipIconButton>
      </BranchPickerPrimitive.Previous>
      <span className="aui-branch-picker-state font-medium">
        <BranchPickerPrimitive.Number /> / <BranchPickerPrimitive.Count />
      </span>
      <BranchPickerPrimitive.Next asChild>
        <TooltipIconButton tooltip="Next">
          <ChevronRightIcon />
        </TooltipIconButton>
      </BranchPickerPrimitive.Next>
    </BranchPickerPrimitive.Root>
  );
};
