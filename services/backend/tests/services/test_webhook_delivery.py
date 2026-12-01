"""出站 webhook 的三条约束、签名与失败处置。

约束本身就是这个特性的设计（只推 type + id / 不保证顺序 / 不是持久日志），
所以它们要有测试盯着 —— 往 payload 里加业务字段是最容易发生的那种退化。
"""

import hashlib
import hmac
import json

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.instance import Instance
from app.models.webhook_endpoint import WebhookEndpoint
from app.services import webhook_delivery as wd


async def _make_endpoint(
    db: AsyncSession, instance: Instance, **kw,
) -> WebhookEndpoint:
    row = WebhookEndpoint(
        instance_id=instance.id, name="ERP",
        url="https://erp.example.com/hook",
        secret=wd.generate_secret(),
        event_types=kw.pop("event_types", []),
        **kw,
    )
    db.add(row)
    await db.commit()
    return row


# ── 约束一：只推 type + id ──────────────────────────────────

def test_payload_carries_no_business_data():
    """往里加业务字段会一路破坏另外两条约束，也把敏感信息推到对方日志里。"""
    payload = wd.build_payload(
        wd.EVENT_SCHEDULE_FAILED, instance_id="inst-1", object_id="sched-9",
    )
    assert set(payload) == {"type", "id", "instance_id", "occurred_at"}
    assert payload["type"] == "schedule.failed"
    assert payload["id"] == "sched-9"


def test_payload_has_no_content_fields():
    """挨个点名，免得后来者顺手加一个 message / error 上去。"""
    payload = wd.build_payload(
        wd.EVENT_RUN_REQUIRES_ACTION, instance_id="i", object_id="r",
    )
    for forbidden in ("message", "error", "content", "summary", "goal", "payload"):
        assert forbidden not in payload


# ── 签名 ────────────────────────────────────────────────────

def test_signature_matches_hmac_sha256():
    secret = "s3cr3t"
    body = json.dumps({"type": "ping"}).encode("utf-8")
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    assert wd.sign(secret, body) == f"sha256={expected}"


def test_signature_changes_with_body():
    secret = "s3cr3t"
    assert wd.sign(secret, b"a") != wd.sign(secret, b"b")


def test_generated_secrets_are_unique():
    assert len({wd.generate_secret() for _ in range(50)}) == 50


# ── 订阅过滤 ────────────────────────────────────────────────

def test_empty_event_types_means_all():
    e = WebhookEndpoint(event_types=[])
    assert wd._subscribes(e, wd.EVENT_SCHEDULE_FAILED)
    assert wd._subscribes(e, wd.EVENT_RUN_BUDGET_REACHED)


def test_explicit_list_filters():
    e = WebhookEndpoint(event_types=[wd.EVENT_SCHEDULE_FAILED])
    assert wd._subscribes(e, wd.EVENT_SCHEDULE_FAILED)
    assert not wd._subscribes(e, wd.EVENT_RUN_BUDGET_REACHED)


def test_null_event_types_means_all():
    """存量行或手写的 NULL 不该让这个地址收不到任何东西。"""
    assert wd._subscribes(WebhookEndpoint(event_types=None), wd.EVENT_SCHEDULE_FAILED)


# ── 派发 ────────────────────────────────────────────────────

async def test_dispatch_returns_zero_without_endpoints(
    db_session: AsyncSession, test_instance_fixture: Instance, monkeypatch,
):
    monkeypatch.setattr(wd, "async_session_factory", _factory(db_session))
    n = await wd.dispatch_event(
        wd.EVENT_SCHEDULE_FAILED,
        instance_id=test_instance_fixture.id, object_id="s1",
    )
    assert n == 0


async def test_dispatch_skips_inactive_and_unsubscribed(
    db_session: AsyncSession, test_instance_fixture: Instance, monkeypatch,
):
    await _make_endpoint(db_session, test_instance_fixture, is_active=False)
    await _make_endpoint(
        db_session, test_instance_fixture,
        event_types=[wd.EVENT_RUN_BUDGET_REACHED],
    )
    await _make_endpoint(db_session, test_instance_fixture)  # 订阅全部

    monkeypatch.setattr(wd, "async_session_factory", _factory(db_session))
    sent: list[str] = []
    monkeypatch.setattr(
        wd.asyncio, "create_task", lambda coro: (coro.close(), sent.append("x"))[1],
    )

    n = await wd.dispatch_event(
        wd.EVENT_SCHEDULE_FAILED,
        instance_id=test_instance_fixture.id, object_id="s1",
    )
    assert n == 1


async def test_dispatch_never_raises(monkeypatch):
    """webhook 是旁路，投递出问题不该影响触发它的那件事。"""
    def _boom(*_a, **_kw):
        raise RuntimeError("db exploded")

    monkeypatch.setattr(wd, "async_session_factory", _boom)
    assert await wd.dispatch_event(
        wd.EVENT_SCHEDULE_FAILED, instance_id="i", object_id="o",
    ) == 0


def _factory(db: AsyncSession):
    """把 service 里的 session factory 换成产出 db_session 的 CM。"""
    class _CM:
        async def __aenter__(self):
            return db

        async def __aexit__(self, *args):
            pass

    return lambda: _CM()


# ── 事件类型表 ──────────────────────────────────────────────

def test_all_event_types_are_namespaced():
    """``<对象>.<发生了什么>``，订阅方按前缀过滤得起来。"""
    for t in wd.ALL_EVENT_TYPES:
        assert "." in t, t


def test_end_turn_is_not_an_event_type():
    """每一轮正常结束都推的话，这条通道就变成全量事件流了。"""
    assert not any("end_turn" in t for t in wd.ALL_EVENT_TYPES)
