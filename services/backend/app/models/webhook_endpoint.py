"""WebhookEndpoint — 外部系统订阅实例事件的出站推送地址。

SSE 要求订阅方在线。对外部系统集成（已有 ``InstanceApiKey`` 那条外部 API 通道）
来说，「会话停下来等人」「定时任务失败」这类事件需要能推过去。

**这不是持久事件日志**，见 ``webhook_delivery`` 的模块文档：不保证送达、不保证
顺序、payload 只带 type + id。需要完整观测请走 API 对账。
"""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel


class WebhookEndpoint(BaseModel):
    __tablename__ = "webhook_endpoints"

    instance_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("instances.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    url: Mapped[str] = mapped_column(String(500), nullable=False)
    # 用于 HMAC-SHA256 签名。明文存 —— 签名双方都要拿到同一份，单向 hash 用不了。
    # 它只能证明「这条推送来自我们」，不承载任何权限。
    secret: Mapped[str] = mapped_column(String(64), nullable=False)
    # 订阅的事件类型列表。空列表 = 订阅全部。
    event_types: Mapped[list] = mapped_column(
        JSONB, nullable=False, server_default="[]",
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true", nullable=False,
    )
    # 连续失败次数。到 _MAX_FAILURES 自动停用 —— 一个已经废弃的地址不该让我们
    # 每次事件都去撞一次超时。
    consecutive_failures: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False,
    )
    last_delivery_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    last_error: Mapped[str | None] = mapped_column(String(200), nullable=True)
