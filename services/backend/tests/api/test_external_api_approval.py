"""外部 API 的工具审批：帧不能吞，决定要送得回去。

无人值守的集成没人守在屏幕前点「同意」。这条链路此前把 ``chat.response.approval``
整帧丢掉，调用方看到的是一段静默加一句「跑完了」，审计里也查不到这一轮卡在哪个
工具上。这里钉住三件事：审批帧出现在对外 SSE 里、同一帧落进 run 事件、决定能经
API Key 送回引擎。
"""

import json
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.core.api_key_auth import generate_api_key, get_display_prefix, hash_api_key
from app.models.agent_run import AgentRun
from app.models.agent_run_event import AgentRunEvent
from app.models.instance_api_key import InstanceApiKey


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
    out = []
    for line in text.splitlines():
        if line.startswith("data: "):
            out.append(json.loads(line[len("data: "):]))
    return out


@pytest_asyncio.fixture
async def external_api_key(
    db_session, test_instance_fixture, test_workspace_fixture, test_user_fixture,
):
    test_instance_fixture.workspace_id = test_workspace_fixture.id
    raw_key = generate_api_key()
    db_session.add(InstanceApiKey(
        instance_id=test_instance_fixture.id,
        name="test-key",
        key_prefix=get_display_prefix(raw_key),
        key_hash=hash_api_key(raw_key),
        created_by=test_user_fixture.id,
    ))
    await db_session.commit()
    return raw_key


@pytest.fixture
def mock_external_tunnel(monkeypatch, test_instance_fixture):
    """替身隧道。返回一个 dict，跑完可以从里面读到 send_chat_request 收到的 kwargs。"""
    captured: dict = {}

    def _install(frames):
        stream = _FakeChatStream(frames)

        async def fake_send(instance_id, messages, **kw):
            captured.update(kw)
            return stream

        from app.services.tunnel import tunnel_adapter

        monkeypatch.setattr(tunnel_adapter, "send_chat_request", fake_send)
        monkeypatch.setattr(
            type(tunnel_adapter), "connected_instances",
            property(lambda self: {test_instance_fixture.id}),
        )
        return captured

    return _install


@pytest.fixture
def mock_approval_channel(monkeypatch, test_instance_fixture):
    """替身审批下发通道。返回收到的调用列表；``delivered=False`` 模拟实例未连接。"""
    calls: list[tuple] = []

    def _install(delivered: bool = True):
        async def fake_send(instance_id, request_id, decision, scope=None, answers=None):
            calls.append((instance_id, request_id, decision, scope, answers))
            return delivered

        from app.services.tunnel import tunnel_adapter

        monkeypatch.setattr(tunnel_adapter, "send_approval_decision", fake_send)
        return calls

    return _install


async def _single_run(db_session, session_id: str) -> AgentRun:
    result = await db_session.execute(
        select(AgentRun).where(AgentRun.session_id == session_id)
    )
    runs = list(result.scalars().all())
    assert len(runs) == 1
    return runs[0]


async def _events(db_session, run_id: str) -> list[AgentRunEvent]:
    result = await db_session.execute(
        select(AgentRunEvent)
        .where(AgentRunEvent.run_id == run_id)
        .order_by(AgentRunEvent.event_id)
    )
    return list(result.scalars().all())


_PENDING_APPROVAL = {
    "request_id": "ap-1",
    "tool_name": "shell",
    "severity": "HIGH",
    "summary": "rm -rf /tmp/build",
    "findings_count": 2,
    "params_text": "rm -rf /tmp/build",
    "created_at_ms": 1_757_000_000_000,
    "timeout_seconds": 600,
}


@pytest.mark.asyncio
async def test_approval_frame_reaches_caller_and_run_events(
    client, db_session, external_api_key, mock_external_tunnel,
):
    """待审批帧既要吐给调用方，也要落进这一轮的事件里。"""
    from app.services.tunnel.protocol import TunnelMessageType as T

    mock_external_tunnel(_frames(
        (T.CHAT_RESPONSE_APPROVAL, dict(_PENDING_APPROVAL)),
        (T.CHAT_RESPONSE_CHUNK, {"content": "已执行"}),
        (T.CHAT_RESPONSE_DONE, {}),
    ))

    resp = await client.post(
        "/api/v1/external/chat-messages",
        headers={"Authorization": f"Bearer {external_api_key}"},
        json={"query": "清理构建目录", "user": "ops-1", "response_mode": "streaming"},
    )
    assert resp.status_code == 200

    events = _parse_sse(resp.text)
    required = [e for e in events if e["event"] == "approval_required"]
    assert len(required) == 1
    assert required[0]["request_id"] == "ap-1"
    assert required[0]["tool"] == "shell"
    assert required[0]["severity"] == "HIGH"
    # 有倒计时才知道还剩多久可以回，超时后引擎自己就裁决了。
    assert required[0]["expires_at"] is not None

    conversation_id = events[-1]["conversation_id"]
    run = await _single_run(db_session, conversation_id)
    stored = [e for e in await _events(db_session, run.id) if e.type == "approval.required"]
    assert len(stored) == 1
    assert stored[0].payload["request_id"] == "ap-1"
    assert stored[0].payload["tool_name"] == "shell"


@pytest.mark.asyncio
async def test_approval_resolution_frame_recorded(
    client, db_session, external_api_key, mock_external_tunnel,
):
    """结论帧走 approval_resolved，落库的状态与引擎给的一致。"""
    from app.services.tunnel.protocol import TunnelMessageType as T

    mock_external_tunnel(_frames(
        (T.CHAT_RESPONSE_APPROVAL, dict(_PENDING_APPROVAL)),
        (T.CHAT_RESPONSE_APPROVAL, {
            "request_id": "ap-1", "status": "approved", "scope": "exact",
        }),
        (T.CHAT_RESPONSE_DONE, {}),
    ))

    resp = await client.post(
        "/api/v1/external/chat-messages",
        headers={"Authorization": f"Bearer {external_api_key}"},
        json={"query": "清理", "user": "ops-1", "response_mode": "streaming"},
    )
    events = _parse_sse(resp.text)
    resolved = [e for e in events if e["event"] == "approval_resolved"]
    assert len(resolved) == 1
    assert resolved[0]["status"] == "approved"
    assert resolved[0]["scope"] == "exact"

    run = await _single_run(db_session, events[-1]["conversation_id"])
    types = [e.type for e in await _events(db_session, run.id)]
    assert types.count("approval.required") == 1
    assert types.count("approval.resolved") == 1


@pytest.mark.asyncio
async def test_unknown_resolution_status_falls_back_to_expired(
    client, db_session, external_api_key, mock_external_tunnel,
):
    """认不出的结论按失效记：宁可显示成没了，也不能永远挂着等人点。"""
    from app.services.tunnel.protocol import TunnelMessageType as T

    mock_external_tunnel(_frames(
        (T.CHAT_RESPONSE_APPROVAL, dict(_PENDING_APPROVAL)),
        (T.CHAT_RESPONSE_APPROVAL, {"request_id": "ap-1", "status": "weird"}),
        (T.CHAT_RESPONSE_DONE, {}),
    ))

    resp = await client.post(
        "/api/v1/external/chat-messages",
        headers={"Authorization": f"Bearer {external_api_key}"},
        json={"query": "清理", "user": "ops-1", "response_mode": "streaming"},
    )
    events = _parse_sse(resp.text)
    run = await _single_run(db_session, events[-1]["conversation_id"])
    resolved = [
        e for e in await _events(db_session, run.id) if e.type == "approval.resolved"
    ]
    assert len(resolved) == 1
    assert resolved[0].payload["status"] == "expired"


@pytest.mark.asyncio
async def test_approval_level_passed_through(
    client, external_api_key, mock_external_tunnel,
):
    """声明的档位要落到隧道请求上，引擎才可能自己裁决。"""
    from app.services.tunnel.protocol import TunnelMessageType as T

    captured = mock_external_tunnel(_frames((T.CHAT_RESPONSE_DONE, {})))
    resp = await client.post(
        "/api/v1/external/chat-messages",
        headers={"Authorization": f"Bearer {external_api_key}"},
        json={
            "query": "hi", "user": "ops-1",
            "response_mode": "blocking", "approval_level": "strict",
        },
    )
    assert resp.status_code == 200
    assert captured["approval_level"] == "strict"


@pytest.mark.asyncio
async def test_bogus_approval_level_dropped_not_rejected(
    client, external_api_key, mock_external_tunnel,
):
    """非法档位丢弃而不是报错：不能因为一个附带字段打断整段对话。"""
    from app.services.tunnel.protocol import TunnelMessageType as T

    captured = mock_external_tunnel(_frames((T.CHAT_RESPONSE_DONE, {})))
    resp = await client.post(
        "/api/v1/external/chat-messages",
        headers={"Authorization": f"Bearer {external_api_key}"},
        json={
            "query": "hi", "user": "ops-1",
            "response_mode": "blocking", "approval_level": "yolo",
        },
    )
    assert resp.status_code == 200
    # 空串 = 回落到 agent 自身配置，比 off 严格，失败方向是安全的。
    assert captured["approval_level"] == ""


@pytest.mark.asyncio
async def test_decide_approval_forwards_to_engine(
    client, external_api_key, test_instance_fixture, mock_approval_channel,
):
    """决定经 API Key 送回引擎，作用域就是 Key 解析出的那个实例。"""
    calls = mock_approval_channel()
    resp = await client.post(
        "/api/v1/external/approvals/ap-1",
        headers={"Authorization": f"Bearer {external_api_key}"},
        json={"decision": "approve", "scope": "exact", "answers": {"确认？": "是"}},
    )
    assert resp.status_code == 200
    assert resp.json()["result"] == "success"
    assert calls == [
        (test_instance_fixture.id, "ap-1", "approve", "exact", {"确认？": "是"}),
    ]


@pytest.mark.asyncio
async def test_deny_drops_scope_and_answers(
    client, external_api_key, mock_approval_channel,
):
    """拒绝就是不执行这次调用，范围和答案都没有意义，不能透传下去。"""
    calls = mock_approval_channel()
    resp = await client.post(
        "/api/v1/external/approvals/ap-1",
        headers={"Authorization": f"Bearer {external_api_key}"},
        json={"decision": "deny", "scope": "similar", "answers": {"q": "a"}},
    )
    assert resp.status_code == 200
    assert calls[0][3] is None
    assert calls[0][4] is None


@pytest.mark.asyncio
async def test_oversized_answers_rejected(
    client, external_api_key, mock_approval_channel,
):
    """审批通道直通引擎，作答不设限就成了一条塞任意大 payload 的旁路。"""
    calls = mock_approval_channel()
    resp = await client.post(
        "/api/v1/external/approvals/ap-1",
        headers={"Authorization": f"Bearer {external_api_key}"},
        json={"decision": "approve", "answers": {"q": "x" * 2001}},
    )
    assert resp.status_code == 400
    assert calls == []


@pytest.mark.asyncio
async def test_undelivered_decision_reports_failure(
    client, external_api_key, mock_approval_channel,
):
    """实例掉线时决定送不到，得明说，不能回一句 success 让调用方以为放行了。"""
    mock_approval_channel(delivered=False)
    resp = await client.post(
        "/api/v1/external/approvals/ap-1",
        headers={"Authorization": f"Bearer {external_api_key}"},
        json={"decision": "approve"},
    )
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_approval_requires_api_key(client, mock_approval_channel):
    """没有 Key 不能回审批：request_id 是可猜的，放行是有副作用的动作。"""
    calls = mock_approval_channel()
    resp = await client.post(
        "/api/v1/external/approvals/ap-1", json={"decision": "approve"},
    )
    assert resp.status_code in (401, 403)
    assert calls == []
