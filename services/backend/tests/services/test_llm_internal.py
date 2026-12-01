"""平台内部 LLM 调用的主体解析与 URL 构造。

重点覆盖：
1. Proxy 路由是 ``/{provider}/v1/...``，少了 provider 段会被解析成 provider="v1"
   而 404 —— 这曾是一个真实缺陷，chat_url 的断言是它的回归测试。
2. 平台主体解析：站内有可用 provider 时返回目标，否则返回 None。
"""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.org_llm_key import SystemLlmKey
from app.models.user import User
from app.services import llm_internal

pytestmark = pytest.mark.asyncio

_PLATFORM_KEY = "platform-key-for-test"


@pytest.fixture
def with_proxy_url(monkeypatch):
    monkeypatch.setattr(
        llm_internal.settings, "LLM_PROXY_INTERNAL_URL", "http://llm-proxy:8080",
    )
    monkeypatch.setattr(llm_internal.settings, "LLM_PROXY_URL", "")


@pytest.fixture
def with_platform_key(monkeypatch):
    monkeypatch.setattr(
        llm_internal.settings, "LLM_PROXY_PLATFORM_KEY", _PLATFORM_KEY,
    )


@pytest.fixture
def without_platform_key(monkeypatch):
    monkeypatch.setattr(llm_internal.settings, "LLM_PROXY_PLATFORM_KEY", "")


async def _add_provider(
    db: AsyncSession,
    user_id: str,
    *,
    provider: str,
    allowed_models: list | None,
    api_type: str | None = "openai-completions",
    is_active: bool = True,
    is_default: bool = False,
    default_model: str | None = None,
) -> SystemLlmKey:
    row = SystemLlmKey(
        provider=provider,
        api_key="sk-upstream",
        api_type=api_type,
        is_active=is_active,
        allowed_models=allowed_models,
        is_default=is_default,
        default_model=default_model,
        created_by=user_id,
    )
    db.add(row)
    await db.commit()
    return row




# ── 纯函数 ──────────────────────────────────────────

def test_first_model_id_accepts_dict_and_str():
    assert llm_internal._first_model_id([{"id": "m1"}]) == "m1"
    # 只有 name 时用 name 兜底
    assert llm_internal._first_model_id([{"name": "m2"}]) == "m2"
    assert llm_internal._first_model_id(["  m3  "]) == "m3"
    # 前面的空项要跳过而不是让整体失败
    assert llm_internal._first_model_id([{}, "", "m4"]) == "m4"


def test_first_model_id_returns_none_when_empty():
    assert llm_internal._first_model_id(None) is None
    assert llm_internal._first_model_id([]) is None
    assert llm_internal._first_model_id([{}, ""]) is None


def test_supports_chat_completions_rejects_only_untranslatable_protocols():
    assert llm_internal._supports_chat_completions("openai", "openai-completions")
    assert llm_internal._supports_chat_completions("deepseek", None)
    # Gemini 可用：Proxy 的 _handle_gemini_proxy 会把 chat-completions 翻译成
    # generateContent 再翻回来，平台主体请求走的是同一条 _forward。
    assert llm_internal._supports_chat_completions("gemini", None)
    assert llm_internal._supports_chat_completions("custom", "google-generative-ai")
    assert not llm_internal._supports_chat_completions("anthropic", None)
    assert not llm_internal._supports_chat_completions("codex", None)
    # provider 名字看不出协议时，靠 api_type 判断
    assert not llm_internal._supports_chat_completions("custom", "anthropic-messages")


def test_chat_url_includes_provider_segment():
    """回归：少了 provider 段会被 Proxy 解析成 provider="v1" 而 404。"""
    target = llm_internal.InternalLlmTarget(
        api_key="k", provider="deepseek", model="deepseek-chat",
        proxy_url="http://llm-proxy:8080",
    )
    assert target.chat_url == (
        "http://llm-proxy:8080/deepseek/v1/chat/completions"
    )


# ── 目标解析 ────────────────────────────────────────

async def test_resolve_target_returns_none_without_proxy_url(
    db_session: AsyncSession, monkeypatch,
):
    monkeypatch.setattr(llm_internal.settings, "LLM_PROXY_INTERNAL_URL", "")
    monkeypatch.setattr(llm_internal.settings, "LLM_PROXY_URL", "")
    assert await llm_internal.resolve_target(db_session) is None


async def test_resolve_target_prefers_platform_principal(
    db_session: AsyncSession,
    test_user_fixture: User,
    with_proxy_url,
    with_platform_key,
):
    """平台 key 已配 + 组织有可用 provider：走平台主体。"""
    await _add_provider(
        db_session, test_user_fixture.id,
        provider="deepseek", allowed_models=["deepseek-chat"],
    )

    target = await llm_internal.resolve_target(db_session)

    assert target is not None
    assert target.api_key == _PLATFORM_KEY
    assert target.provider == "deepseek"
    assert target.model == "deepseek-chat"


async def test_resolve_target_prefers_system_default_model(
    db_session: AsyncSession,
    test_user_fixture: User,
    with_proxy_url,
    with_platform_key,
):
    """站内设了默认模型：不按 created_at 顺序取第一个，而是用默认那条。"""
    await _add_provider(
        db_session, test_user_fixture.id,
        provider="openai", allowed_models=["gpt-4o"],
    )
    await _add_provider(
        db_session, test_user_fixture.id,
        provider="deepseek", allowed_models=["deepseek-chat", "deepseek-r1"],
        is_default=True, default_model="deepseek-r1",
    )

    target = await llm_internal.resolve_target(db_session)

    assert target is not None
    assert target.provider == "deepseek"
    # 默认模型不是 allowed_models 的首项，说明确实读的 default_model
    assert target.model == "deepseek-r1"


async def test_resolve_target_falls_back_when_default_not_openai_compatible(
    db_session: AsyncSession,
    test_user_fixture: User,
    with_proxy_url,
    with_platform_key,
):
    """默认项是 anthropic 协议：平台说不了，回退到 OpenAI 兼容的那条。"""
    await _add_provider(
        db_session, test_user_fixture.id,
        provider="anthropic", allowed_models=["claude-x"],
        api_type="anthropic-messages", is_default=True, default_model="claude-x",
    )
    await _add_provider(
        db_session, test_user_fixture.id,
        provider="deepseek", allowed_models=["deepseek-chat"],
    )

    target = await llm_internal.resolve_target(db_session)

    assert target is not None
    assert target.provider == "deepseek"
    assert target.model == "deepseek-chat"


async def test_resolve_target_platform_skips_non_openai_provider(
    db_session: AsyncSession,
    test_user_fixture: User,
    with_proxy_url,
    with_platform_key,
):
    """站内只有 anthropic：平台说不了那个协议，应跳过而不是返回一个打不通的目标。"""
    await _add_provider(
        db_session, test_user_fixture.id,
        provider="anthropic", allowed_models=["claude-x"],
        api_type="anthropic-messages",
    )
    assert await llm_internal.resolve_target(db_session) is None


async def test_resolve_target_accepts_gemini_default(
    db_session: AsyncSession,
    test_user_fixture: User,
    with_proxy_url,
    with_platform_key,
):
    """默认模型是 Gemini：Proxy 会做协议翻译，不该被后端自己挡在门外。

    挡掉的后果是「管理端配着默认模型，群里却说平台推理未配置」。
    """
    await _add_provider(
        db_session, test_user_fixture.id,
        provider="gemini", allowed_models=["gemini-2.5-pro"],
        api_type="google-generative-ai",
        is_default=True, default_model="gemini-2.5-pro",
    )
    target = await llm_internal.resolve_target(db_session)

    assert target is not None
    assert target.provider == "gemini"
    assert target.model == "gemini-2.5-pro"


async def test_resolve_target_attributes_protocol_mismatch(
    db_session: AsyncSession,
    test_user_fixture: User,
    with_proxy_url,
    with_platform_key,
):
    """默认模型配好了、只是协议不兼容：归因要说协议，不能说「没选模型」。

    管理端已经显示「默认 · claude-x」，此时告诉用户「未选定模型」会把排查
    引到完全错误的方向。
    """
    await _add_provider(
        db_session, test_user_fixture.id,
        provider="anthropic", allowed_models=["claude-x"],
        api_type="anthropic-messages", is_default=True, default_model="claude-x",
    )
    target, failure = await llm_internal.resolve_target_ex(db_session)
    assert target is None
    assert failure is llm_internal.LlmFailure.incompatible_protocol


async def test_resolve_target_attributes_missing_model(
    db_session: AsyncSession,
    test_user_fixture: User,
    with_proxy_url,
    with_platform_key,
):
    """provider 建了但一个模型都没勾：这才是「未选定模型」。"""
    await _add_provider(
        db_session, test_user_fixture.id,
        provider="openai", allowed_models=None,
    )
    target, failure = await llm_internal.resolve_target_ex(db_session)
    assert target is None
    assert failure is llm_internal.LlmFailure.no_model


async def test_resolve_target_platform_skips_provider_without_model(
    db_session: AsyncSession,
    test_user_fixture: User,
    with_proxy_url,
    with_platform_key,
):
    """provider 没记 allowed_models 时定不出模型，往后找下一个。"""
    await _add_provider(
        db_session, test_user_fixture.id,
        provider="openai", allowed_models=None,
    )
    await _add_provider(
        db_session, test_user_fixture.id,
        provider="deepseek", allowed_models=[{"id": "deepseek-chat"}],
    )

    target = await llm_internal.resolve_target(db_session)

    assert target is not None
    assert target.provider == "deepseek"


async def test_resolve_target_platform_ignores_inactive_provider(
    db_session: AsyncSession,
    test_user_fixture: User,
    with_proxy_url,
    with_platform_key,
):
    await _add_provider(
        db_session, test_user_fixture.id,
        provider="deepseek", allowed_models=["deepseek-chat"], is_active=False,
    )
    assert await llm_internal.resolve_target(db_session) is None


async def test_resolve_target_none_without_platform_key(
    db_session: AsyncSession,
    with_proxy_url,
    without_platform_key,
):
    assert await llm_internal.resolve_target(db_session) is None
