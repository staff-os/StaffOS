"""DispatchRun — 统一工作入口里一次「目标 → 交付」的编排状态机。

与 ``TriageDecision`` 的分工：TriageDecision 记的是一次「由谁来做」的判断
（一个目标一条，可幂等复用）；DispatchRun 记的是围绕这个判断展开的**执行过程**
—— 委派了谁、拿回什么、花了多少、现在停在哪一步。一次 DispatchRun 可以引用一条
TriageDecision，也可以在用户改需求后重新决策而引用新的一条。

它同时是 run 树的根：子 Agent 的 ``AgentRun`` 通过 ``dispatch_run_id`` 挂上来，
所以一个用户回合能展开成多个 Agent 的执行，而不再是「一个会话绑一个实例」。
"""

from enum import Enum

from sqlalchemy import Boolean, ForeignKey, Index, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel


class DispatchState(str, Enum):
    """编排状态。每个状态转移都可枚举，便于测试与回溯。"""

    planning = "planning"                    # 正在召回候选并判断由谁来做
    awaiting_confirm = "awaiting_confirm"    # 有副作用的动作等用户确认
    # 信息不足以判断，助手已在单聊里反问，等用户下一句作答。与 awaiting_confirm
    # 的区别是没有确认端点可点：出口就是用户在会话里正常回一句话，那句话会开出
    # 新一轮 run 并把这轮的问答一并带上（见 orchestrator._absorb_clarification）。
    clarifying = "clarifying"
    # 反问已被回答，这条 run 到此结束，接力棒交给了新一轮。属终态。
    clarified = "clarified"
    delegating = "delegating"                # 已定人，正在委派执行
    summarizing = "summarizing"              # 多人协作后汇总产出
    done = "done"
    failed = "failed"
    cancelled = "cancelled"
    # 用户在群聊里点了「退回单聊继续」：群协作这条路他不要了。与 cancelled 的
    # 区别是这件事没被取消 —— 用户回到单聊接着办，只是不再靠这群人。群保留不删
    # （它已经有首条消息与成员，删掉等于毁掉一段可回溯的记录）。
    abandoned = "abandoned"


# 终态集合：到了这些状态就不再流转，也不允许再确认
TERMINAL_STATES = frozenset({
    DispatchState.done, DispatchState.failed, DispatchState.cancelled,
    DispatchState.abandoned, DispatchState.clarified,
})


class DispatchRun(BaseModel):
    __tablename__ = "dispatch_runs"
    __table_args__ = (
        Index(
            "ix_dispatch_run_session",
            "session_id",
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index(
            "ix_dispatch_run_user_state",
            "user_id",
            "state",
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False, index=True,
    )
    # 承载这次编排的任务会话（kind == dispatch）
    session_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("workbench_sessions.id"), nullable=False,
    )

    objective: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(
        String(20), default=DispatchState.planning, nullable=False,
    )

    # 本轮决策的留痕引用；决策可演进，所以每轮可能指向不同记录
    triage_decision_id: Mapped[str | None] = mapped_column(String(36), nullable=True)

    # 计划出的动作序列与执行结果。形如
    # [{"kind": "delegate", "instance_id": ..., "status": ..., "latency_ms": ...}]
    actions: Mapped[list | None] = mapped_column(JSONB, nullable=True, default=list)
    # 委派回来的正文汇总（多人时是拼接后的结果）
    summary: Mapped[str] = mapped_column(Text, default="", nullable=False)
    # 失败原因；state == failed 时必填
    error: Mapped[str] = mapped_column(Text, default="", nullable=False)

    # 预算消耗：{"input_tokens": n, "output_tokens": n, "delegations": n}
    budget_used: Mapped[dict | None] = mapped_column(JSONB, nullable=True, default=dict)

    # 质量评价结果：{"status": "success|partial|failed", "rating": 1-5, "note": "...", "evaluated_by": "...", "evaluated_at": "..."}
    outcome: Mapped[dict | None] = mapped_column(JSONB, nullable=True, default=dict)

    # 协作群（workspace）关联：用户在建群方案卡上确认后创建的工作区，
    # 被委派的 AI 员工在群里直接回复，用户可直观感受拟人化参与。
    # 群建出来就是正式群，闲置的由「N 天无消息自动归档」收走。
    workspace_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("workspaces.id", ondelete="SET NULL"), nullable=True,
    )
    # 是否已向用户弹出过"保存为群组"的提示。**只剩存量意义**：建群即转正之后
    # 不再有这个提示，新 run 一律为 false。
    convert_prompted: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False,
    )

    # 建群方案：摆给用户的那张卡的内容，形如
    # {"group_name": "...", "goal": "...", "members": [{"instance_id","name","role",
    #  "online"}], "coordinator_id": "...", "context": {"messages": n,
    #  "attachments": n}, "note": "用户的补充说明"}
    #
    # 存下来而不是每次重算，是因为它要被三处读到、而且都在**另一个请求**里：
    # confirm 之后建群（群名、成员职责）、刷新页面后重建方案卡、任务完成后的
    # 建群成功卡。重算意味着再召回一次候选、再问一次 LLM，还未必给出同一个群名。
    group_plan: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    # 反问的那一句（``state == clarifying`` 时非空）。单独一列而不是塞进
    # ``group_plan``：那个字段的含义是「建群方案」，让它同时指代一句反问，下一个
    # 读到的人就得先分辨这条 run 到底走的哪条路。
    #
    # 要存下来，是因为它在**下一个请求**里才被读到：用户回答后要把「我问的 + 他
    # 答的」并进新一轮的目标（``_absorb_clarification``），只在事件流里活不过一次
    # 刷新。
    clarify_question: Mapped[str] = mapped_column(Text, default="", nullable=False)
