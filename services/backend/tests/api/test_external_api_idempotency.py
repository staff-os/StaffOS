"""外部 API 的幂等键：同一个键只真的跑一轮。

集成方的重试是常态——网关 502、连接超时、调度器重投。没有这道闸，每一次重投都会
真扣一轮 token、真发一次外部动作、在会话里多出一条回复。
"""

import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.core.api_key_auth import generate_api_key, get_display_prefix, hash_api_key
from app.models.agent_run import AgentRun
from app.models.external_idempotency_key import (
    IDEMPOTENCY_COMPLETED,
    IDEMPOTENCY_IN_FLIGHT,
    ExternalIdempotencyKey,
)
from app.models.instance_api_key import InstanceApiKey
from app.services import external_idempotency


class _FakeChatStream:
    def __init__(self, messages):
        self.request_id = f"req-{uuid.uuid4().hex[:8]}"
        self._messages = messages
        self.closed = False

    def __aiter__(self):
        return self._iter()

    async def _iter(self):
        for msg in self._messages:
            yield msg

    async def aclose(self):
        self.closed = True


def _frames(*pairs):
    from app.services.tunnel.protocol import TunnelMessage

    return [TunnelMessage(type=t, payload=p) for t, p in pairs]


def _parse_sse(text: str) -> list[dict]:
    return [
        json.loads(line[len("data: "):])
        for line in text.splitlines()
        if line.startswith("data: ")
    ]


@pytest_asyncio.fixture
async def api_key_row(
    db_session, test_instance_fixture, test_workspace_fixture, test_user_fixture,
):
    """发一把 Key，返回 (明文, InstanceApiKey 行)。"""
    test_instance_fixture.workspace_id = test_workspace_fixture.id
    raw_key = generate_api_key()
    row = InstanceApiKey(
        instance_id=test_instance_fixture.id,
        name="test-key",
        key_prefix=get_display_prefix(raw_key),
        key_hash=hash_api_key(raw_key),
        created_by=test_user_fixture.id,
    )
    db_session.add(row)
    await db_session.commit()
    await db_session.refresh(row)
    return raw_key, row


@pytest.fixture
def mock_external_tunnel(monkeypatch, test_instance_fixture):
    """替身隧道。``calls`` 记录引擎被真的调了几次——幂等生效时它不该涨。"""
    calls: list[dict] = []

    def _install(frames):
        async def fake_send(instance_id, messages, **kw):
            calls.append(kw)
            return _FakeChatStream(list(frames))

        from app.services.tunnel import tunnel_adapter

        monkeypatch.setattr(tunnel_adapter, "send_chat_request", fake_send)
        monkeypatch.setattr(
            type(tunnel_adapter), "connected_instances",
            property(lambda self: {test_instance_fixture.id}),
        )
        return calls

    return _install


def _ok_frames():
    from app.services.tunnel.protocol import TunnelMessageType as T

    return _frames(
        (T.CHAT_RESPONSE_CHUNK, {"content": "订单已创建"}),
        (T.CHAT_RESPONSE_DONE, {"usage": {"input_tokens": 10, "output_tokens": 4}}),
    )


async def _keys(db_session) -> list[ExternalIdempotencyKey]:
    result = await db_session.execute(select(ExternalIdempotencyKey))
    return list(result.scalars().all())


async def _runs(db_session) -> list[AgentRun]:
    result = await db_session.execute(select(AgentRun))
    return list(result.scalars().all())


def _body(**over):
    body = {"query": "下单", "user": "erp-001", "response_mode": "streaming"}
    body.update(over)
    return body


@pytest.mark.asyncio
async def test_replay_does_not_hit_engine_again(
    client, db_session, api_key_row, mock_external_tunnel,
):
    """同一个键第二次进来直接回放，引擎一次都不会被再打扰。"""
    raw_key, _ = api_key_row
    calls = mock_external_tunnel(_ok_frames())
    headers = {"Authorization": f"Bearer {raw_key}", "Idempotency-Key": "order-42"}

    first = await client.post(
        "/api/v1/external/chat-messages", headers=headers, json=_body(),
    )
    assert first.status_code == 200
    assert first.headers.get("Idempotent-Replay") is None
    first_answer = "".join(
        e["answer"] for e in _parse_sse(first.text) if e["event"] == "message"
    )
    assert first_answer == "订单已创建"

    second = await client.post(
        "/api/v1/external/chat-messages", headers=headers, json=_body(),
    )
    assert second.status_code == 200
    assert second.headers["Idempotent-Replay"] == "true"
    replay_answer = "".join(
        e["answer"] for e in _parse_sse(second.text) if e["event"] == "message"
    )
    assert replay_answer == first_answer

    # 引擎只被打了一次，run 也只有一条——这才是幂等真正要防的。
    assert len(calls) == 1
    assert len(await _runs(db_session)) == 1

    keys = await _keys(db_session)
    assert len(keys) == 1
    assert keys[0].status == IDEMPOTENCY_COMPLETED
    # 键上要挂住那一轮，事后能从业务重试 ID 查到跑了什么。
    assert keys[0].run_id is not None


@pytest.mark.asyncio
async def test_replay_keeps_blocking_shape(
    client, api_key_row, mock_external_tunnel,
):
    """回放形状跟着本次请求走：重试方多半用的是同一套解析代码。"""
    raw_key, _ = api_key_row
    mock_external_tunnel(_ok_frames())
    headers = {"Authorization": f"Bearer {raw_key}", "Idempotency-Key": "order-43"}

    first = await client.post(
        "/api/v1/external/chat-messages", headers=headers,
        json=_body(response_mode="blocking"),
    )
    assert first.status_code == 200
    second = await client.post(
        "/api/v1/external/chat-messages", headers=headers,
        json=_body(response_mode="blocking"),
    )
    assert second.status_code == 200
    assert second.headers["Idempotent-Replay"] == "true"
    assert second.json()["answer"] == first.json()["answer"] == "订单已创建"
    assert second.json()["message_id"] == first.json()["message_id"]


@pytest.mark.asyncio
async def test_without_key_every_call_runs(
    client, db_session, api_key_row, mock_external_tunnel,
):
    """不带键就是不去重：幂等是调用方显式要的，不能偷偷替它决定。"""
    raw_key, _ = api_key_row
    calls = mock_external_tunnel(_ok_frames())
    headers = {"Authorization": f"Bearer {raw_key}"}

    for _ in range(2):
        resp = await client.post(
            "/api/v1/external/chat-messages", headers=headers, json=_body(),
        )
        assert resp.status_code == 200

    assert len(calls) == 2
    assert len(await _runs(db_session)) == 2
    assert await _keys(db_session) == []


@pytest.mark.asyncio
async def test_same_key_different_payload_rejected(
    client, api_key_row, mock_external_tunnel,
):
    """同一个键配不同请求体是调用方的 bug，回放旧结果会把它藏起来。"""
    raw_key, _ = api_key_row
    mock_external_tunnel(_ok_frames())
    headers = {"Authorization": f"Bearer {raw_key}", "Idempotency-Key": "order-44"}

    await client.post("/api/v1/external/chat-messages", headers=headers, json=_body())
    resp = await client.post(
        "/api/v1/external/chat-messages", headers=headers,
        json=_body(query="退款"),
    )
    assert resp.status_code == 409


@pytest.mark.asyncio
async def test_in_flight_key_rejected(
    client, db_session, api_key_row, mock_external_tunnel,
):
    """上一次还在跑：拒绝比并发跑两轮安全，调用方稍后重试即可。"""
    raw_key, key_row = api_key_row
    calls = mock_external_tunnel(_ok_frames())
    db_session.add(ExternalIdempotencyKey(
        api_key_id=key_row.id,
        external_user="erp-001",
        key_hash=external_idempotency._hash("order-45"),
        request_hash=external_idempotency.request_fingerprint("下单", ""),
        status=IDEMPOTENCY_IN_FLIGHT,
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
    ))
    await db_session.commit()

    resp = await client.post(
        "/api/v1/external/chat-messages",
        headers={"Authorization": f"Bearer {raw_key}", "Idempotency-Key": "order-45"},
        json=_body(),
    )
    assert resp.status_code == 409
    assert calls == []


@pytest.mark.asyncio
async def test_expired_reservation_does_not_block(
    client, db_session, api_key_row, mock_external_tunnel,
):
    """过期的占位多半是上一次烂尾没人来收，不该永远挡着后来的调用。"""
    raw_key, key_row = api_key_row
    calls = mock_external_tunnel(_ok_frames())
    db_session.add(ExternalIdempotencyKey(
        api_key_id=key_row.id,
        external_user="erp-001",
        key_hash=external_idempotency._hash("order-46"),
        request_hash=external_idempotency.request_fingerprint("下单", ""),
        status=IDEMPOTENCY_IN_FLIGHT,
        expires_at=datetime.now(timezone.utc) - timedelta(minutes=1),
    ))
    await db_session.commit()

    resp = await client.post(
        "/api/v1/external/chat-messages",
        headers={"Authorization": f"Bearer {raw_key}", "Idempotency-Key": "order-46"},
        json=_body(),
    )
    assert resp.status_code == 200
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_failed_turn_releases_key(
    client, db_session, api_key_row, mock_external_tunnel,
):
    """失败的一轮什么都没交付，键要让出来，否则重试永远撞在自己上一次的失败上。"""
    from app.services.tunnel.protocol import TunnelMessageType as T

    raw_key, _ = api_key_row
    calls = mock_external_tunnel(_frames(
        (T.CHAT_RESPONSE_ERROR, {"error": "engine exploded"}),
    ))
    headers = {"Authorization": f"Bearer {raw_key}", "Idempotency-Key": "order-47"}

    first = await client.post(
        "/api/v1/external/chat-messages", headers=headers, json=_body(),
    )
    assert first.status_code == 200  # 流式：错误以 SSE error 事件下发

    # 释放走软删，行还在但不再占位。
    keys = await _keys(db_session)
    assert len(keys) == 1
    assert keys[0].deleted_at is not None

    mock_external_tunnel(_ok_frames())
    second = await client.post(
        "/api/v1/external/chat-messages", headers=headers, json=_body(),
    )
    assert second.status_code == 200
    assert second.headers.get("Idempotent-Replay") is None
    assert "订单已创建" in second.text
    # 失败那轮 + 重试那轮：引擎确实被真的打了两次，不是回放。
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_key_scoped_per_external_user(
    client, db_session, api_key_row, mock_external_tunnel,
):
    """同一把 Key 服务多个终端用户时，各人的键各算各的，不能互相回放。"""
    raw_key, _ = api_key_row
    calls = mock_external_tunnel(_ok_frames())
    headers = {"Authorization": f"Bearer {raw_key}", "Idempotency-Key": "order-48"}

    await client.post(
        "/api/v1/external/chat-messages", headers=headers, json=_body(user="erp-001"),
    )
    resp = await client.post(
        "/api/v1/external/chat-messages", headers=headers, json=_body(user="erp-002"),
    )
    assert resp.status_code == 200
    assert resp.headers.get("Idempotent-Replay") is None
    assert len(calls) == 2
    assert len(await _keys(db_session)) == 2


@pytest.mark.asyncio
async def test_oversized_key_rejected(client, api_key_row, mock_external_tunnel):
    """键只是个键，不该成为往库里塞大字段的入口。"""
    raw_key, _ = api_key_row
    calls = mock_external_tunnel(_ok_frames())
    resp = await client.post(
        "/api/v1/external/chat-messages",
        headers={
            "Authorization": f"Bearer {raw_key}",
            "Idempotency-Key": "x" * (external_idempotency.MAX_KEY_LENGTH + 1),
        },
        json=_body(),
    )
    assert resp.status_code == 400
    assert calls == []
