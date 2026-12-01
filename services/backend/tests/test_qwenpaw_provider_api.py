"""QwenPaw provider 热下发 —— 钉住调用顺序与「不能重发」的两处。

引擎侧这套接口有两个不讲道理的地方，错了都不会报错，只会静默走偏：

- ``POST /custom-providers`` 撞到同名 id **不报错**，靠 ``_resolve_custom_provider_id``
  改名成 ``<id>-new`` 再建一条。所以必须先 GET 再决定建还是改，否则每同步一次多出
  一个僵尸 provider；
- ``POST /{id}/models`` 撞到已存在的 model 直接 404，所以已有的不能重发。

另外 ``POST /custom-providers`` 不收 ``api_key``，凭证只能靠随后的
``PUT /{id}/config``——少这一步 provider 建出来是空 key，对话照样失败。
"""

from types import SimpleNamespace

import pytest

from app.services.runtime import qwenpaw_agent_api


class _FakeGateway:
    """记下每一次调用，并按引擎的真实语义返回。"""

    def __init__(self, existing: list[dict] | None = None):
        self.calls: list[tuple[str, str, dict | None]] = []
        self._existing = existing or []

    async def request(self, fs, method, path, payload=None, **kwargs):
        self.calls.append((method, path, payload))
        if method == "GET" and path == "/api/models":
            return self._existing
        return {}

    @property
    def paths(self) -> list[tuple[str, str]]:
        return [(m, p) for m, p, _ in self.calls]


def _patch(monkeypatch, gateway: _FakeGateway) -> None:
    monkeypatch.setattr(qwenpaw_agent_api, "_request", gateway.request)


_PROVIDERS = [{
    "id": "staffos-vllm",
    "name": "staffos-vllm",
    "base_url": "http://llm-proxy:4100/vllm/v1",
    "api_key": "wp-token",
    "chat_model": "OpenAIChatModel",
    "models": [{"id": "qwen3", "name": "qwen3"}],
}]
_ACTIVE = {"provider_id": "staffos-vllm", "model": "qwen3"}


async def test_creates_then_configures_then_activates(monkeypatch) -> None:
    gateway = _FakeGateway()
    _patch(monkeypatch, gateway)

    await qwenpaw_agent_api.apply_providers(
        SimpleNamespace(), _PROVIDERS, _ACTIVE,
    )

    assert gateway.paths == [
        ("GET", "/api/models"),
        ("POST", "/api/models/custom-providers"),
        ("PUT", "/api/models/staffos-vllm/config"),
        ("PUT", "/api/models/active"),
    ]
    # 建的那一步不收 api_key，凭证必须由随后的 config 补上
    create_body = gateway.calls[1][2]
    assert "api_key" not in create_body
    assert create_body["default_base_url"] == "http://llm-proxy:4100/vllm/v1"
    assert gateway.calls[2][2]["api_key"] == "wp-token"
    assert gateway.calls[3][2] == {
        "provider_id": "staffos-vllm", "model": "qwen3", "scope": "global",
    }


async def test_does_not_recreate_existing_provider(monkeypatch) -> None:
    """已存在就只改配置。重发 POST 会被引擎改名成 staffos-vllm-new。"""
    gateway = _FakeGateway(existing=[{
        "id": "staffos-vllm",
        "models": [{"id": "qwen3"}],
        "extra_models": [],
    }])
    _patch(monkeypatch, gateway)

    await qwenpaw_agent_api.apply_providers(
        SimpleNamespace(), _PROVIDERS, _ACTIVE,
    )

    assert gateway.paths == [
        ("GET", "/api/models"),
        ("PUT", "/api/models/staffos-vllm/config"),
        ("PUT", "/api/models/active"),
    ]


async def test_adds_only_missing_models(monkeypatch) -> None:
    """已登记的 model 不能重发（引擎的 add_model 撞重复直接 404）。"""
    gateway = _FakeGateway(existing=[{
        "id": "staffos-vllm",
        "models": [],
        "extra_models": [{"id": "qwen3"}],
    }])
    _patch(monkeypatch, gateway)

    providers = [{**_PROVIDERS[0], "models": [
        {"id": "qwen3", "name": "qwen3"},
        {"id": "qwen3-max", "name": "qwen3-max"},
    ]}]
    await qwenpaw_agent_api.apply_providers(SimpleNamespace(), providers, _ACTIVE)

    added = [p for m, p, _ in gateway.calls if m == "POST"]
    assert added == ["/api/models/staffos-vllm/models"]
    assert gateway.calls[2][2]["id"] == "qwen3-max"


async def test_removes_stale_providers(monkeypatch) -> None:
    gateway = _FakeGateway(existing=[
        {"id": "staffos-vllm", "models": [{"id": "qwen3"}]},
        {"id": "staffos-openai", "models": []},
    ])
    _patch(monkeypatch, gateway)

    await qwenpaw_agent_api.apply_providers(
        SimpleNamespace(), _PROVIDERS, _ACTIVE,
        stale_ids=["staffos-openai", "never-existed"],
    )

    deletes = [p for m, p, _ in gateway.calls if m == "DELETE"]
    assert deletes == ["/api/models/custom-providers/staffos-openai"]


async def test_stale_removal_failure_does_not_block_activation(monkeypatch) -> None:
    """清不掉旧的不该拖垮新的：多留一条陈旧 provider 只是多一个选项，
    而中断在这里会让新凭证根本没机会生效。"""
    gateway = _FakeGateway(existing=[{"id": "staffos-openai", "models": []}])
    original = gateway.request

    async def _request(fs, method, path, payload=None, **kwargs):
        if method == "DELETE":
            gateway.calls.append((method, path, payload))
            raise qwenpaw_agent_api.QwenPawAgentApiError("boom", status=400)
        return await original(fs, method, path, payload, **kwargs)

    monkeypatch.setattr(qwenpaw_agent_api, "_request", _request)

    await qwenpaw_agent_api.apply_providers(
        SimpleNamespace(), _PROVIDERS, _ACTIVE, stale_ids=["staffos-openai"],
    )

    assert ("PUT", "/api/models/active") in gateway.paths


async def test_skips_activation_without_active_slot(monkeypatch) -> None:
    gateway = _FakeGateway()
    _patch(monkeypatch, gateway)

    await qwenpaw_agent_api.apply_providers(SimpleNamespace(), _PROVIDERS, None)

    assert ("PUT", "/api/models/active") not in gateway.paths


async def test_propagates_gateway_error(monkeypatch) -> None:
    """热下发失败必须抛出去——调用方靠它决定回落到写盘 + 重启。"""

    async def _boom(fs, method, path, payload=None, **kwargs):
        raise qwenpaw_agent_api.QwenPawAgentApiError("gateway down")

    monkeypatch.setattr(qwenpaw_agent_api, "_request", _boom)

    with pytest.raises(qwenpaw_agent_api.QwenPawAgentApiError):
        await qwenpaw_agent_api.apply_providers(
            SimpleNamespace(), _PROVIDERS, _ACTIVE,
        )
