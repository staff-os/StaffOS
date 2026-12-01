import { ArrowRight, UserPlus } from 'lucide-react'

// Guidance shown when the org has no AI employees to talk to.
// AgentOS renders inside a same-origin <iframe> embedded by the portal, so the
// portal routes (/instances/create) must be navigated on the TOP window to
// break out of the frame. When running standalone, window.top === window so
// this degrades gracefully.
function navTop(path: string) {
  const top = window.top ?? window
  top.location.href = path
}

export function EmptyEmployees() {
  return (
    <div className="flex flex-1 place-items-center justify-center bg-[var(--panel)] p-8">
      <div className="flex max-w-[440px] flex-col items-center gap-3 rounded-2xl border border-[var(--border)] bg-white px-8 py-9 text-center shadow-[0_8px_32px_-8px_rgba(15,20,40,0.06)]">
        <div className="mb-1 grid h-[60px] w-[60px] place-items-center rounded-2xl bg-[var(--accent-soft)] text-[var(--accent)]">
          <UserPlus size={32} />
        </div>
        <h2 className="m-0 text-[17px] font-semibold text-[var(--text-0)]">还没有任何 AI 员工</h2>
        <p className="m-0 text-[13.5px] leading-[1.65] text-[var(--text-2)]">
          智能工作台需要至少一位 AI 员工才能开始对话。
          <br />
          请先创建一位 AI 员工——可以从模板快速部署，也可以自定义配置。
        </p>
        <button
          type="button"
          onClick={() => navTop('/instances/create')}
          className="mt-2 inline-flex cursor-pointer items-center gap-1.5 rounded-lg bg-[var(--accent)] px-[18px] py-[9px] text-[13.5px] font-medium text-white transition-colors hover:bg-[var(--accent-strong)]"
        >
          <span>前往创建 AI 员工</span>
          <ArrowRight size={14} />
        </button>
        <p className="mt-1 text-[12px] text-[var(--text-3)]">创建完成后回到这里就可以开始对话了。</p>
      </div>
    </div>
  )
}
