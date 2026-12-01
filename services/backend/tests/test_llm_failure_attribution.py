"""平台推理失败的归因，以及分诊降级文案是否把它讲清楚。

「智能分派不可用」曾对所有原因一视同仁 —— 没配置、连不上、被拒、响应异常、
不是 JSON 要采取的动作完全不同，混成一句话等于让用户去翻 pod 日志。
「没配置」本身也还要再分：代理地址、平台密钥、系统模型、模型协议，四者
分别在部署 env 和管理端两个地方，说不清是哪个就只能挨个试。
"""

import httpx

from app.services import llm_internal
from app.services.llm_internal import LlmFailure
from app.services.triage import matcher, planner


def _candidate(name: str = "文档专员") -> matcher.Candidate:
    return matcher.Candidate(
        instance_id="i1", name=name, description="", summary="",
        keywords=[], cluster_id="c1", online=True,
    )


async def test_chat_completion_passes_through_resolve_failure(monkeypatch) -> None:
    async def _no_target(db):
        return None, LlmFailure.no_platform_key

    monkeypatch.setattr(llm_internal, "resolve_target_ex", _no_target)
    text, failure = await llm_internal.chat_completion_ex(None, "sys", "user")
    assert text is None
    assert failure is LlmFailure.no_platform_key


async def test_resolve_reports_missing_proxy_url(monkeypatch) -> None:
    monkeypatch.setattr(llm_internal.settings, "LLM_PROXY_INTERNAL_URL", "")
    monkeypatch.setattr(llm_internal.settings, "LLM_PROXY_URL", "")
    # db 用不到：这一环在碰库之前就断了
    target, failure = await llm_internal.resolve_target_ex(None)
    assert target is None
    assert failure is LlmFailure.no_proxy_url


async def test_resolve_reports_missing_platform_key(monkeypatch) -> None:
    """代理地址配了、模型也配了，但平台密钥是空的。

    ``docker-compose.yml`` 里 ``LLM_PROXY_PLATFORM_KEY`` 默认就是空串，是部署时
    最容易漏的一项，且它一空平台推理全线失效 —— 必须单独说出来。
    """
    monkeypatch.setattr(llm_internal.settings, "LLM_PROXY_INTERNAL_URL", "http://llm-proxy:8080")
    monkeypatch.setattr(llm_internal.settings, "LLM_PROXY_PLATFORM_KEY", "")
    target, failure = await llm_internal.resolve_target_ex(None)
    assert target is None
    assert failure is LlmFailure.no_platform_key


async def test_resolve_target_wrapper_keeps_old_shape(monkeypatch) -> None:
    """既有调用方仍拿 target|None。"""
    monkeypatch.setattr(llm_internal.settings, "LLM_PROXY_INTERNAL_URL", "")
    monkeypatch.setattr(llm_internal.settings, "LLM_PROXY_URL", "")
    assert await llm_internal.resolve_target(None) is None


async def test_chat_json_reports_not_json(monkeypatch) -> None:
    async def _plain_text(db, system_prompt, user_content, **kwargs):
        return "抱歉，我无法回答这个问题。", None

    monkeypatch.setattr(llm_internal, "chat_completion_ex", _plain_text)
    parsed, failure = await llm_internal.chat_json_ex(None, "sys", "user")
    assert parsed is None
    assert failure is LlmFailure.not_json


async def test_chat_json_passes_through_upstream_failure(monkeypatch) -> None:
    """上游就没拿到正文时，归因要原样传出去，不能被改写成 not_json。"""
    async def _unreachable(db, system_prompt, user_content, **kwargs):
        return None, LlmFailure.unreachable

    monkeypatch.setattr(llm_internal, "chat_completion_ex", _unreachable)
    parsed, failure = await llm_internal.chat_json_ex(None, "sys", "user")
    assert parsed is None
    assert failure is LlmFailure.unreachable


async def test_chat_json_success_has_no_failure(monkeypatch) -> None:
    async def _ok(db, system_prompt, user_content, **kwargs):
        return '```json\n{"decision": "single"}\n```', None

    monkeypatch.setattr(llm_internal, "chat_completion_ex", _ok)
    parsed, failure = await llm_internal.chat_json_ex(None, "sys", "user")
    assert parsed == {"decision": "single"}
    assert failure is None


async def test_chat_json_wrapper_keeps_old_shape(monkeypatch) -> None:
    """既有三个调用方仍拿 dict|None，不受归因改造影响。"""
    async def _ok(db, system_prompt, user_content, **kwargs):
        return '{"a": 1}', None

    monkeypatch.setattr(llm_internal, "chat_completion_ex", _ok)
    assert await llm_internal.chat_json(None, "sys", "user") == {"a": 1}


def test_describe_failure_covers_every_case() -> None:
    for failure in LlmFailure:
        assert llm_internal.describe_failure(failure)
    assert llm_internal.describe_failure(None) == ""


async def test_planner_fallback_names_the_broken_link(monkeypatch) -> None:
    async def _no_platform_key(db, system_prompt, user_content, **kwargs):
        return None, LlmFailure.no_platform_key

    monkeypatch.setattr(llm_internal, "chat_json_ex", _no_platform_key)
    plan = await planner.decide(None, "写份周报", [_candidate()])

    # 降级仍要选出人来 —— 分诊是提效功能，不能因为它挡住用户
    assert plan.decision == "single"
    assert plan.chosen_ids == ["i1"]
    assert plan.llm_used is False
    # 但理由里必须点出是哪一环断了，这条会原样发进群聊
    assert "平台推理密钥未配置" in plan.reason
    assert "文档专员" in plan.reason


async def test_timeout_is_not_reported_as_unreachable(monkeypatch) -> None:
    """超时与连不上必须分开。

    推理服务健康、请求也真的在被处理（llm-proxy 那边照常记一条 200 的用量），
    只是我们没等到。报成「连不上」会把排查引到网络上，而实际要做的是调大超时
    或换个更快的默认模型。
    """
    target = llm_internal.InternalLlmTarget(
        api_key="k", provider="vllm", model="qwen3", proxy_url="http://proxy",
    )

    async def _resolved(db):
        return target, None

    class _TimingOutClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, *a, **kw):
            raise httpx.ReadTimeout("timed out")

    monkeypatch.setattr(llm_internal, "resolve_target_ex", _resolved)
    monkeypatch.setattr(llm_internal.httpx, "AsyncClient", _TimingOutClient)

    text, failure = await llm_internal.chat_completion_ex(None, "sys", "user")
    assert text is None
    assert failure is LlmFailure.timeout
    assert llm_internal.describe_failure(failure) == "推理服务响应超时"


async def test_planner_fallback_names_the_timeout(monkeypatch) -> None:
    async def _timeout(db, system_prompt, user_content, **kwargs):
        return None, LlmFailure.timeout

    monkeypatch.setattr(llm_internal, "chat_json_ex", _timeout)
    plan = await planner.decide(None, "写份周报", [_candidate()])
    assert "响应超时" in plan.reason
    assert "连不上" not in plan.reason


async def test_planner_fallback_distinguishes_protocol_mismatch(monkeypatch) -> None:
    """配了默认模型但协议不对时，不能再说「未配置」—— 管理端明明是配好的。"""
    async def _incompatible(db, system_prompt, user_content, **kwargs):
        return None, LlmFailure.incompatible_protocol

    monkeypatch.setattr(llm_internal, "chat_json_ex", _incompatible)
    plan = await planner.decide(None, "写份周报", [_candidate()])
    assert "协议不支持平台内部推理" in plan.reason


async def test_planner_fallback_without_attribution_stays_readable(monkeypatch) -> None:
    """归因缺失（理论上不该发生）时不能留下「不可用（）」这种空括号。"""
    async def _opaque(db, system_prompt, user_content, **kwargs):
        return None, None

    monkeypatch.setattr(llm_internal, "chat_json_ex", _opaque)
    plan = await planner.decide(None, "写份周报", [_candidate()])
    assert "（）" not in plan.reason
    assert plan.reason.startswith("智能分派不可用")


async def test_planner_asks_when_no_candidates() -> None:
    """一个候选都没有时才交回用户，与 LLM 可用性无关。"""
    plan = await planner.decide(None, "写份周报", [])
    assert plan.decision == "ask"
    assert plan.needs_confirm is True
