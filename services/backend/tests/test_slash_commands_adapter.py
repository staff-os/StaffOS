"""斜杠命令清单：向引擎要、要不到就降级，而不是抛 5xx。

工作台输入框的 ``/`` 面板拿这条通路填内容。三件事必须钉住：

- 清单确实是向引擎要的，路径按 QwenPaw 的真实约定拼（per-agent —— 一个宿主容器
  住着好几位员工，拼错就列成了别人的命令）；
- ``None``（不支持）与 ``[]``（支持但此刻没有）是两个不同的答案，合并了工作台就
  分不清该不该走平台兜底；
- 引擎不通时降级，**不能**把异常抛到端点上——命令面板是锦上添花，聊天本身还得能用。

**只有 QwenPaw 挂这条通路。** DataAgent 虽然也有清单端点，但它的斜杠命令只在
WebSocket 客户端通路上执行（``handleUserMessage`` 里的 ``getDesktopSlashCommand``），
平台的 adapter 不经过那里——照着列出来再发过去，命令会被当普通文本喂给模型。
"""

import pytest

from app.services.runtime import qwenpaw_agent_api
from app.services.runtime.config_adapter import get_config_adapter


class _FakeGateway:
    """记下调用，按引擎的真实响应形状返回。"""

    def __init__(self, response=None, raises: Exception | None = None):
        self.calls: list[tuple[str, str]] = []
        self._response = response
        self._raises = raises

    async def request(self, fs, method, path, payload=None, **kwargs):
        self.calls.append((method, path))
        if self._raises is not None:
            raise self._raises
        return self._response


class _FakeFS:
    """占位 —— 这条通路只把 fs 递给传输层，自己不读文件。"""


# ── qwenpaw：per-agent ────────────────────────────────────────────────


async def test_qwenpaw_asks_the_engine_per_agent(monkeypatch) -> None:
    gateway = _FakeGateway({"commands": [
        {"name": "clear", "description": "Clear the conversation context", "category": "conversation"},
        {"name": "compact", "description": "Compact the context", "category": "conversation"},
    ]})
    monkeypatch.setattr(qwenpaw_agent_api, "_request", gateway.request)

    adapter = get_config_adapter("qwenpaw", "sales-helper")
    commands = await adapter.list_slash_commands(_FakeFS())

    assert gateway.calls == [
        ("GET", "/api/agents/sales-helper/workspace/commands/available"),
    ]
    assert [c["name"] for c in commands] == ["clear", "compact"]
    assert commands[0]["description"] == "Clear the conversation context"
    assert commands[0]["category"] == "conversation"


async def test_qwenpaw_without_agent_key_reports_unsupported(monkeypatch) -> None:
    """定位不到 workspace 时报「不支持」，而不是去猜一个 —— 猜错列的是别人的命令。"""
    gateway = _FakeGateway({"commands": [{"name": "clear"}]})
    monkeypatch.setattr(qwenpaw_agent_api, "_request", gateway.request)

    adapter = get_config_adapter("qwenpaw", None)
    assert await adapter.list_slash_commands(_FakeFS()) is None
    assert gateway.calls == []


async def test_qwenpaw_strips_leading_slash_and_drops_nameless(monkeypatch) -> None:
    gateway = _FakeGateway({"commands": [
        {"name": "/clear"},
        {"name": ""},
        {"description": "没有 name"},
        "不是 dict",
    ]})
    monkeypatch.setattr(qwenpaw_agent_api, "_request", gateway.request)

    adapter = get_config_adapter("qwenpaw", "a1")
    assert [c["name"] for c in await adapter.list_slash_commands(_FakeFS())] == ["clear"]


@pytest.mark.parametrize("body", [None, {}, {"commands": None}, "纯文本"])
async def test_qwenpaw_odd_response_is_empty_not_crash(monkeypatch, body) -> None:
    monkeypatch.setattr(qwenpaw_agent_api, "_request", _FakeGateway(body).request)
    adapter = get_config_adapter("qwenpaw", "a1")
    assert await adapter.list_slash_commands(_FakeFS()) == []


# ── 未接入的引擎 ─────────────────────────────────────────────────────


@pytest.mark.parametrize("runtime", ["openclaw", "hermes", "dataagent"])
async def test_engines_without_native_commands_report_none(runtime) -> None:
    """不挂这条通路的引擎一律报 None，工作台据此走平台兜底。

    - openclaw / hermes：没有本地源码可依据，不猜；
    - dataagent：**有**清单端点，但命令只在 WS 客户端通路上执行，平台 adapter 走的
      不是那条路。实测把 ``/clear`` 发过去，模型自己回了一句「这是 CLI 内置命令，
      由客户端直接处理」——它当普通文本收下了。
    """
    adapter = get_config_adapter(runtime)
    assert await adapter.list_slash_commands(_FakeFS()) is None
