"""外部 API 的幂等键：同一个键只真的跑一轮，之后回放。

三段式，与 DataAgent 应用中心的 ``reserveIdempotency / bindIdempotencyRun /
releaseIdempotency`` 同构：

1. :func:`reserve` —— 抢占位。唯一索引就是那把锁：插入成功就是本次调用拿到了这个
   键；撞了唯一约束说明有人先到，按对方的状态回放或拒绝。
2. :func:`bind_run` —— run 起来后把 ``run_id`` 记上，事后能从键查到那一轮。
3. :func:`complete` / :func:`release` —— 收尾写回结果转 ``completed``，或者失败时
   整行软删。失败必须释放：把烂尾的键永久占住，调用方连重试都做不到。

每个函数用自己的 DB 会话。占位要立刻可见（并发的第二个请求得撞得上），收尾发生在
后台泵里、请求那份会话早就关了。
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.core.exceptions import AppException
from app.models.external_idempotency_key import (
    IDEMPOTENCY_COMPLETED,
    IDEMPOTENCY_IN_FLIGHT,
    ExternalIdempotencyKey,
)

logger = logging.getLogger(__name__)

#: 键的有效期。过期后占位不再挡路、已完成的也不再回放。
#: 24 小时覆盖得住重试与人工重投，又不至于让一张表无限长。
KEY_TTL = timedelta(hours=24)

#: 头部原文的长度上限。它只是个键，不该成为往库里塞大字段的入口。
MAX_KEY_LENGTH = 255


@dataclass(frozen=True)
class Replay:
    """命中已完成的键，直接回放这一份，不再打扰引擎。"""

    run_id: str | None
    session_id: str
    message_id: str
    answer: str


@dataclass(frozen=True)
class Reservation:
    """本次调用拿到的占位。``replay`` 有值时表示没抢到，改回放。"""

    record_id: str | None
    replay: Replay | None = None


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def request_fingerprint(query: str, conversation_id: str) -> str:
    """请求要件的指纹。同一个键配不同请求体要能认出来。"""
    return _hash(f"{conversation_id}\x00{query}")


def _expired(row: ExternalIdempotencyKey, now: datetime) -> bool:
    expires_at = row.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return expires_at <= now


async def reserve(
    *,
    api_key_id: str,
    external_user: str,
    raw_key: str,
    request_hash: str,
    _after_cleanup: bool = False,
) -> Reservation:
    """抢占一个幂等键。

    返回值有三种走向：拿到占位（``record_id`` 有值）、命中回放（``replay`` 有值）、
    或者抛 409——上一次调用还在跑，或者同一个键这次带了不一样的请求体。
    """
    from app.core.deps import async_session_factory

    if len(raw_key) > MAX_KEY_LENGTH:
        raise AppException(
            code=40000, status_code=400,
            message="Idempotency-Key 过长",
            message_key="errors.external.idempotency_key_too_long",
        )

    key_hash = _hash(raw_key)
    now = datetime.now(timezone.utc)

    async with async_session_factory() as db:
        row = ExternalIdempotencyKey(
            api_key_id=api_key_id,
            external_user=external_user,
            key_hash=key_hash,
            request_hash=request_hash,
            status=IDEMPOTENCY_IN_FLIGHT,
            expires_at=now + KEY_TTL,
        )
        db.add(row)
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
        else:
            return Reservation(record_id=row.id)

        # 有人先到。看它现在是什么状态。
        existing = (await db.execute(
            select(ExternalIdempotencyKey).where(
                ExternalIdempotencyKey.api_key_id == api_key_id,
                ExternalIdempotencyKey.external_user == external_user,
                ExternalIdempotencyKey.key_hash == key_hash,
                ExternalIdempotencyKey.deleted_at.is_(None),
            )
        )).scalar_one_or_none()
        if existing is None:
            # 抢占与释放撞在了一起。让调用方重试，比在这里绕过幂等要安全。
            raise AppException(
                code=40900, status_code=409,
                message="幂等键状态正在变更，请重试",
                message_key="errors.external.idempotency_conflict",
            )

        if _expired(existing, now) and not _after_cleanup:
            # 过期的占位不再挡路：上一次多半已经烂尾，这一行只是没人来收。
            # 只重试一次——清完还抢不到说明有并发在争，交给调用方重试比在这里
            # 转圈强。
            existing.soft_delete()
            await db.commit()
            return await reserve(
                api_key_id=api_key_id, external_user=external_user,
                raw_key=raw_key, request_hash=request_hash,
                _after_cleanup=True,
            )

        if existing.request_hash != request_hash:
            # 同一个键配不同请求体是调用方的 bug。回放旧结果会把它藏起来。
            raise AppException(
                code=40901, status_code=409,
                message="同一个 Idempotency-Key 已用于不同的请求内容",
                message_key="errors.external.idempotency_payload_mismatch",
            )

        if existing.status == IDEMPOTENCY_COMPLETED:
            return Reservation(record_id=None, replay=Replay(
                run_id=existing.run_id,
                session_id=existing.session_id or "",
                message_id=existing.message_id or "",
                answer=existing.answer or "",
            ))

        raise AppException(
            code=40902, status_code=409,
            message="同一个 Idempotency-Key 的上一次调用仍在进行中",
            message_key="errors.external.idempotency_in_flight",
        )


async def bind_run(record_id: str | None, *, run_id: str, session_id: str) -> None:
    """把这一轮的 run 绑到键上。事后能从一个业务重试 ID 查到那一轮跑了什么。"""
    if record_id is None:
        return
    from app.core.deps import async_session_factory

    async with async_session_factory() as db:
        await db.execute(
            update(ExternalIdempotencyKey)
            .where(ExternalIdempotencyKey.id == record_id)
            .values(run_id=run_id, session_id=session_id)
        )
        await db.commit()


async def complete(
    record_id: str | None, *, message_id: str, answer: str,
) -> None:
    """写回结果，键转 ``completed``。之后同一个键的调用都回放这一份。"""
    if record_id is None:
        return
    from app.core.deps import async_session_factory

    async with async_session_factory() as db:
        await db.execute(
            update(ExternalIdempotencyKey)
            .where(ExternalIdempotencyKey.id == record_id)
            .values(
                status=IDEMPOTENCY_COMPLETED,
                message_id=message_id,
                answer=answer,
            )
        )
        await db.commit()


async def release(record_id: str | None) -> None:
    """释放占位（软删）。这一轮没跑成，同一个键还得能再来一次。"""
    if record_id is None:
        return
    from app.core.deps import async_session_factory

    async with async_session_factory() as db:
        row = await db.get(ExternalIdempotencyKey, record_id)
        if row is None or row.deleted_at is not None:
            return
        row.soft_delete()
        await db.commit()
    logger.info("external idempotency key released: record_id=%s", record_id)
