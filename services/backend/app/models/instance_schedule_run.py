"""InstanceScheduleRun — 定时任务每次触发的历史记录。

``InstanceSchedule.last_*`` 那一组字段只留得住**最后一次**：任务昨天连着失败五次、
今天成功了，界面上就只剩「成功」。排查「它什么时候开始不对的」需要历史。

这张表与 ``last_*`` 并存而不是取代它：列表页按 ``last_status`` 渲染状态灯，一次
查询就够，不必为每行再去翻历史。两者由同一批
``instance_schedule_service._mark_*`` 函数同时更新。
"""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel


class InstanceScheduleRun(BaseModel):
    __tablename__ = "instance_schedule_runs"
    __table_args__ = (
        # 历史列表永远是「某个任务按时间倒序取前 N 条」，复合索引直接喂这个查询。
        Index(
            "ix_instance_schedule_runs_schedule_created",
            "schedule_id", "created_at",
        ),
    )

    schedule_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("instance_schedules.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    # 'schedule'（到点自动触发）/ 'manual'（用户点了「立即运行」）。
    # 上线前试跑与真实定时跑混在一起会让失败率失真，所以分开记。
    trigger: Mapped[str] = mapped_column(String(16), nullable=False)
    # 'running' / 'success' / 'failed' / 'offline' / 'timeout' / 'budget'
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    # 失败分级：rate_limit / resource_gone / offline / timeout / budget / internal。
    # 与 ``status`` 分开是因为同一个 status='failed' 底下有性质完全不同的原因，
    # 而处置规则（计不计失败数、要不要自动暂停）看的是这个。
    error_type: Mapped[str | None] = mapped_column(String(24), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 这一次触发建的工作台会话。任务失败在建会话之前时为空。
    session_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
