"""ExternalIdempotencyKey — 外部 API 的重放保护。

集成方的重试是常态：网关 502、连接超时、调度器重投，同一条业务消息可能被打进来
好几次。没有这张表，每一次都会真的跑一轮——扣一轮 token、发一次外部动作、在会话
里多出一条回复。

一行记录就是一次「这个键占住了」的声明，`(api_key_id, external_user, key_hash)`
唯一。三段式与 DataAgent 应用中心一致：先占位（``in_flight``），run 起来后绑上
``run_id``，收尾时写回结果转 ``completed``；这一轮失败则整行软删，让调用方还能重试
——把失败的键永久占住比不做幂等更糟。
"""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel

#: 占位中（上一次调用还在跑）
IDEMPOTENCY_IN_FLIGHT = "in_flight"
#: 已完成，命中即回放
IDEMPOTENCY_COMPLETED = "completed"


class ExternalIdempotencyKey(BaseModel):
    __tablename__ = "external_idempotency_keys"
    __table_args__ = (
        # 唯一性只在未删除的行之间成立：失败释放走软删（全站规矩），
        # 完整唯一索引会让释放过的键再也用不了。
        Index(
            "uq_external_idempotency_active",
            "api_key_id", "external_user", "key_hash",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    api_key_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("instance_api_keys.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    #: 调用方给的终端用户标识。同一把 Key 服务多个终端用户时，键各算各的。
    external_user: Mapped[str] = mapped_column(String(128), nullable=False)
    #: Idempotency-Key 头的 SHA-256。原文不落库，与 API Key 同口径。
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    #: 请求要件（query + conversation_id）的 SHA-256。同一个键配不同的请求体是
    #: 调用方的 bug，回放旧结果会把错误藏起来，所以要认出来并拒掉。
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)

    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=IDEMPOTENCY_IN_FLIGHT,
    )
    run_id: Mapped[str | None] = mapped_column(String(36), nullable=True, default=None)
    session_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True, default=None,
    )
    message_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True, default=None,
    )
    #: 回放用的完整回复正文。
    answer: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)

    #: 过期后这一行不再挡路：占位中的行超时视为上一次调用已经烂尾，
    #: 已完成的行超时则不再回放，当作一次新调用。
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )
