"""外部 API 的运行记账：每一轮都要落 AgentRun + agent_run_events + 用量。

对外的线上格式仍是 Dify 那一套，这里只钉住「对内那条路存在」——它是预算门禁、
运行记录与历史回放共同的账本。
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
from app.models.workspace_message import WorkspaceMessage


class _FakeChatStream:
    """够用的 AsyncChatStream 替身：外部 API 只用到 request_id / 迭代 / aclose。

    ``before_frame`` 在每一帧之前调用（带序号），用来在流跑到一半时插入外部动作，
    比如模拟 ``/runs/{id}/abort``。
    """

    def __init__(self, messages, before_frame=None):
        self.request_id = f"req-{uuid.uuid4().hex[:8]}"
        self._messages = messages
        self._before_frame = before_frame
        self.closed = False

    def __aiter__(self):
        return self._iter()

    async def _iter(self):
        for index, msg in enumerate(self._messages):
            if self._before_frame is not None:
                await self._before_frame(index)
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
    """给实例绑上 workspace 并发一把 API Key，返回明文。"""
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
    """把 send_chat_request 换成预置帧序列，返回那个替身流。"""
    def _install(frames, before_frame=None):
        stream = _FakeChatStream(frames, before_frame=before_frame)

        async def fake_send(instance_id, messages, **kw):
            return stream

        from app.services.tunnel import tunnel_adapter

        monkeypatch.setattr(tunnel_adapter, "send_chat_request", fake_send)
        monkeypatch.setattr(
            type(tunnel_adapter), "connected_instances",
            property(lambda self: {test_instance_fixture.id}),
        )
        return stream

    return _install


async def _runs_for(db_session, session_id: str) -> list[AgentRun]:
    result = await db_session.execute(
        select(AgentRun).where(AgentRun.session_id == session_id)
    )
    return list(result.scalars().all())


async def _event_types(db_session, run_id: str) -> list[str]:
    result = await db_session.execute(
        select(AgentRunEvent)
        .where(AgentRunEvent.run_id == run_id)
        .order_by(AgentRunEvent.event_id)
    )
    return [e.type for e in result.scalars().all()]


@pytest.mark.asyncio
async def test_streaming_call_records_run_with_usage(
    client, db_session, external_api_key, mock_external_tunnel,
):
    """一次流式调用：SSE 仍是 Dify 形状，同时落一条带用量的 completed run。"""
    from app.services.tunnel.protocol import TunnelMessageType as T

    mock_external_tunnel(_frames(
        (T.CHAT_RESPONSE_CHUNK, {"content": "你好"}),
        (T.CHAT_RESPONSE_THINKING, {"content": "让我想想"}),
        (T.CHAT_RESPONSE_TOOL, {"call_id": "c1", "name": "search", "arguments": "{}"}),
        (T.CHAT_RESPONSE_TOOL_RESULT, {"call_id": "c1", "ok": True, "result": "hit"}),
        (T.CHAT_RESPONSE_CHUNK, {"content": "，世界"}),
        (T.CHAT_RESPONSE_DONE, {"usage": {
            "input_tokens": 120, "output_tokens": 30, "cached_tokens": 5,
        }}),
    ))

    resp = await client.post(
        "/api/v1/external/chat-messages",
        headers={"Authorization": f"Bearer {external_api_key}"},
        json={"query": "hi", "user": "erp-001", "response_mode": "streaming"},
    )
    assert resp.status_code == 200

    events = _parse_sse(resp.text)
    kinds = [e["event"] for e in events]
    assert kinds[-1] == "message_end"
    assert "message" in kinds and "agent_thought" in kinds
    assert "tool_called" in kinds and "tool_result" in kinds
    answer = "".join(e["answer"] for e in events if e["event"] == "message")
    assert answer == "你好，世界"

    conversation_id = events[-1]["conversation_id"]
    runs = await _runs_for(db_session, conversation_id)
    assert len(runs) == 1
    run = runs[0]
    assert run.status == "completed"
    assert run.trigger == "external"
    assert run.stop_reason == "end_turn"
    assert run.goal == "hi"
    # 用量落到 run 上，session_budget 才聚合得到东西。
    assert run.usage_input_tokens == 120
    assert run.usage_output_tokens == 30
    assert run.usage_cached_tokens == 5

    types = await _event_types(db_session, run.id)
    assert types[0] == "run.started"
    assert types[-1] == "run.completed"
    assert "message.delta" in types
    assert "thinking.delta" in types
    assert "tool.invoked" in types
    assert "tool.completed" in types


@pytest.mark.asyncio
async def test_reply_message_carries_run_id(
    client, db_session, external_api_key, mock_external_tunnel,
):
    """回复消息要挂住 run_id，否则历史里反查不到这一轮的过程事件。"""
    from app.services.tunnel.protocol import TunnelMessageType as T

    mock_external_tunnel(_frames(
        (T.CHAT_RESPONSE_CHUNK, {"content": "done"}),
        (T.CHAT_RESPONSE_DONE, {}),
    ))

    resp = await client.post(
        "/api/v1/external/chat-messages",
        headers={"Authorization": f"Bearer {external_api_key}"},
        json={"query": "hi", "user": "erp-001", "response_mode": "streaming"},
    )
    conversation_id = _parse_sse(resp.text)[-1]["conversation_id"]
    run = (await _runs_for(db_session, conversation_id))[0]

    result = await db_session.execute(
        select(WorkspaceMessage).where(WorkspaceMessage.sender_type == "agent")
    )
    replies = list(result.scalars().all())
    assert len(replies) == 1
    assert replies[0].content == "done"
    assert replies[0].run_id == run.id


@pytest.mark.asyncio
async def test_blocking_call_records_run(
    client, db_session, external_api_key, mock_external_tunnel,
):
    """阻塞模式同样记账，返回体不变。"""
    from app.services.tunnel.protocol import TunnelMessageType as T

    mock_external_tunnel(_frames(
        (T.CHAT_RESPONSE_CHUNK, {"content": "blocking answer"}),
        (T.CHAT_RESPONSE_DONE, {"usage": {"input_tokens": 7, "output_tokens": 3}}),
    ))

    resp = await client.post(
        "/api/v1/external/chat-messages",
        headers={"Authorization": f"Bearer {external_api_key}"},
        json={"query": "hi", "user": "erp-001", "response_mode": "blocking"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["answer"] == "blocking answer"

    run = (await _runs_for(db_session, body["conversation_id"]))[0]
    assert run.status == "completed"
    assert run.usage_input_tokens == 7
    assert run.usage_output_tokens == 3


@pytest.mark.asyncio
async def test_error_frame_finalizes_run_and_keeps_usage(
    client, db_session, external_api_key, mock_external_tunnel,
):
    """失败的轮次也要收尾并记用量——不然反复失败就能绕过预算上限。"""
    from app.services.tunnel.protocol import TunnelMessageType as T

    stream = mock_external_tunnel(_frames(
        (T.CHAT_RESPONSE_CHUNK, {"content": "半句"}),
        (T.CHAT_RESPONSE_ERROR, {
            "error": "engine exploded",
            "usage": {"input_tokens": 11, "output_tokens": 2},
        }),
    ))

    resp = await client.post(
        "/api/v1/external/chat-messages",
        headers={"Authorization": f"Bearer {external_api_key}"},
        json={"query": "hi", "user": "erp-001", "response_mode": "streaming"},
    )
    events = _parse_sse(resp.text)
    assert [e["event"] for e in events][-2:] == ["error", "message_end"]

    run = (await _runs_for(db_session, events[-1]["conversation_id"]))[0]
    assert run.status == "failed"
    assert run.usage_input_tokens == 11
    assert run.usage_output_tokens == 2
    assert "run.error" in await _event_types(db_session, run.id)
    # 隧道那头的流注册要撤掉，否则引擎后续每一帧都投进没人读的队列。
    assert stream.closed


@pytest.mark.asyncio
async def test_abort_marks_run_aborted(
    client, db_session, external_api_key, mock_external_tunnel,
):
    """跑到一半被 /runs/{id}/abort 叫停：run 记 aborted，已生成的部分保留。"""
    from app.services.agent_run_registry import agent_run_registry
    from app.services.tunnel.protocol import TunnelMessageType as T

    async def abort_before_second_frame(index: int) -> None:
        if index != 1:
            return
        result = await db_session.execute(select(AgentRun))
        run = result.scalars().first()
        assert run is not None, "run 应该在第一帧之前就已落库"
        agent_run_registry.signal_cancel(run.id)

    mock_external_tunnel(
        _frames(
            (T.CHAT_RESPONSE_CHUNK, {"content": "半句"}),
            (T.CHAT_RESPONSE_CHUNK, {"content": "不会到达"}),
            (T.CHAT_RESPONSE_DONE, {}),
        ),
        before_frame=abort_before_second_frame,
    )

    resp = await client.post(
        "/api/v1/external/chat-messages",
        headers={"Authorization": f"Bearer {external_api_key}"},
        json={"query": "hi", "user": "erp-001", "response_mode": "streaming"},
    )
    assert resp.status_code == 200

    result = await db_session.execute(select(AgentRun))
    run = result.scalars().first()
    await db_session.refresh(run)
    assert run.status == "aborted"
    assert "run.aborted" in await _event_types(db_session, run.id)

    result = await db_session.execute(
        select(WorkspaceMessage).where(WorkspaceMessage.sender_type == "agent")
    )
    assert [m.content for m in result.scalars().all()] == ["半句"]


@pytest.mark.asyncio
async def test_budget_gate_sees_external_usage(
    client, db_session, external_api_key, mock_external_tunnel,
):
    """记上账之后，会话级预算门禁对外部调用才真的生效。"""
    from app.services import session_budget
    from app.services.tunnel.protocol import TunnelMessageType as T

    mock_external_tunnel(_frames(
        (T.CHAT_RESPONSE_CHUNK, {"content": "ok"}),
        (T.CHAT_RESPONSE_DONE, {"usage": {"input_tokens": 100, "output_tokens": 50}}),
    ))
    resp = await client.post(
        "/api/v1/external/chat-messages",
        headers={"Authorization": f"Bearer {external_api_key}"},
        json={"query": "hi", "user": "erp-001", "response_mode": "streaming"},
    )
    conversation_id = _parse_sse(resp.text)[-1]["conversation_id"]

    used = await session_budget.session_tokens_used(db_session, conversation_id)
    assert used == 150
