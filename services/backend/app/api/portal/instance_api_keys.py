"""Portal API Key management — CRUD for instance API keys.

These endpoints use JWT auth (not API Key auth) and require instance admin
role.  The full key plaintext is returned only once on creation; subsequent
reads only show the prefix.
"""

from __future__ import annotations

import logging
from datetime import datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.api_key_auth import (
    generate_api_key,
    get_display_prefix,
    hash_api_key,
)
from app.core.deps import get_db
from app.core.security import get_current_user
from app.models.instance_api_key import InstanceApiKey
from app.models.instance_member import InstanceRole
from app.models.user import User
from app.schemas.common import ApiResponse
from app.services import instance_member_service

logger = logging.getLogger(__name__)

router = APIRouter()


# ── Schemas ──────────────────────────────────────────────


class ApiKeyInfo(BaseModel):
    """API Key 信息（不含明文）。"""
    id: str
    name: str
    key_prefix: str
    is_active: bool
    last_used_at: datetime | None = None
    expires_at: datetime | None = None
    created_at: datetime


class CreateApiKeyRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=64, description="Key 名称")
    expires_at: datetime | None = Field(
        None, description="过期时间（ISO 8601），不填则永不过期",
    )


class CreateApiKeyResponse(BaseModel):
    """创建 Key 的响应，包含完整 Key（仅此一次）。"""
    id: str
    name: str
    key: str  # 完整 Key，仅创建时返回
    key_prefix: str
    created_at: datetime


# ── Endpoints ────────────────────────────────────────────


@router.get("/{instance_id}/api-keys", response_model=ApiResponse[list[ApiKeyInfo]])
async def list_api_keys(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """列出实例的所有 API Key。"""
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.admin, db,
    )

    result = await db.execute(
        select(InstanceApiKey).where(
            InstanceApiKey.instance_id == instance_id,
            InstanceApiKey.deleted_at.is_(None),
        ).order_by(InstanceApiKey.created_at.desc())
    )
    keys = result.scalars().all()

    return ApiResponse(data=[
        ApiKeyInfo(
            id=k.id,
            name=k.name,
            key_prefix=k.key_prefix,
            is_active=k.is_active,
            last_used_at=k.last_used_at,
            expires_at=k.expires_at,
            created_at=k.created_at,
        )
        for k in keys
    ])


@router.post("/{instance_id}/api-keys", response_model=ApiResponse[CreateApiKeyResponse])
async def create_api_key(
    instance_id: str,
    data: CreateApiKeyRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """创建新的 API Key。完整 Key 仅在创建时返回一次。"""
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.admin, db,
    )

    raw_key = generate_api_key()
    key_hash = hash_api_key(raw_key)
    key_prefix = get_display_prefix(raw_key)

    api_key = InstanceApiKey(
        instance_id=instance_id,
        name=data.name,
        key_prefix=key_prefix,
        key_hash=key_hash,
        created_by=current_user.id,
        expires_at=data.expires_at,
    )
    db.add(api_key)
    await db.commit()
    await db.refresh(api_key)

    return ApiResponse(data=CreateApiKeyResponse(
        id=api_key.id,
        name=api_key.name,
        key=raw_key,
        key_prefix=key_prefix,
        created_at=api_key.created_at,
    ))


@router.delete("/{instance_id}/api-keys/{key_id}", response_model=ApiResponse[dict])
async def revoke_api_key(
    instance_id: str,
    key_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """吊销（软删除）一个 API Key。"""
    await instance_member_service.check_instance_access(
        instance_id, current_user, InstanceRole.admin, db,
    )

    result = await db.execute(
        select(InstanceApiKey).where(
            InstanceApiKey.id == key_id,
            InstanceApiKey.instance_id == instance_id,
            InstanceApiKey.deleted_at.is_(None),
        )
    )
    api_key = result.scalar_one_or_none()
    if api_key is None:
        from app.core.exceptions import NotFoundError
        raise NotFoundError("API Key 不存在", "errors.external.api_key_not_found")

    api_key.soft_delete()
    await db.commit()

    return ApiResponse(data={"result": "success"})
