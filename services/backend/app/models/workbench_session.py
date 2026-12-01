"""WorkbenchSession — a conversation session in the Agent Workbench."""

from datetime import datetime
from enum import Enum

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel


class SessionKind(str, Enum):
    """会话的对话对象类型。决定 ``instance_id`` 是否必填。"""

    agent = "agent"
    dispatch = "dispatch"
    # 外部 API 调用产生的会话（通过 API Key 认证）
    external = "external"


class WorkbenchSession(BaseModel):
    __tablename__ = "workbench_sessions"
    __table_args__ = (
        Index(
            "ix_workbench_session_workspace_user",
            "workspace_id",
            "user_id",
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index(
            "ix_workbench_session_user_status",
            "user_id",
            "status",
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index(
            "ix_workbench_session_project",
            "project_id",
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    workspace_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("workspaces.id"), nullable=False, index=True,
    )
    # 会话所属项目（资源隔离边界）。历史会话由迁移回填到组织默认项目。
    project_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="SET NULL"), nullable=True,
    )
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False, index=True,
    )
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="active", nullable=False)

    # 会话类型：
    #   agent    — 绑定一个 AI 员工的单聊，instance_id 必填（既有全部会话）
    #   dispatch — 统一工作入口的任务会话，对话对象是平台调度器，instance_id 为空，
    #              每轮由 DispatchRun 决定委派给谁
    kind: Mapped[str] = mapped_column(
        String(16), default=SessionKind.agent, server_default="agent", nullable=False,
    )

    conversation_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("conversations.id"), nullable=True,
    )

    # The AI employee instance this session converses with. Nullable for
    # backward compatibility with sessions created before per-session binding.
    instance_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("instances.id"), nullable=True, index=True,
    )

    skill_config: Mapped[list | None] = mapped_column(JSONB, nullable=True, default=list)
    kb_config: Mapped[list | None] = mapped_column(JSONB, nullable=True, default=list)
    model_override: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # 思考强度（low / medium / high / max）。与 model_override 一起构成官方
    # Managed Agents 的 `model.effort` 那一对，独立成列而不是编进 model_override：
    # 两者的取值域、校验、以及「谁认这个字段」都不一样（模型名各引擎自定，
    # effort 目前只有 dataagent 认），挤在一个字符串里迟早要拆。
    # 空 = 沿用引擎自身默认，与 model_override 同语义。
    effort_override: Mapped[str | None] = mapped_column(String(16), nullable=True)

    # 建会话那一刻这个 AI 员工的配置版本（见 AgentConfigVersion）。用于事后归因
    # 与「配置在会话开始后变过没有」的提示。**不影响运行**：配置烘在 Pod 里，
    # 不是每轮下发的，钉住的是记录不是行为。
    # dispatch 会话与不绑实例的会话为空。
    agent_config_version: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # 建会话那一刻这个 AI 员工绑定的托管环境。与 agent_config_version 同款语义：
    # **不影响运行**（环境规格烘在 Pod 里，不是每轮下发的），只用于事后归因
    # 「这次任务跑在什么沙箱规格与网络策略上」。未绑环境的实例为空。
    environment_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("environments.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )

    # 创建这条会话的定时任务。定时任务每次触发都新建会话，累计用量要靠这个键
    # 跨会话求和（InstanceSchedule.last_session_id 只留最后一条，做不了累计）。
    # 非定时任务创建的会话为空。
    schedule_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey(
            "instance_schedules.id",
            name="fk_workbench_sessions_schedule_id",
            ondelete="SET NULL",
        ),
        nullable=True, index=True,
    )
    # 本会话的 token 硬上限。NULL = 无预算（既有会话与不挂预算的新会话）。
    # 已用量不冗余存在这里，而是按 AgentRun 实时聚合（见 services/session_budget.py）：
    # 单一事实来源，且「调高预算自动恢复」直接由派生量落出来，没有状态要清。
    budget_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 预算被移除的时刻。移除是**单向**的：移除过就不能再挂回来，否则「快超了就
    # 先摘掉预算」是一条绕过路径，预算等于没设。非空即「此会话永久无预算」。
    budget_removed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )

    last_message_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None,
    )
    last_message_preview: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    message_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
