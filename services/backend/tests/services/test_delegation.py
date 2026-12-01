"""Agent-as-a-Tool 委派原语。

委派的价值全在"失败可区分"上：编排器要靠 status 决定换人、重试还是回问用户，
所以六种终态每一种都得钉住。这些测试不碰 DB —— delegate() 只认 instance_id。
"""

import asyncio

import pytest

from app.services import delegation
from app.services.delegation import DelegationStatus, delegate
from app.services.tunnel.protocol import TunnelMessage, TunnelMessageType

pytestmark = pytest.mark.asyncio

_INSTANCE = "inst-1"


class FakeAdapter:
    """够用的隧道替身：给定一串上行消息，记录发出的取消。"""

    def __init__(
        self,
        messages=None,
        *,
        connected: bool = True,
        send_error: Exception | None = None,
        hang: bool = False,
    ):
        self._messages = messages or []
        self._connected = connected
        self._send_error = send_error
        self._hang = hang
        self.cancels: list[tuple[str, str]] = []
        self.send_kwargs: dict | None = None

    async def wait_until_connected(self, instance_id, *, timeout=12.0):
        return self._connected

    async def send_chat_request(self, instance_id, messages, **kwargs):
        if self._send_error:
            raise self._send_error
        self.send_kwargs = {"messages": messages, **kwargs}
        return _FakeStream(self._messages, hang=self._hang)

    async def send_chat_cancel(self, instance_id, request_id):
        self.cancels.append((instance_id, request_id))
        return True


class _FakeStream:
    request_id = "req-1"

    def __init__(self, messages, *, hang: bool = False):
        self._messages = list(messages)
        self._hang = hang
        self._i = 0

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self._i < len(self._messages):
            mtype, payload = self._messages[self._i]
            self._i += 1
            return TunnelMessage(type=mtype, payload=payload)
        if self._hang:
            # 模拟 AsyncChatStream 的 idle timeout：流在静默后结束，
            # 没有 CHAT_RESPONSE_DONE。delegate 据此判定 timeout。
            raise StopAsyncIteration
        raise StopAsyncIteration


def _chunk(text: str):
    return (TunnelMessageType.CHAT_RESPONSE_CHUNK, {"content": text})


def _done(**usage):
    return (TunnelMessageType.CHAT_RESPONSE_DONE, {"usage": usage} if usage else {})


def _install(monkeypatch, adapter: FakeAdapter) -> FakeAdapter:
    monkeypatch.setattr(delegation, "tunnel_adapter", adapter)
    return adapter


# ── 成功路径 ────────────────────────────────────────

async def test_delegate_returns_joined_text_and_usage(monkeypatch):
    adapter = _install(monkeypatch, FakeAdapter([
        _chunk("上季度"), _chunk("销售额增长 12%"),
        _done(input_tokens=120, output_tokens=45, cached_tokens=8),
    ]))

    result = await delegate(_INSTANCE, "汇总上季度销售")

    assert result.ok
    assert result.status is DelegationStatus.ok
    assert result.text == "上季度销售额增长 12%"
    assert result.usage == {
        "input_tokens": 120, "output_tokens": 45, "cached_tokens": 8,
    }
    assert result.instance_id == _INSTANCE
    assert not result.truncated
    assert adapter.cancels == []


async def test_delegate_passes_session_key_for_queue_isolation(monkeypatch):
    """不带 session_key 会让同一实例的所有委派串行，必须原样透传。"""
    adapter = _install(monkeypatch, FakeAdapter([_chunk("ok"), _done()]))

    await delegate(
        _INSTANCE, "做事", workspace_id="ws-1", session_key="dispatch-9",
        trace_id="trace-7",
    )

    assert adapter.send_kwargs["session_key"] == "dispatch-9"
    assert adapter.send_kwargs["workspace_id"] == "ws-1"
    assert adapter.send_kwargs["trace_id"] == "trace-7"
    # 静默期（子 Agent 等审批）不能被当成流结束
    assert adapter.send_kwargs["heartbeat"] is True


async def test_delegate_prefixes_context_into_single_user_turn(monkeypatch):
    """不下发 system prompt —— 覆盖被委派者的人设会让"选谁"失去意义。"""
    adapter = _install(monkeypatch, FakeAdapter([_chunk("ok"), _done()]))

    await delegate(_INSTANCE, "写周报", context="目标：Q3 复盘")

    messages = adapter.send_kwargs["messages"]
    assert len(messages) == 1
    assert messages[0]["role"] == "user"
    assert messages[0]["content"] == "目标：Q3 复盘\n\n写周报"


async def test_delegate_without_context_sends_bare_subtask(monkeypatch):
    adapter = _install(monkeypatch, FakeAdapter([_chunk("ok"), _done()]))

    await delegate(_INSTANCE, "  写周报  ")

    assert adapter.send_kwargs["messages"][0]["content"] == "写周报"


async def test_delegate_ignores_heartbeat_frames(monkeypatch):
    _install(monkeypatch, FakeAdapter([
        (delegation.STREAM_HEARTBEAT, {}),
        _chunk("答案"),
        (delegation.STREAM_HEARTBEAT, {}),
        _done(),
    ]))

    result = await delegate(_INSTANCE, "做事")

    assert result.ok
    assert result.text == "答案"


# ── 失败路径 ────────────────────────────────────────

async def test_delegate_reports_empty_when_no_text(monkeypatch):
    """跑完但没吐正文，对编排器而言等于没干活，不能算成功。"""
    _install(monkeypatch, FakeAdapter([_done(output_tokens=3)]))

    result = await delegate(_INSTANCE, "做事")

    assert result.status is DelegationStatus.empty
    assert not result.ok


async def test_delegate_treats_whitespace_only_as_empty(monkeypatch):
    _install(monkeypatch, FakeAdapter([_chunk("  \n "), _done()]))

    result = await delegate(_INSTANCE, "做事")

    assert result.status is DelegationStatus.empty


async def test_delegate_offline_when_tunnel_never_connects(monkeypatch):
    adapter = _install(monkeypatch, FakeAdapter(connected=False))

    result = await delegate(_INSTANCE, "做事", connect_timeout_s=0.01)

    assert result.status is DelegationStatus.offline
    assert adapter.send_kwargs is None


async def test_delegate_offline_when_send_raises_connection_error(monkeypatch):
    """wait_until_connected 通过后仍可能刚好断开。"""
    _install(monkeypatch, FakeAdapter(send_error=ConnectionError("not connected")))

    result = await delegate(_INSTANCE, "做事")

    assert result.status is DelegationStatus.offline
    assert "not connected" in result.error


async def test_delegate_surfaces_upstream_error_and_keeps_partial(monkeypatch):
    _install(monkeypatch, FakeAdapter([
        _chunk("已经算到一半"),
        (TunnelMessageType.CHAT_RESPONSE_ERROR, {"error": "tunnel closed"}),
    ]))

    result = await delegate(_INSTANCE, "做事")

    assert result.status is DelegationStatus.error
    assert result.error == "tunnel closed"
    # 部分正文要带回去 —— 编排器可能还用得上
    assert result.text == "已经算到一半"


async def test_delegate_times_out_and_cancels_upstream(monkeypatch):
    """超时必须真正中止上游 run，而不是只在后端放弃等待。"""
    adapter = _install(monkeypatch, FakeAdapter([_chunk("开始")], hang=True))

    result = await delegate(_INSTANCE, "做事", idle_timeout_s=0.05)

    assert result.status is DelegationStatus.timeout
    assert result.text == "开始"
    assert adapter.cancels == [(_INSTANCE, "req-1")]


async def test_delegate_honours_cancel_event_and_cancels_upstream(monkeypatch):
    adapter = _install(monkeypatch, FakeAdapter([_chunk("一"), _chunk("二"), _done()]))
    cancel = asyncio.Event()
    cancel.set()

    result = await delegate(_INSTANCE, "做事", cancel_event=cancel)

    assert result.status is DelegationStatus.cancelled
    assert adapter.cancels == [(_INSTANCE, "req-1")]


async def test_delegate_cancel_event_checked_mid_stream(monkeypatch):
    """取消在流中途落地时，已收到的正文仍要保留。"""
    cancel = asyncio.Event()

    class _Adapter(FakeAdapter):
        pass

    adapter = _install(monkeypatch, _Adapter([
        _chunk("一"), _chunk("二"), _done(),
    ]))

    async def sink(stream, data):
        if data.get("delta") == "一":
            cancel.set()

    result = await delegate(_INSTANCE, "做事", cancel_event=cancel, on_event=sink)

    assert result.status is DelegationStatus.cancelled
    assert result.text == "一"
    assert adapter.cancels == [(_INSTANCE, "req-1")]


# ── 中间态转发 ──────────────────────────────────────

async def test_delegate_forwards_mid_state_events(monkeypatch):
    _install(monkeypatch, FakeAdapter([
        (TunnelMessageType.CHAT_RESPONSE_AGENT_EVENT,
         {"stream": "thinking", "data": {"delta": "先看数据"}}),
        (TunnelMessageType.CHAT_RESPONSE_AGENT_EVENT,
         {"stream": "tool", "data": {"toolCallId": "c1", "phase": "start", "name": "read"}}),
        (TunnelMessageType.CHAT_RESPONSE_AGENT_EVENT,
         {"stream": "plan", "data": {"steps": []}}),
        # 白名单外的流不转发
        (TunnelMessageType.CHAT_RESPONSE_AGENT_EVENT,
         {"stream": "mystery", "data": {"x": 1}}),
        _chunk("结论"),
        _done(),
    ]))
    seen: list[tuple[str, dict]] = []

    async def sink(stream, data):
        seen.append((stream, data))

    result = await delegate(_INSTANCE, "做事", on_event=sink)

    assert result.ok
    assert [s for s, _ in seen] == ["thinking", "tool", "plan", "text"]
    assert seen[1][1]["toolCallId"] == "c1"
    assert seen[3][1] == {"delta": "结论"}


async def test_delegate_forwards_legacy_thinking_channel(monkeypatch):
    """旧 bridge 走 CHAT_RESPONSE_THINKING，仍要能接。"""
    _install(monkeypatch, FakeAdapter([
        (TunnelMessageType.CHAT_RESPONSE_THINKING, {"content": "想一下"}),
        _chunk("答"),
        _done(),
    ]))
    seen: list[tuple[str, dict]] = []

    async def sink(stream, data):
        seen.append((stream, data))

    await delegate(_INSTANCE, "做事", on_event=sink)

    assert seen[0] == ("thinking", {"delta": "想一下"})


async def test_delegate_forwards_qwenpaw_tool_frames(monkeypatch):
    """qwenpaw / hermes 链路的工具帧要翻成 tool 流的 start / result。

    这条是回归闸：这几种帧曾经一个分支都没有，掉进末尾「当作正文」的分支后，
    因为 payload 里没有 content 被静默丢掉 —— 表现就是走分诊链路的会话（通用
    助手）里工具卡片一个都不显示，而单聊那条链路好好的。
    """
    _install(monkeypatch, FakeAdapter([
        (TunnelMessageType.CHAT_RESPONSE_TOOL, {
            "call_id": "c1", "name": "web_search",
            "arguments": '{"search_term": "武汉天气"}',
        }),
        (TunnelMessageType.CHAT_RESPONSE_TOOL_RESULT, {
            "call_id": "c1", "ok": True, "result": "多云", "latency_ms": 42,
        }),
        _chunk("今天多云"),
        _done(),
    ]))
    seen: list[tuple[str, dict]] = []

    async def sink(stream, data):
        seen.append((stream, data))

    result = await delegate(_INSTANCE, "查天气", on_event=sink)

    assert result.ok
    assert [s for s, _ in seen] == ["tool", "tool", "text"]
    start = seen[0][1]
    assert start["phase"] == "start"
    assert start["toolCallId"] == "c1"
    assert start["name"] == "web_search"
    assert start["args"] == {"search_term": "武汉天气"}
    done = seen[1][1]
    assert done["phase"] == "result"
    # 结果帧只带 call_id，工具名要从调用帧记下来，否则卡片上是一片空白
    assert done["name"] == "web_search"
    assert done["isError"] is False
    assert done["result"] == "多云"


async def test_delegate_forwards_streaming_tool_frames(monkeypatch):
    """流式工具帧：id 与 name 分批到达，齐了才发一次 start。"""
    _install(monkeypatch, FakeAdapter([
        (TunnelMessageType.CHAT_RESPONSE_TOOL_DELTA, {"index": 0, "id": "c9"}),
        (TunnelMessageType.CHAT_RESPONSE_TOOL_DELTA, {"index": 0, "name": "shell"}),
        (TunnelMessageType.CHAT_RESPONSE_TOOL_DELTA, {
            "index": 0, "arguments_delta": '{"cmd": "ls"}',
        }),
        (TunnelMessageType.CHAT_RESPONSE_TOOL_RESULT, {
            "call_id": "c9", "ok": False, "error": "boom",
        }),
        _done(),
    ]))
    seen: list[tuple[str, dict]] = []

    async def sink(stream, data):
        seen.append((stream, data))

    await delegate(_INSTANCE, "跑个命令", on_event=sink)

    starts = [d for s, d in seen if s == "tool" and d["phase"] == "start"]
    assert len(starts) == 1, "同一个工具调用只该开一张卡"
    assert starts[0]["name"] == "shell"
    results = [d for s, d in seen if s == "tool" and d["phase"] == "result"]
    assert results and results[0]["isError"] is True
    assert results[0]["error"] == "boom"


async def test_delegate_survives_failing_event_sink(monkeypatch):
    """事件转发是旁路，sink 抛异常不能让委派失败。"""
    _install(monkeypatch, FakeAdapter([_chunk("答案"), _done()]))

    async def bad_sink(stream, data):
        raise RuntimeError("sink exploded")

    result = await delegate(_INSTANCE, "做事", on_event=bad_sink)

    assert result.ok
    assert result.text == "答案"


# ── 保护 ────────────────────────────────────────────

async def test_delegate_truncates_runaway_output(monkeypatch):
    over = delegation.MAX_TEXT_CHARS + 500
    _install(monkeypatch, FakeAdapter([_chunk("x" * over), _chunk("more"), _done()]))

    result = await delegate(_INSTANCE, "做事")

    assert result.truncated
    assert len(result.text) == delegation.MAX_TEXT_CHARS


async def test_delegate_never_raises_on_unexpected_stream_failure(monkeypatch):
    class _Boom(FakeAdapter):
        async def send_chat_request(self, instance_id, messages, **kwargs):
            self.send_kwargs = {}

            class _S:
                request_id = "req-1"

                def __aiter__(self):
                    return self

                async def __anext__(self):
                    raise RuntimeError("boom")

            return _S()

    _install(monkeypatch, _Boom())

    result = await delegate(_INSTANCE, "做事")

    assert result.status is DelegationStatus.error
    assert "boom" in result.error
