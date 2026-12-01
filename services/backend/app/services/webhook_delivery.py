"""出站 webhook 投递。

SSE 要求订阅方在线；外部系统集成需要事件能主动推过去。这个模块把三条约束写死在
实现里，它们是**把复杂度挡在门外的关键**——照抄 Managed Agents 的做法：

**一、只推 type + id，不推对象。** payload 里没有任何业务数据，订阅方拿 id 回查
API。这样一来：推送内容不含敏感信息（对方的日志、代理、错误上报都可能留存它）、
不用为每种事件维护一套对外的 schema、事件对象后续怎么改都不会破坏订阅方。

**二、不保证顺序。** 投递是并发的 fire-and-forget，网络重排也无法避免。订阅方的
正确用法是「收到通知 → 回查当前状态」，而不是「按收到的顺序重放」。

**三、这不是持久日志。** 失败重试 ``_MAX_ATTEMPTS`` 次就丢弃，不落队列、不做补
偿。需要完整观测就用 API 对账。

想把这三条放宽的话，代价是一整套投递保证（持久队列、去重、顺序恢复、死信、补
投），那是另一个量级的东西。先别。
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import secrets
import time
from datetime import datetime, timezone

import httpx
from sqlalchemy import select

from app.core.deps import async_session_factory
from app.models.base import not_deleted
from app.models.webhook_endpoint import WebhookEndpoint

logger = logging.getLogger(__name__)

# 事件类型。新增时同步 docs/Webhook出站推送.md 的表格。
EVENT_SCHEDULE_FAILED = "schedule.failed"
EVENT_SCHEDULE_PAUSED = "schedule.paused"
EVENT_RUN_REQUIRES_ACTION = "run.requires_action"
EVENT_RUN_BUDGET_REACHED = "run.budget_reached"

ALL_EVENT_TYPES = (
    EVENT_SCHEDULE_FAILED,
    EVENT_SCHEDULE_PAUSED,
    EVENT_RUN_REQUIRES_ACTION,
    EVENT_RUN_BUDGET_REACHED,
)

_TIMEOUT_S = 5.0
_MAX_ATTEMPTS = 3
_RETRY_BACKOFF_S = (1.0, 3.0)
# 连续失败到这个数就停用。一个已经废弃的地址不该让我们每次事件都去撞一次超时。
_MAX_FAILURES = 10
_ERROR_MAX_LEN = 200

SIGNATURE_HEADER = "X-StaffOS-Signature"
EVENT_HEADER = "X-StaffOS-Event"


def generate_secret() -> str:
    return secrets.token_hex(24)


def sign(secret: str, body: bytes) -> str:
    """``sha256=<hex>``，与 GitHub / Stripe 同形，订阅方那边现成的校验代码能用。"""
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def build_payload(event_type: str, *, instance_id: str, object_id: str) -> dict:
    """**只有 type 和 id。** 别往里加业务字段，那会一路破坏上面三条约束。"""
    return {
        "type": event_type,
        "id": object_id,
        "instance_id": instance_id,
        "occurred_at": datetime.now(timezone.utc).isoformat(),
    }


def _subscribes(endpoint: WebhookEndpoint, event_type: str) -> bool:
    """空列表 = 订阅全部。"""
    types = endpoint.event_types or []
    return not types or event_type in types


async def _post_once(
    client: httpx.AsyncClient, endpoint: WebhookEndpoint,
    body: bytes, event_type: str,
) -> tuple[bool, str]:
    try:
        resp = await client.post(
            endpoint.url,
            content=body,
            headers={
                "Content-Type": "application/json",
                EVENT_HEADER: event_type,
                SIGNATURE_HEADER: sign(endpoint.secret, body),
            },
        )
    except Exception as e:  # noqa: BLE001 — 网络层什么都可能抛
        return False, f"{type(e).__name__}: {e}"

    if 200 <= resp.status_code < 300:
        return True, ""
    return False, f"HTTP {resp.status_code}"


async def _deliver_to(endpoint_id: str, event_type: str, body: bytes) -> None:
    """投一个地址，重试 ``_MAX_ATTEMPTS`` 次，然后更新它的健康状态。"""
    ok = False
    error = ""
    async with httpx.AsyncClient(timeout=_TIMEOUT_S, trust_env=False) as client:
        async with async_session_factory() as db:
            endpoint = await db.get(WebhookEndpoint, endpoint_id)
            if endpoint is None or not endpoint.is_active:
                return
            url, secret, types = endpoint.url, endpoint.secret, endpoint.event_types

        # 上面那段只为拿到投递所需的字段就放掉了连接：重试最多要等 4 秒，
        # 攥着一个 DB 连接干等是在拿连接池换一次网络往返。
        probe = WebhookEndpoint(url=url, secret=secret, event_types=types)
        for attempt in range(_MAX_ATTEMPTS):
            ok, error = await _post_once(client, probe, body, event_type)
            if ok:
                break
            if attempt < len(_RETRY_BACKOFF_S):
                await asyncio.sleep(_RETRY_BACKOFF_S[attempt])

    async with async_session_factory() as db:
        endpoint = await db.get(WebhookEndpoint, endpoint_id)
        if endpoint is None:
            return
        endpoint.last_delivery_at = datetime.now(timezone.utc)
        if ok:
            endpoint.consecutive_failures = 0
            endpoint.last_error = None
        else:
            endpoint.consecutive_failures = (endpoint.consecutive_failures or 0) + 1
            endpoint.last_error = error[:_ERROR_MAX_LEN]
            if endpoint.consecutive_failures >= _MAX_FAILURES:
                endpoint.is_active = False
                logger.warning(
                    "webhook endpoint %s auto-disabled after %d failures",
                    endpoint_id, endpoint.consecutive_failures,
                )
        await db.commit()


async def dispatch_event(
    event_type: str, *, instance_id: str, object_id: str,
) -> int:
    """把一个事件推给该实例所有订阅了它的地址。返回派发出去的地址数。

    **永不抛异常**：webhook 是旁路，投递失败不该影响触发它的那件事。
    """
    try:
        async with async_session_factory() as db:
            endpoints = (await db.execute(
                select(WebhookEndpoint).where(
                    WebhookEndpoint.instance_id == instance_id,
                    WebhookEndpoint.is_active,
                    not_deleted(WebhookEndpoint),
                )
            )).scalars().all()

        targets = [e for e in endpoints if _subscribes(e, event_type)]
        if not targets:
            return 0

        payload = build_payload(
            event_type, instance_id=instance_id, object_id=object_id,
        )
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")

        for e in targets:
            asyncio.create_task(_deliver_to(e.id, event_type, body))
        return len(targets)
    except Exception:  # noqa: BLE001
        logger.warning(
            "webhook dispatch failed for %s/%s", instance_id, event_type,
            exc_info=True,
        )
        return 0


async def send_test_event(endpoint_id: str) -> tuple[bool, str]:
    """同步投一次，用于「测试」按钮。不重试——用户在等一个即时答复。"""
    async with async_session_factory() as db:
        endpoint = await db.get(WebhookEndpoint, endpoint_id)
        if endpoint is None:
            return False, "地址不存在"
        url, secret = endpoint.url, endpoint.secret
        instance_id = endpoint.instance_id

    payload = build_payload(
        "ping", instance_id=instance_id, object_id="test",
    )
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    probe = WebhookEndpoint(url=url, secret=secret, event_types=[])

    started = time.monotonic()
    async with httpx.AsyncClient(timeout=_TIMEOUT_S, trust_env=False) as client:
        ok, error = await _post_once(client, probe, body, "ping")
    elapsed = int((time.monotonic() - started) * 1000)

    return ok, error or f"{elapsed}ms"
