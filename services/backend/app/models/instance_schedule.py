"""InstanceSchedule — 实例级定时任务（cron 周期 / once 一次性触发）。"""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel


class InstanceSchedule(BaseModel):
    """按设定时间自动向实例发送 prompt 驱动 agent 执行任务。

    schedule_type='cron' 时用 cron_expr（按平台服务器本地时区计算）；
    schedule_type='once' 时用 run_at，触发后自动置 is_active=False。
    """

    __tablename__ = "instance_schedules"

    instance_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("instances.id", ondelete="CASCADE"), nullable=False, index=True
    )
    created_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    schedule_type: Mapped[str] = mapped_column(
        String(10), default="cron", server_default="cron", nullable=False
    )
    cron_expr: Mapped[str | None] = mapped_column(String(50), nullable=True)
    run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    message_template: Mapped[str] = mapped_column(Text, default="", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    timeout_minutes: Mapped[int] = mapped_column(
        Integer, default=30, server_default="30", nullable=False
    )
    consecutive_failures: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    # 被系统自动暂停的原因（``is_active`` 同时置 False）。用户手动停用时为空 ——
    # 界面要区分「我关的」和「系统替我关的」，后者得给出为什么，否则用户只会看到
    # 任务莫名其妙不跑了。见 ``instance_schedule_service._classify_failure``。
    paused_reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # 该定时任务的 token 上限，按**历次触发累计**判定（不是单次运行）。NULL = 无预算。
    # 每次触发都新建一条会话，所以「拷到会话上」的做法在这里永远卡不住 —— 单次
    # 触发只有一轮 run，门禁执行时已用量恒为 0。定时任务真正的敞口也是累计：
    # 天天跑、没人看。单次跑飞由 timeout_minutes 的墙钟兜底。
    budget_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_succeeded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_session_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    is_proactive: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False,
    )

    instance = relationship("Instance")
