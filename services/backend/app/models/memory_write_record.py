"""MemoryWriteRecord — 记忆文件每次写入的不可变审计行。

记忆本身是 agent workspace 里的裸文件（走 RemoteFS 读写），写坏了没有回滚点，
写进了敏感信息也没法在保留审计痕的前提下清除。这张表补的是「谁、什么时候、动了
哪个文件、内容长什么样」。

**刻意不存内容本身**，只存 sha256。记忆里可能有敏感信息，把它复制进数据库等于
又多一份要保护的副本 —— 而审计要回答的是「有没有被动过」，hash 就够了。redact
之后原内容确实找不回来，那是这个取舍的代价，也是 redact 的本意。
"""

from sqlalchemy import ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel


class MemoryWriteRecord(BaseModel):
    __tablename__ = "memory_write_records"
    __table_args__ = (
        # 审计查询永远是「某个实例按时间倒序」或「某个文件的全部改动」。
        Index(
            "ix_memory_write_records_instance_created",
            "instance_id", "created_at",
        ),
        Index("ix_memory_write_records_instance_path", "instance_id", "path"),
    )

    instance_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("instances.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    # 相对 agent workspace 根的路径，与 memory API 用的是同一套口径。
    path: Mapped[str] = mapped_column(String(500), nullable=False)
    # 'write'（写入或覆盖）/ 'redact'（抹内容留痕）
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    # 触发写入的人。自动提取没有具体的人，记 'agent'。
    actor: Mapped[str] = mapped_column(String(36), nullable=False)
    # 写入来源：manual（用户在界面上编辑）/ auto（对话自动提取）/ api。
    source: Mapped[str] = mapped_column(String(16), nullable=False)
