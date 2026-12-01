"""平台内部 LLM 调用 — 后端自身经 LLM Proxy 做一次性推理。

用于后端需要「一次性、非会话」推理的场景（会话标题总结、智能体分诊、全局调度），
与 AI 员工的对话链路无关，不经隧道。

凭证来源：``settings.LLM_PROXY_PLATFORM_KEY``。模型取系统 LLM Key 里置了
``is_default`` 的那条（`system_init_service` 在首启向导里落的就是它），没有默认
再回退第一个「协议可用且已选定模型」的 provider（OpenAI 兼容，或由 Proxy 翻译的
Gemini）。平台自身的智能不依赖任何 AI 员工。

单租户下不再发 ``X-Platform-Org-Id`` —— 已经没有组织主体可代发了。

失败语义：一律返回 None 并记日志，不抛异常 —— 内部推理是增强能力，
不允许因它中断主流程。

发得出去却调不通时（超时 / 连不上 / 被拒 / 响应形状不对），目标模型按
「provider + 模型」进入短冷却（``upstream_cooldown``）：冷却期内的调用直接返回
上一次的失败归因，不再发请求。降级结果与真调一遍完全一致，只是不用再等一遍
超时 —— 一次分诊里补几个能力画像就是连着调好几次，一次没戏基本就是次次没戏。
"""

from __future__ import annotations

import json
import logging
import re
from enum import Enum

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.base import not_deleted
from app.models.org_llm_key import SystemLlmKey
from app.services.upstream_cooldown import Cooldown

logger = logging.getLogger(__name__)

# 三档超时。全部从 ``LLM_INTERNAL_TIMEOUT_S`` 派生，因为它们等的是**同一个**平台
# 默认模型 —— 换一套慢模型部署时该一起变。各处写死绝对秒数的后果已经踩过一次：
# 调大了配置项，而所有调用方都传着自己的 timeout，等于一处没生效，其余照旧静默降级。
#
# 分档只按「用户在不在等」，不按 token 预算：token 少不代表快，带思考的模型出
# 一个 64 token 的标题也要先想完。
DEFAULT_TIMEOUT_S = settings.LLM_INTERNAL_TIMEOUT_S
"""后台档。用户没在等这一步的结果（会话标题、能力画像、交付汇总）。"""

INTERACTIVE_TIMEOUT_S = settings.LLM_INTERNAL_INTERACTIVE_TIMEOUT_S
"""交互档。卡在用户等待路径中间（分诊决策、交付核查、首条群消息），宁可早点降级。"""

LONG_TIMEOUT_S = DEFAULT_TIMEOUT_S * 2
"""长文档。要独立写出一整篇答复而不只是做个判断（平台兜底作答）。"""

# 按「provider + 模型」分别冷却：换个模型救得回来的事，不该被上一个拖着。
_cooldown = Cooldown("llm_internal")


def reset_cooldown() -> None:
    """清掉全部内部推理冷却。管理端改完系统模型配置后调用，免得还要等一个冷却期。"""
    _cooldown.reset()


class LlmFailure(str, Enum):
    """内部推理失败的归因。

    调用方拿到 ``None`` 时只知道「没成」，而这几种情况要采取的动作完全不同：
    配置缺失要去管理端补，连不上要看网络，格式异常是模型的问题。降级文案照搬
    一句「不可用」等于把排查成本全推给用户。
    """

    no_proxy_url = "no_proxy_url"
    """``LLM_PROXY_URL`` / ``LLM_PROXY_INTERNAL_URL`` 都是空的。"""
    no_platform_key = "no_platform_key"
    """``LLM_PROXY_PLATFORM_KEY`` 是空的 —— 平台主体认证根本没开。"""
    no_model = "no_model"
    """一条系统 LLM Key 都没有，或者有但没选定任何模型。"""
    incompatible_protocol = "incompatible_protocol"
    """有配好的模型，但它说的不是 OpenAI chat-completions 协议（如 Anthropic）。"""
    unreachable = "unreachable"
    """请求发不出去（网络、DNS、连接被拒）。"""
    timeout = "timeout"
    """连上了、也在算，但没在超时内答完。

    与 :attr:`unreachable` 分开，因为动作完全不同：那个要查网络，这个要么调大
    ``LLM_INTERNAL_TIMEOUT_S``，要么换个快点的默认模型。把两者说成同一句
    「连不上」会让人对着一个健康的推理服务查网络。
    """
    rejected = "rejected"
    """Proxy 返回 4xx/5xx：平台 key 对不上、provider 没配 Working Plan Key、配额用尽。"""
    bad_shape = "bad_shape"
    """HTTP 200 但响应体不是 chat-completions 的形状。"""
    not_json = "not_json"
    """拿到正文了，但不是一个 JSON 对象（仅 ``chat_json`` 会给）。"""


_FAILURE_TEXT = {
    LlmFailure.no_proxy_url: "平台未配置 LLM Proxy 地址",
    LlmFailure.no_platform_key: "平台推理密钥未配置",
    LlmFailure.no_model: "管理端未选定可用的系统模型",
    LlmFailure.incompatible_protocol: "系统默认模型的协议不支持平台内部推理",
    LlmFailure.unreachable: "推理服务连不上",
    LlmFailure.timeout: "推理服务响应超时",
    LlmFailure.rejected: "推理服务拒绝了请求",
    LlmFailure.bad_shape: "推理服务返回异常",
    LlmFailure.not_json: "模型没按要求返回 JSON",
}


def describe_failure(failure: LlmFailure | None) -> str:
    """给用户看的一句话归因。"""
    return _FAILURE_TEXT.get(failure, "") if failure else ""


# 会开冷却的失败：请求确实发出去了，而结果说明「这个模型现在就是调不通」。
#
# 配置类的四种（no_proxy_url / no_platform_key / no_model / incompatible_protocol）
# 不在其中 —— 它们连 HTTP 都没发，本来就是毫秒级返回，冷却对它们毫无意义。
# ``not_json`` 也不在：那是模型对着某个 prompt 没按格式答，换个调用点未必重现，
# 拿它熄掉整个模型太狠了。
_COOLDOWN_FAILURES = frozenset({
    LlmFailure.unreachable,
    LlmFailure.timeout,
    LlmFailure.rejected,
    LlmFailure.bad_shape,
})

# 内部推理固定说 OpenAI chat-completions 协议（POST /{provider}/v1/chat/completions），
# 所以选 provider 时必须排掉 Proxy 接不住这条路径的，否则请求会打到错误的端点上。
#
# Gemini 不在此列：Proxy 会把 chat-completions 请求翻译成 generateContent 再把响应
# 翻回来（``_handle_gemini_proxy``），平台主体请求也走同一条 ``_forward``，非流式
# 完全可用 —— 之前把它一并排掉，等于让「默认模型选了 Gemini」的部署凭空失去平台推理。
# codex 另需个人 Key，平台主体走不通。
_UNSUPPORTED_PROVIDERS = {"anthropic", "minimax-anthropic", "codex"}
_UNSUPPORTED_API_TYPES = {"anthropic-messages"}

# LLM 常把 JSON 裹在 markdown 代码围栏里，解析前需剥离。
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL)


class InternalLlmTarget:
    """内部推理调用所需的全部参数。

    ``provider`` 不可省：LLM Proxy 的路由是 ``/{provider}/v1/...``，只有模型 id
    时会被解析成 provider="v1" 而 404。
    """

    __slots__ = ("api_key", "provider", "model", "proxy_url", "extra_headers")

    def __init__(
        self,
        api_key: str,
        provider: str,
        model: str,
        proxy_url: str,
        extra_headers: dict[str, str] | None = None,
    ):
        self.api_key = api_key
        self.provider = provider
        self.model = model
        self.proxy_url = proxy_url
        self.extra_headers = extra_headers or {}

    @property
    def chat_url(self) -> str:
        return f"{self.proxy_url}/{self.provider}/v1/chat/completions"


def _first_model_id(selected: list | None) -> str | None:
    """从 selected_models / allowed_models 里取第一个可用模型 id。

    两处的元素形态都可能是 ``{"id": ..., "name": ...}`` 或裸字符串。
    """
    for m in selected or []:
        if isinstance(m, dict):
            model_id = m.get("id") or m.get("name")
            if model_id:
                return str(model_id)
        elif isinstance(m, str) and m.strip():
            return m.strip()
    return None


def _supports_chat_completions(provider: str, api_type: str | None) -> bool:
    """这个 provider 能不能经 Proxy 用 chat-completions 调通（含 Proxy 的协议翻译）。"""
    return (
        provider not in _UNSUPPORTED_PROVIDERS
        and (api_type or "") not in _UNSUPPORTED_API_TYPES
    )


async def _resolve_platform_target(
    db: AsyncSession, proxy_url: str,
) -> tuple[InternalLlmTarget | None, LlmFailure | None]:
    """用平台 key 解析目标。

    系统默认模型（is_default + default_model）优先；没设默认或默认项的协议
    Proxy 接不住时，回退「第一个协议可用且已选定模型的 provider」。
    """
    rows = (await db.execute(
        select(SystemLlmKey).where(
            SystemLlmKey.is_active.is_(True),
            not_deleted(SystemLlmKey),
        ).order_by(SystemLlmKey.created_at.asc())
    )).scalars().all()

    def _build(provider: str, model: str) -> InternalLlmTarget:
        return InternalLlmTarget(
            api_key=settings.LLM_PROXY_PLATFORM_KEY,
            provider=provider,
            model=model,
            proxy_url=proxy_url,
        )

    # 默认项被协议卡掉时，最终失败要说「协议不兼容」而不是「没选模型」——
    # 管理端明明配了默认模型，一句「未选定」只会让人以为自己没保存成功。
    default_blocked_by_protocol = False

    for row in rows:
        if not row.is_default or not row.default_model:
            continue
        if _supports_chat_completions(row.provider, row.api_type):
            return _build(row.provider, row.default_model), None
        default_blocked_by_protocol = True
        logger.info(
            "llm_internal: 默认 provider %s 的协议平台内部推理说不了，回退下一个",
            row.provider,
        )
        break

    for row in rows:
        if not _supports_chat_completions(row.provider, row.api_type):
            continue
        model = _first_model_id(row.allowed_models)
        if not model:
            continue
        return _build(row.provider, model), None

    # 三处「配置没配全」的日志一律 warning：它们是平台推理彻底失效的根因，
    # info 在部署的默认日志级别下看不见，用户只会看到一句「智能分派不可用」。
    if default_blocked_by_protocol:
        logger.warning(
            "llm_internal: 系统默认模型的协议平台内部推理说不了（Anthropic 系 / codex），"
            "且没有别的可用 provider 可回退 —— 平台内部推理只会走 "
            "POST /{provider}/v1/chat/completions（Gemini 由 Proxy 翻译），"
            "请在管理端另配一个 OpenAI 兼容或 Gemini 的 provider",
        )
        return None, LlmFailure.incompatible_protocol

    logger.warning(
        "llm_internal: 没有「协议可用且已选定模型」的系统 LLM Key —— "
        "请在管理端为某个 OpenAI 兼容（或 Gemini）provider 选定模型，或把它设为默认",
    )
    return None, LlmFailure.no_model


async def resolve_target(db: AsyncSession) -> InternalLlmTarget | None:
    """解析平台内部推理的目标；任一环节缺失返回 None。"""
    target, _ = await resolve_target_ex(db)
    return target


async def resolve_target_ex(
    db: AsyncSession,
) -> tuple[InternalLlmTarget | None, LlmFailure | None]:
    """同 :func:`resolve_target`，另外返回是哪一环没配。

    四种缺失要采取的动作完全不同（改部署 env / 改部署 env / 去管理端选模型 /
    换一个兼容协议的 provider），合成一句「平台推理未配置」等于让人挨个试。
    """
    proxy_url = (
        settings.LLM_PROXY_INTERNAL_URL or settings.LLM_PROXY_URL or ""
    ).rstrip("/")
    if not proxy_url:
        logger.warning(
            "llm_internal: LLM_PROXY_URL / LLM_PROXY_INTERNAL_URL 均未配置，"
            "平台推理（会话标题、智能分派、调度核查）全部不可用",
        )
        return None, LlmFailure.no_proxy_url

    if settings.LLM_PROXY_PLATFORM_KEY:
        return await _resolve_platform_target(db, proxy_url)

    logger.warning(
        "llm_internal: LLM_PROXY_PLATFORM_KEY 未配置 —— 它必须与 llm-proxy 的 "
        "PLATFORM_API_KEY 同值，留空则平台主体认证关闭",
    )
    return None, LlmFailure.no_platform_key


async def chat_completion(
    db: AsyncSession,
    system_prompt: str,
    user_content: str,
    *,
    temperature: float = 0.3,
    max_tokens: int = 512,
    timeout: float = DEFAULT_TIMEOUT_S,
    purpose: str = "",
) -> str | None:
    """单轮非流式推理，返回回复正文；任何失败返回 None。

    只关心「成没成」的调用方用这个；要把失败原因讲给用户听的用
    :func:`chat_completion_ex`。
    """
    text, _ = await chat_completion_ex(
        db, system_prompt, user_content,
        temperature=temperature, max_tokens=max_tokens,
        timeout=timeout, purpose=purpose,
    )
    return text


def _fail(
    cooldown_key: str, failure: LlmFailure,
) -> tuple[None, LlmFailure]:
    """记一次失败（该冷却的才冷却）并返回 ``chat_completion_ex`` 的失败元组。"""
    if failure in _COOLDOWN_FAILURES:
        _cooldown.fail(cooldown_key, failure.value)
    return None, failure


async def chat_completion_ex(
    db: AsyncSession,
    system_prompt: str,
    user_content: str,
    *,
    temperature: float = 0.3,
    max_tokens: int = 512,
    timeout: float = DEFAULT_TIMEOUT_S,
    purpose: str = "",
) -> tuple[str | None, LlmFailure | None]:
    """同 :func:`chat_completion`，另外返回失败归因（成功时为 None）。"""
    tag = purpose or "chat"
    target, failure = await resolve_target_ex(db)
    if target is None:
        return None, failure

    cooldown_key = f"{target.provider}|{target.model}"
    blocked = _cooldown.blocked(cooldown_key)
    if blocked:
        # 上一次的归因原样奉还：调用方据此拼给用户的降级文案不该因为「这次是被
        # 冷却挡下的」而变含糊，它要说的仍是那个真实的根因。
        logger.info(
            "llm_internal[%s]: %s 冷却中，跳过本次调用（上次：%s）",
            tag, cooldown_key, blocked,
        )
        return None, LlmFailure(blocked)

    payload = {
        "model": target.model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {target.api_key}",
        **target.extra_headers,
    }

    try:
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            resp = await client.post(
                target.chat_url,
                headers=headers,
                json=payload,
            )
    except httpx.TimeoutException as exc:
        # 超时要单独说：服务是健康的，请求也真的在被处理（llm-proxy 那边会照常
        # 记一条 200 的用量），只是我们没等到。报成「连不上」会把排查引到网络上。
        logger.warning(
            "llm_internal[%s]: proxy timed out after %.1fs (%s, model=%s): %s —— "
            "带思考的模型一次决策常要 30s+，必要时调大 LLM_INTERNAL_TIMEOUT_S "
            "或换一个更快的系统默认模型",
            tag, timeout, target.chat_url, target.model, exc,
        )
        return _fail(cooldown_key, LlmFailure.timeout)
    except httpx.RequestError as exc:
        logger.warning(
            "llm_internal[%s]: proxy request failed (%s): %s",
            tag, target.chat_url, exc,
        )
        return _fail(cooldown_key, LlmFailure.unreachable)

    if resp.status_code >= 400:
        logger.warning(
            "llm_internal[%s]: proxy returned %s for %s (model=%s): %s",
            tag, resp.status_code, target.chat_url, target.model, resp.text[:200],
        )
        return _fail(cooldown_key, LlmFailure.rejected)

    try:
        content = resp.json()["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        logger.warning("llm_internal[%s]: unexpected response shape: %s", tag, exc)
        return _fail(cooldown_key, LlmFailure.bad_shape)

    # 模型可能返回 "content": null（工具调用、安全拦截、思考模型未输出正文等）。
    # 直接 str(None) 会得到字符串 "None" 并被当作合法标题写进数据库。
    if content is None:
        logger.warning("llm_internal[%s]: response content is null", tag)
        return _fail(cooldown_key, LlmFailure.bad_shape)

    _cooldown.ok(cooldown_key)
    return str(content), None


def parse_json_object(raw: str) -> dict | None:
    """从 LLM 回复中解析出一个 JSON 对象，容忍 markdown 围栏与前后赘述。"""
    text = (raw or "").strip()
    if not text:
        return None

    fenced = _JSON_FENCE_RE.search(text)
    if fenced:
        text = fenced.group(1).strip()
    else:
        # 无围栏时截取首个 { 到末个 } —— 模型常在 JSON 前后加解释性文字。
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            text = text[start:end + 1]

    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


async def chat_json(
    db: AsyncSession,
    system_prompt: str,
    user_content: str,
    *,
    temperature: float = 0.2,
    max_tokens: int = 1024,
    timeout: float = DEFAULT_TIMEOUT_S,
    purpose: str = "",
) -> dict | None:
    """单轮推理并把回复解析为 JSON 对象；失败（含解析失败）返回 None。"""
    parsed, _ = await chat_json_ex(
        db, system_prompt, user_content,
        temperature=temperature, max_tokens=max_tokens,
        timeout=timeout, purpose=purpose,
    )
    return parsed


async def chat_json_ex(
    db: AsyncSession,
    system_prompt: str,
    user_content: str,
    *,
    temperature: float = 0.2,
    max_tokens: int = 1024,
    timeout: float = DEFAULT_TIMEOUT_S,
    purpose: str = "",
) -> tuple[dict | None, LlmFailure | None]:
    """同 :func:`chat_json`，另外返回失败归因（成功时为 None）。"""
    raw, failure = await chat_completion_ex(
        db, system_prompt, user_content,
        temperature=temperature, max_tokens=max_tokens,
        timeout=timeout, purpose=purpose,
    )
    if raw is None:
        return None, failure
    parsed = parse_json_object(raw)
    if parsed is None:
        logger.warning(
            "llm_internal[%s]: response is not a JSON object: %s",
            purpose or "chat_json", raw[:200],
        )
        return None, LlmFailure.not_json
    return parsed, None
