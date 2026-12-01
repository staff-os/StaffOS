"""Portal webhook 订阅管理 — 实例出站事件推送地址的 CRUD。

与 `app/api/webhooks.py` 方向相反：那个是**入站**（飞书等渠道回调打进来），
这里是**出站**（我们把事件推给外部系统）。

推送的约束（只推 type + id、不保证顺序、不是持久日志）见
`app/services/webhook_delivery.py` 的模块文档。
"""

from __future__ import annotations

import logging
from datetime import datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_db
from app.core.exceptions import BadRequestError, NotFoundError
from app.core.security import get_current_user
from app.models.base import not_deleted
from app.models.instance_member import InstanceRole
from app.models.user import User
from app.models.webhook_endpoint import WebhookEndpoint
from app.schemas.common import ApiResponse
from app.services import instance_member_service, webhook_delivery

logger = logging.getLogger(__name__)

router = APIRouter()


# ── Schemas ──────────────────────────────────────────────


class WebhookInfo(BaseModel):
    """订阅地址（不含 secret）。"""

    id: str
    name: str
    url: str
    event_types: list[str]
    is_active: bool
    consecutive_failures: int
    last_delivery_at: datetime | None = None
    last_error: str | None = None
    created_at: datetime


class CreateWebhookRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    url: str = Field(..., min_length=1, max_length=500)
    # 空列表 = 订阅全部事件
    event_types: list[str] = Field(default_factory=list)

    @field_validator("url")
    @classmethod
    def _https_only(cls, v: str) -> str:
        """只收 http(s)。推送带签名但不带 payload 敏感数据，http 允许但不推荐。"""
        if not v.startswith(("http://", "https://")):
            raise ValueError("URL 必须以 http:// 或 https:// 开头")
        return v

    @field_validator("event_types")
    @classmethod
    def _known_types(cls, v: list[str]) -> list[str]:
        unknown = [t for t in v if t not in webhook_delivery.ALL_EVENT_TYPES]
        if unknown:
            raise ValueError(f"未知的事件类型: {', '.join(unknown)}")
        return v


class UpdateWebhookRequest(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=64)
    event_types: list[str] | None = None
    is_active: bool | None = None


class CreateWebhookResponse(WebhookInfo):
    """创建时附带 secret —— 仅此一次，用于订阅方校验签名。"""

    secret: str


class WebhookTestResponse(BaseModel):
    ok: bool
    detail: str


# ── Endpoints ────────────────────────────────────────────


async def _load(instance_id: str, webhook_id: str, db: AsyncSession) -> WebhookEndpoint:
    row = (await db.execute(
        select(WebhookEndpoint).where(
            WebhookEndpoint.id == webhook_id,
            WebhookEndpoint.instance_id == instance_id,
            not_deleted(WebhookEndpoint),
        )
    )).scalar_one_or_none()
    if row is None:
        raise NotFoundError("Webhook 不存在", "errors.webhook.not_found")
    return row


@router.get("/{instance_id}/webhooks", response_model=ApiResponse[list[WebhookInfo]])
async def list_webhooks(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.admin, db
    )
    rows = (await db.execute(
        select(WebhookEndpoint).where(
            WebhookEndpoint.instance_id == instance_id,
            not_deleted(WebhookEndpoint),
        ).order_by(WebhookEndpoint.created_at.asc())
    )).scalars().all()
    return ApiResponse(data=[
        WebhookInfo.model_validate(r, from_attributes=True) for r in rows
    ])


@router.get("/{instance_id}/webhook-events", response_model=ApiResponse[list[str]])
async def list_webhook_event_types(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """可订阅的事件类型。前端据此渲染勾选框，不用在两边各写一份常量。"""
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.viewer, db
    )
    return ApiResponse(data=list(webhook_delivery.ALL_EVENT_TYPES))


@router.post("/{instance_id}/webhooks", response_model=ApiResponse[CreateWebhookResponse])
async def create_webhook(
    instance_id: str,
    body: CreateWebhookRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.admin, db
    )
    row = WebhookEndpoint(
        instance_id=instance_id,
        name=body.name,
        url=body.url,
        secret=webhook_delivery.generate_secret(),
        event_types=body.event_types,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)

    data = CreateWebhookResponse.model_validate(
        {**WebhookInfo.model_validate(row, from_attributes=True).model_dump(),
         "secret": row.secret},
    )
    return ApiResponse(data=data)


@router.put("/{instance_id}/webhooks/{webhook_id}", response_model=ApiResponse[WebhookInfo])
async def update_webhook(
    instance_id: str,
    webhook_id: str,
    body: UpdateWebhookRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.admin, db
    )
    row = await _load(instance_id, webhook_id, db)

    if body.name is not None:
        row.name = body.name
    if body.event_types is not None:
        unknown = [
            t for t in body.event_types if t not in webhook_delivery.ALL_EVENT_TYPES
        ]
        if unknown:
            raise BadRequestError(
                f"未知的事件类型: {', '.join(unknown)}",
                "errors.webhook.unknown_event_type",
            )
        row.event_types = body.event_types
    if body.is_active is not None:
        row.is_active = body.is_active
        if body.is_active:
            # 重新启用 = 用户认为对面修好了。不清零的话它撞一次失败就又到上限了。
            row.consecutive_failures = 0
            row.last_error = None

    await db.commit()
    await db.refresh(row)
    return ApiResponse(data=WebhookInfo.model_validate(row, from_attributes=True))


@router.delete("/{instance_id}/webhooks/{webhook_id}", response_model=ApiResponse[dict])
async def delete_webhook(
    instance_id: str,
    webhook_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.admin, db
    )
    row = await _load(instance_id, webhook_id, db)
    row.soft_delete()
    await db.commit()
    return ApiResponse(data={"id": webhook_id})


@router.post(
    "/{instance_id}/webhooks/{webhook_id}/test",
    response_model=ApiResponse[WebhookTestResponse],
)
async def test_webhook(
    instance_id: str,
    webhook_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """同步投一条 ``ping``，不重试 —— 用户在等一个即时答复。"""
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.admin, db
    )
    await _load(instance_id, webhook_id, db)
    ok, detail = await webhook_delivery.send_test_event(webhook_id)
    return ApiResponse(data=WebhookTestResponse(ok=ok, detail=detail))
