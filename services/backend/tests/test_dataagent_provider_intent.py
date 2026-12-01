"""DataAgent provider 意图的字段契约。

两条契约锁在这里：

1. 引擎侧 `ModelMappingSchema` 要求 main/fast/balanced/powerful **四个**都是必填
   字符串（`server/types/provider.ts`），少一个 zod 会把整条请求打回 400
   （"expected string, received undefined"），bridge 的同步就静默失败、实例里
   一个 provider 都没有。
2. `catalog` 是会话级换模型的唯一依据 —— DataAgent 的 session API 不收模型参数，
   bridge 只能靠「模型名 → baseUrl/apiFormat」查表，为该模型单独落一条 provider 记录
   （`bridges/dataagent/src/provisioner.ts::resolveSessionRuntime`）。表里少一个模型，
   用户在工作台选它就会收到「已不在团队可用清单中」。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.services.llm_config_service import (
    DATAAGENT_MANAGED_PROVIDER_NAME,
    _build_dataagent_provider_intent,
)

# 引擎 ModelMappingSchema 的必填键，改这里必须先确认引擎侧同步放宽。
REQUIRED_MODEL_KEYS = {"main", "fast", "balanced", "powerful"}


@pytest.fixture
def proxy_url(monkeypatch):
    from app.services import llm_config_service

    monkeypatch.setattr(
        llm_config_service.settings, "LLM_PROXY_INTERNAL_URL", "http://llm-proxy:4511",
    )
    monkeypatch.setattr(
        llm_config_service.settings, "LLM_PROXY_URL", "http://llm-proxy:4511",
    )
    return "http://llm-proxy:4511"


def _cfg(**kw):
    """一条参与下发的配置。

    形状与 `_resolve_effective_llm_configs` 产出的一致：组织级来源的 `selected_models`
    是 None，模型由 `_org_allowed_models_as_selected` 从 org key 的白名单里解出来。
    """
    base = dict(
        provider="deepseek",
        key_source="org",
        selected_models=None,
        base_url=None,
        api_type=None,
        is_default=True,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _org_key(provider: str, models: list[str], *, is_default: bool = False):
    return SimpleNamespace(
        provider=provider,
        allowed_models=models,
        is_default=is_default,
        default_model=models[0] if models and is_default else None,
    )


class TestDataAgentProviderIntent:
    def test_models_carry_all_required_keys(self, proxy_url):
        intent = _build_dataagent_provider_intent(
            [_cfg()], wp_api_key="wp-key",
            org_keys={"deepseek": _org_key("deepseek", ["deepseek-v4-flash"], is_default=True)},
            use_external_proxy=False,
        )
        assert intent is not None
        assert set(intent["models"]) == REQUIRED_MODEL_KEYS
        assert all(intent["models"][k] == "deepseek-v4-flash" for k in REQUIRED_MODEL_KEYS)

    def test_managed_name_is_the_cross_language_contract(self, proxy_url):
        # bridge 靠这个名字认领上次建的记录走更新，改名会每次同步都新建一条。
        intent = _build_dataagent_provider_intent(
            [_cfg()], wp_api_key="wp-key",
            org_keys={"deepseek": _org_key("deepseek", ["deepseek-v4-flash"], is_default=True)},
            use_external_proxy=False,
        )
        assert intent["name"] == DATAAGENT_MANAGED_PROVIDER_NAME

    def test_default_provider_wins(self, proxy_url):
        configs = [
            _cfg(provider="aliyun-bailian", is_default=False),
            _cfg(provider="deepseek", is_default=True),
        ]
        org_keys = {
            "aliyun-bailian": _org_key("aliyun-bailian", ["qwen3"]),
            "deepseek": _org_key("deepseek", ["deepseek-v4-flash"], is_default=True),
        }
        intent = _build_dataagent_provider_intent(
            configs, wp_api_key="wp-key", org_keys=org_keys, use_external_proxy=False,
        )
        assert intent["models"]["main"] == "deepseek-v4-flash"

    def test_provider_without_model_is_skipped(self, proxy_url):
        # 没有可用模型的 provider 落到引擎会被 "Main model is required" 拒掉。
        configs = [
            _cfg(provider="aliyun-bailian", is_default=True),
            _cfg(provider="deepseek", is_default=False),
        ]
        org_keys = {
            "aliyun-bailian": _org_key("aliyun-bailian", []),
            "deepseek": _org_key("deepseek", ["deepseek-v4-flash"]),
        }
        intent = _build_dataagent_provider_intent(
            configs, wp_api_key="wp-key", org_keys=org_keys, use_external_proxy=False,
        )
        assert intent is not None
        assert intent["models"]["main"] == "deepseek-v4-flash"

    def test_no_usable_model_returns_none(self, proxy_url):
        intent = _build_dataagent_provider_intent(
            [_cfg()], wp_api_key="wp-key",
            org_keys={"deepseek": _org_key("deepseek", [])},
            use_external_proxy=False,
        )
        assert intent is None


class TestDataAgentCatalog:
    """catalog：会话级换模型时 bridge 查的那张表。"""

    def test_catalog_covers_every_org_model_across_providers(self, proxy_url):
        configs = [
            _cfg(provider="deepseek", is_default=True),
            _cfg(provider="aliyun-bailian", is_default=False),
        ]
        org_keys = {
            "deepseek": _org_key("deepseek", ["deepseek-v4-flash"], is_default=True),
            "aliyun-bailian": _org_key("aliyun-bailian", ["qwen3", "qwen3-max"]),
        }
        intent = _build_dataagent_provider_intent(
            configs, wp_api_key="wp-key", org_keys=org_keys, use_external_proxy=False,
        )
        by_model = {e["model"]: e for e in intent["catalog"]}
        assert set(by_model) == {"deepseek-v4-flash", "qwen3", "qwen3-max"}
        # 换模型要连 baseUrl 一起换 —— 不同供应商在 LLM Proxy 上是不同的路由。
        assert by_model["qwen3"]["baseUrl"] == f"{proxy_url}/aliyun-bailian/v1"
        assert by_model["deepseek-v4-flash"]["baseUrl"] == f"{proxy_url}/deepseek/v1"

    def test_active_model_is_present_in_catalog(self, proxy_url):
        # bridge 从别的模型切回默认模型时同样要查表，主模型不在表里就切不回去。
        intent = _build_dataagent_provider_intent(
            [_cfg()], wp_api_key="wp-key",
            org_keys={"deepseek": _org_key("deepseek", ["deepseek-v4-flash"], is_default=True)},
            use_external_proxy=False,
        )
        assert intent["models"]["main"] in {e["model"] for e in intent["catalog"]}

    def test_catalog_entries_carry_engine_enum_values(self, proxy_url):
        # presetId / apiFormat 给了枚举外的值，引擎的 zod 会整条 400。
        intent = _build_dataagent_provider_intent(
            [_cfg(provider="anthropic", api_type="anthropic-messages")],
            wp_api_key="wp-key",
            org_keys={"anthropic": _org_key("anthropic", ["claude-sonnet-5"], is_default=True)},
            use_external_proxy=False,
        )
        entry = intent["catalog"][0]
        assert entry["apiFormat"] == "messages_compatible"
        assert entry["presetId"] == "custom"
        # anthropic-messages 的 base 不带 /v1：引擎自己会拼 /v1/messages。
        assert entry["baseUrl"] == f"{proxy_url}/anthropic"
