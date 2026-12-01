"""会话级思考强度（对位 Managed Agents 的 `model.effort`）。

重点是**三态语义**与**非法值不拖垮整轮**：引擎收到不认的 effort 会回
`RUNTIME_CONFIG_INVALID` 并让这一轮失败，所以平台侧先挡一道。
"""

import pytest

from app.services.tunnel.adapter import EFFORT_LEVELS, sanitize_effort


def test_accepts_exactly_what_the_engine_accepts():
    # 与引擎的 VALID_EFFORT_LEVELS 对齐（1.4.9 镜像 ws/handler.ts:127）。
    assert set(EFFORT_LEVELS) == {"low", "medium", "high", "max"}
    for level in EFFORT_LEVELS:
        assert sanitize_effort(level) == level


def test_normalizes_case_and_spacing():
    assert sanitize_effort("  HIGH ") == "high"
    assert sanitize_effort("Medium") == "medium"


@pytest.mark.parametrize("value", ["", None, "ultra", "很高", "0", "none"])
def test_unknown_values_fall_back_to_engine_default(value):
    """宁可退回引擎默认，也不要因为一个拼错的档位让整轮对话失败。"""
    assert sanitize_effort(value) == ""


@pytest.mark.asyncio
async def test_effort_rides_along_in_the_chat_payload(monkeypatch):
    """effort 与 model 走同一条 set_runtime_config，都要出现在 chat.request 里。"""
    payloads = await _capture_chat_payloads(
        monkeypatch, model="claude-opus-5", effort="high",
    )

    assert payloads[0]["model"] == "claude-opus-5"
    assert payloads[0]["effort"] == "high"


@pytest.mark.asyncio
async def test_empty_effort_is_omitted_from_the_payload(monkeypatch):
    """空 = 沿用引擎默认，不该往帧里塞一个空字段。"""
    payloads = await _capture_chat_payloads(monkeypatch, model="m")

    assert "effort" not in payloads[0]


async def _capture_chat_payloads(monkeypatch, **chat_kwargs) -> list[dict]:
    """跑一次 adapter.send_chat_request，把它送出去的 payload 收回来。

    只替掉最外层的 `_send`：payload 的拼装（哪些字段带、哪些省）正是被测对象，
    不能连它一起 mock 掉。
    """
    from types import SimpleNamespace

    from app.services.tunnel.adapter import TunnelAdapter

    adapter = TunnelAdapter()
    # register_stream 是返回的 AsyncChatStream 用来登记自己的，这里没人读那个流。
    adapter._connections["inst-1"] = SimpleNamespace(  # noqa: SLF001
        ws=object(), register_stream=lambda *_a, **_kw: None,
    )

    sent: list[dict] = []

    async def _fake_send(_ws, msg):
        sent.append(msg.payload)

    monkeypatch.setattr(adapter, "_send", _fake_send)
    await adapter.send_chat_request("inst-1", [{"role": "user", "content": "hi"}], **chat_kwargs)

    assert sent, "没有发出 chat.request"
    return sent
