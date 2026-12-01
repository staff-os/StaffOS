"""MemoryConsolidation —— 记忆整理作业：产新版，不改源。

对位 Managed Agents 的 **Dreams**（``docs/Claude-Managed-Agents调研与借鉴分析.md``
§2.17）：输入一个记忆库 + 若干会话，输出一个**新的**记忆库，输入永不被修改。

我们这边此前只有两种形态，都不是这个形状：

- QwenPaw 引擎自己的 ``auto_dream`` 直接改写 ``digest/summary.md`` —— 就地覆盖，
  没有可对比的旧版，整理坏了没有回头路；
- ``MemoryWriteRecord`` 是写入审计流水（只存 sha256，不存内容），能回答「有没有
  被动过」，回答不了「整理前长什么样」。

所以这张表存的是**整理结果本身**（``output``），而不是像审计行那样只存 hash：
它不是既有记忆的副本，是一份还没被采纳的**提案**——用户要能读到它、跟现状比、
然后决定采不采纳。采纳才会经 ``memory_service.write_memory_path`` 落进记忆目录，
那一步照旧过只读闸、照旧落审计行。不采纳就一直是一条记录，源文件一个字没动。
"""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel


class ConsolidationStatus:
    """作业状态。取值与官方 Dreams 一致。"""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELED = "canceled"

    #: 还会变的状态。同一个实例上只允许有一个。
    ACTIVE = (PENDING, RUNNING)


class MemoryConsolidation(BaseModel):
    __tablename__ = "memory_consolidations"
    __table_args__ = (
        # 查询永远是「某个实例按时间倒序」。
        Index(
            "ix_memory_consolidations_instance_created",
            "instance_id", "created_at",
        ),
    )

    instance_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("instances.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=ConsolidationStatus.PENDING,
    )
    #: 用户给这次整理的额外要求。官方上限 4096 字符，这里同口径。
    instructions: Mapped[str] = mapped_column(Text, nullable=False, default="")
    #: 发起人。
    actor: Mapped[str] = mapped_column(String(36), nullable=False)

    #: 这次整理读了哪些文件：``[{"path": ..., "hash": ..., "size": ...}, ...]``。
    #: 存清单而不是内容——采纳前要能判断「源文件在这之后有没有又被改过」，
    #: 那件事只需要 hash；而整理结果本身在 ``output`` 里已经有了。
    source_manifest: Mapped[list | None] = mapped_column(JSONB, nullable=True)

    #: 整理产出的新版正文。这是提案，不是已生效的记忆。
    output: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: 失败原因（``status == failed`` 时）。
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    #: 采纳时间。空 = 还只是一份提案，源记忆没被动过。
    adopted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    #: 采纳时写到哪个路径（workspace 相对路径，与 memory API 同口径）。
    adopted_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
