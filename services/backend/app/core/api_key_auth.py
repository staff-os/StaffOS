"""API Key authentication for external API access.

Provides dependency that validates ``Authorization: Bearer staffos-{hex}`` and
returns the associated :class:`Instance`.  Key plaintext is never stored —
only a SHA-256 hash and a display prefix.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_db

if TYPE_CHECKING:
    from app.models.instance import Instance

logger = logging.getLogger(__name__)

# Reuse the same bearer scheme — the difference is in validation logic.
_api_key_bearer = HTTPBearer(auto_error=False)

# Key format: staffos-{48 hex chars} = 55 chars total
_KEY_PREFIX = "staffos-"
_KEY_HEX_LENGTH = 48
_DISPLAY_PREFIX_LENGTH = 12  # first 12 chars including "staffos-"


def generate_api_key() -> str:
    """Generate a new random API key in ``staffos-{hex}`` format."""
    return f"{_KEY_PREFIX}{secrets.token_hex(_KEY_HEX_LENGTH // 2)}"


def hash_api_key(raw_key: str) -> str:
    """Return the SHA-256 hex digest of *raw_key*."""
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def get_display_prefix(raw_key: str) -> str:
    """Return the first 12 characters of the key for display purposes."""
    return raw_key[:_DISPLAY_PREFIX_LENGTH]


@dataclass(frozen=True)
class ApiKeyContext:
    """一次外部调用的身份：哪把 Key、指向哪个实例。

    大多数端点只要实例。幂等键要按「哪把 Key」分账——同一个实例可以发多把 Key 给
    不同的集成方，它们各自的重试互不相干，共用一个键空间会串。
    """

    instance: Instance
    api_key_id: str
    key_prefix: str


async def get_api_key_context(
    credentials: HTTPAuthorizationCredentials | None = Depends(_api_key_bearer),
    db: AsyncSession = Depends(get_db),
) -> ApiKeyContext:
    """Validate an API Key from the ``Authorization`` header.

    Raises 401 if the key is missing, malformed, not found, inactive, expired,
    or belongs to a deleted instance.
    """
    from app.models.instance import Instance
    from app.models.instance_api_key import InstanceApiKey

    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "error_code": 40100,
                "message_key": "errors.auth.credentials_missing",
                "message": "未提供认证信息",
            },
        )

    raw_key = credentials.credentials

    # Quick format check before hitting the database
    if not raw_key.startswith(_KEY_PREFIX) or len(raw_key) < _DISPLAY_PREFIX_LENGTH:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "error_code": 40120,
                "message_key": "errors.auth.api_key_invalid",
                "message": "API Key 格式无效",
            },
        )

    key_hash = hash_api_key(raw_key)

    result = await db.execute(
        select(InstanceApiKey).where(
            InstanceApiKey.key_hash == key_hash,
            InstanceApiKey.deleted_at.is_(None),
            InstanceApiKey.is_active.is_(True),
        )
    )
    api_key = result.scalar_one_or_none()

    if api_key is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "error_code": 40121,
                "message_key": "errors.auth.api_key_not_found",
                "message": "API Key 不存在或已吊销",
            },
        )

    # Check expiration
    if api_key.expires_at is not None:
        now = datetime.now(timezone.utc)
        if api_key.expires_at <= now:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={
                    "error_code": 40122,
                    "message_key": "errors.auth.api_key_expired",
                    "message": "API Key 已过期",
                },
            )

    # Load the associated instance (must be running)
    result = await db.execute(
        select(Instance).where(
            Instance.id == api_key.instance_id,
            Instance.deleted_at.is_(None),
        )
    )
    instance = result.scalar_one_or_none()

    if instance is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "error_code": 40123,
                "message_key": "errors.auth.api_key_instance_not_found",
                "message": "API Key 关联的智能体不存在",
            },
        )

    # Fire-and-forget update of last_used_at
    await db.execute(
        update(InstanceApiKey)
        .where(InstanceApiKey.id == api_key.id)
        .values(last_used_at=datetime.now(timezone.utc))
    )
    await db.commit()

    logger.debug(
        "API Key auth: instance=%s (%s), key_prefix=%s",
        instance.id, instance.slug, api_key.key_prefix,
    )

    return ApiKeyContext(
        instance=instance, api_key_id=api_key.id, key_prefix=api_key.key_prefix,
    )


async def get_instance_from_api_key(
    ctx: ApiKeyContext = Depends(get_api_key_context),
) -> Instance:
    """只要实例的端点用这个。校验逻辑在 :func:`get_api_key_context`，不重复查库。"""
    return ctx.instance
