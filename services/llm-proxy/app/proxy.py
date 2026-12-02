"""LLM Proxy: resolves real API keys and forwards requests to upstream LLM providers."""

import hashlib
import hmac
import json
import logging
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, NamedTuple
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from sqlalchemy import func, or_, select

from app.codex_cli import (
    CODEX_PROVIDER,
    CodexExecutionError,
    build_chat_completion_response,
    build_chat_completion_stream_events,
    list_codex_models,
    run_codex_chat_completion,
)
from app.config import settings
from app.database import get_session
from app.models import (
    Instance,
    InstanceProviderConfig,
    LlmUsageLog,
    SystemLlmKey,
    UserLlmConfig,
    UserLlmKey,
    not_deleted,
)

logger = logging.getLogger(__name__)

router = APIRouter()

PROVIDER_DEFAULTS: dict[str, dict] = {
    "codex": {"base_url": "", "auth_type": "bearer"},
    "openai": {"base_url": "https://api.openai.com", "auth_type": "bearer"},
    "anthropic": {"base_url": "https://api.anthropic.com", "auth_type": "x-api-key"},
    "gemini": {"base_url": "https://generativelanguage.googleapis.com", "auth_type": "query_param"},
    "openrouter": {"base_url": "https://openrouter.ai/api", "auth_type": "bearer"},
    "minimax-openai": {"base_url": "https://api.minimaxi.com", "auth_type": "bearer"},
    "minimax-anthropic": {"base_url": "https://api.minimaxi.com/anthropic", "auth_type": "bearer"},
    "aliyun-bailian": {"base_url": "https://dashscope.aliyuncs.com/compatible-mode", "auth_type": "bearer"},
    "deepseek": {"base_url": "https://api.deepseek.com", "auth_type": "bearer"},
}

_OPENAI_STREAM_PROVIDERS = {"openai", "openrouter", "minimax-openai", "aliyun-bailian", "deepseek"}

_API_TYPE_AUTH: dict[str, str] = {
    "openai-completions": "bearer",
    "anthropic-messages": "x-api-key",
    "google-generative-ai": "query_param",
}

_GEMINI_UNSUPPORTED_SCHEMA_KEYS = {"$schema", "additionalProperties", "strict"}


_http_client: httpx.AsyncClient | None = None
_http_client_no_verify: httpx.AsyncClient | None = None


def _get_http_client(skip_ssl_verify: bool = False) -> httpx.AsyncClient:
    if skip_ssl_verify:
        global _http_client_no_verify
        if _http_client_no_verify is None or _http_client_no_verify.is_closed:
            _http_client_no_verify = httpx.AsyncClient(
                timeout=httpx.Timeout(300, connect=10), trust_env=True, verify=False,
            )
        return _http_client_no_verify

    global _http_client
    if _http_client is None or _http_client.is_closed:
        _http_client = httpx.AsyncClient(timeout=httpx.Timeout(300, connect=10), trust_env=True)
    return _http_client


# 引擎带回来的审计标识。session 头说明这次调用属于哪个平台会话（dataagent 由
# artifacts/dataagent-image/ 的构建期补丁注入），trace-id 是引擎给每次请求打的
# 指纹。两个头都缺失不影响转发 —— 审计精度降级，转发不受影响。
SESSION_KEY_HEADER = "x-staffos-session-key"
ENGINE_TRACE_ID_HEADER = "trace-id"


def _header_value(request: Request, name: str, max_len: int) -> str | None:
    """取请求头并按列宽截断 —— 头是引擎给的，不能假定它守规矩。"""
    value = request.headers.get(name, "").strip()
    return value[:max_len] if value else None


def _extract_proxy_token(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    api_key = request.headers.get("x-api-key", "").strip()
    if api_key:
        return api_key
    return None


def _build_target_url(provider: str, path: str, base_url: str | None, api_key: str | None) -> str:
    base = (base_url or PROVIDER_DEFAULTS.get(provider, {}).get("base_url", "")).rstrip("/")
    if base_url and path.startswith("v1/"):
        path = path[3:]
    url = f"{base}/{path}"

    prov_conf = PROVIDER_DEFAULTS.get(provider, {})
    if prov_conf.get("auth_type") == "query_param" and api_key:
        parsed = urlparse(url)
        qs = parse_qs(parsed.query)
        qs["key"] = [api_key]
        url = urlunparse(parsed._replace(query=urlencode(qs, doseq=True)))

    return url


def _build_auth_headers(
    provider: str, api_key: str, original_headers: dict, *, api_type: str | None = None,
) -> dict:
    headers = {}
    for k, v in original_headers.items():
        lower = k.lower()
        if lower in ("host", "content-length", "transfer-encoding", "authorization",
                     "x-api-key", "accept-encoding"):
            continue
        headers[k] = v

    prov_conf = PROVIDER_DEFAULTS.get(provider, {})
    if prov_conf:
        auth_type = prov_conf.get("auth_type", "bearer")
    else:
        auth_type = _API_TYPE_AUTH.get(api_type or "", "bearer")

    if auth_type == "bearer":
        headers["authorization"] = f"Bearer {api_key}"
    elif auth_type == "x-api-key":
        headers["x-api-key"] = api_key
        headers["anthropic-version"] = "2023-06-01"

    return headers


async def _check_quota(system_key_id: str, sys_limit: int | None, db) -> tuple[bool, str]:
    if sys_limit is None:
        return True, ""

    result = await db.execute(
        select(func.coalesce(func.sum(LlmUsageLog.total_tokens), 0))
        .where(LlmUsageLog.system_llm_key_id == system_key_id)
    )
    total_used = int(result.scalar())

    if total_used >= sys_limit:
        return False, f"系统额度已用尽 ({total_used}/{sys_limit} tokens)"
    return True, ""


def _maybe_inject_stream_options(body: bytes, provider: str, api_type: str | None = None) -> bytes:
    """为 OpenAI 兼容的流式请求注入 stream_options.include_usage。

    OpenAI 协议下，流式响应默认不带 usage；不注入此选项则代理无法
    从 SSE chunk 中解析出 token 用量（prompt/completion/total 全为 0）。
    自定义 provider（如 vllm）凭 api_type=openai-completions 识别。
    """
    is_openai_stream = provider in _OPENAI_STREAM_PROVIDERS or api_type == "openai-completions"
    if not is_openai_stream:
        return body
    try:
        data = json.loads(body)
        if data.get("stream") is True and "stream_options" not in data:
            data["stream_options"] = {"include_usage": True}
            return json.dumps(data).encode()
    except (json.JSONDecodeError, UnicodeDecodeError):
        pass
    return body


def _parse_usage_from_response(body: bytes) -> dict:
    try:
        data = json.loads(body)
        usage = data.get("usage", {})
        return {
            "prompt_tokens": usage.get("prompt_tokens", 0) or usage.get("input_tokens", 0),
            "completion_tokens": usage.get("completion_tokens", 0) or usage.get("output_tokens", 0),
            "total_tokens": usage.get("total_tokens", 0),
            "model": data.get("model"),
        }
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {}


def _parse_usage_from_sse_chunk(line: str) -> dict | None:
    """从一行 SSE 里取用量。返回的是**片段**，由调用方用 ``_merge_usage`` 并起来。

    两种协议的形状差得远：

    - OpenAI 兼容：整个流只有末尾一块带 usage，一次给全。
    - **Anthropic Messages**：拆成两帧，且两帧都没有 ``total_tokens``。
      ``message_start`` 把 usage 藏在 ``message`` 里，只有输入侧可信
      （``output_tokens`` 是个占位的小数字）；``message_delta`` 才在顶层给出最终
      的 ``output_tokens``。

    所以既不能只认顶层 ``usage``，也不能让后一块直接覆盖前一块 —— 按老写法，
    ``anthropic-messages`` 这一路（Claude CLI 系的引擎全走它）的流式请求
    prompt / completion / total **全记成 0**。

    ``prompt_tokens`` 不含 ``cache_read_input_tokens`` / ``cache_creation_input_tokens``：
    与平台预算的口径一致（backend 的 ``services/session_budget.py`` 明确不计缓存量），
    ``llm_usage_logs`` 也没有放缓存量的列。
    """
    if not line.startswith("data: "):
        return None
    payload = line[6:].strip()
    if payload == "[DONE]":
        return None
    try:
        data = json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict):
        return None

    message = data.get("message")
    if data.get("type") == "message_start" and isinstance(message, dict):
        usage = message.get("usage")
        if not isinstance(usage, dict):
            return None
        return {
            "prompt_tokens": _int(usage.get("input_tokens")),
            # 这一帧的 output_tokens 是占位值，真值等 message_delta，这里留 0
            # 让合并时取到后一帧的数。
            "completion_tokens": 0,
            "total_tokens": 0,
            "model": message.get("model") or data.get("model"),
        }

    usage = data.get("usage")
    if not isinstance(usage, dict):
        return None
    prompt = _int(usage.get("prompt_tokens")) or _int(usage.get("input_tokens"))
    completion = _int(usage.get("completion_tokens")) or _int(usage.get("output_tokens"))
    total = _int(usage.get("total_tokens"))
    if not (prompt or completion or total):
        return None
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total,
        "model": data.get("model"),
    }


def _int(value) -> int:
    """SSE 里的数字字段偶尔是 None / 字符串，取不出来就当 0。"""
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _merge_usage(acc: dict, part: dict) -> dict:
    """把流里陆续来的用量片段并起来，各项取大值。

    取大值而不是后来居上：Anthropic 分两帧给（前一帧只有输入侧、后一帧只有输出侧），
    OpenAI 一次给全，两种都要对。对「累计上报」的流也成立。
    """
    merged = dict(acc)
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        merged[key] = max(_int(acc.get(key)), _int(part.get(key)))
    model = part.get("model") or acc.get("model")
    if model:
        merged["model"] = model
    return merged


def _strip_content_from_response(body: bytes) -> str | None:
    """Strip content fields from response JSON, keeping only metadata.

    ``LLM_TRACE_BODY`` 打开时不再剥离 —— 审计要看到模型到底回了什么。
    体量与密钥外泄改由 ``_prepare_trace_body`` 的截断 + 脱敏兜底。
    """
    try:
        data = json.loads(body)
        if not settings.LLM_TRACE_BODY and "choices" in data:
            for choice in data.get("choices", []):
                msg = choice.get("message")
                if isinstance(msg, dict) and "content" in msg:
                    msg["content"] = None
                delta = choice.get("delta")
                if isinstance(delta, dict) and "content" in delta:
                    delta["content"] = None
        return json.dumps(data, ensure_ascii=False)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None


# 与 DataAgent 的 traceCapture 保持同一套判定（SENSITIVE_KEY_RE）。
# `token(?!s)` 是刻意写的：拦住 token / access_token / api_token，
# 放行 input_tokens / max_tokens / prompt_tokens 这些计数字段 —— 它们是审计要看的数。
_SENSITIVE_KEY_RE = re.compile(
    r'"([^"]*(?:authorization|api[-_]?key|secret|token(?!s)|cookie|password|bearer)[^"]*)"'
    r'\s*:\s*"(?:[^"\\]|\\.)*"',
    re.IGNORECASE,
)
_REDACTED = "[REDACTED]"


def _redact_sensitive(text: str) -> str:
    """把 JSON 文本里疑似凭证的字段值替换掉，保留键名便于排查。"""
    return _SENSITIVE_KEY_RE.sub(lambda m: f'"{m.group(1)}": "{_REDACTED}"', text)


def _prepare_trace_body(text: str | None) -> tuple[str | None, str | None, bool]:
    """审计留存的三件套：脱敏截断后的原文、原文 sha256、是否截断。

    sha256 算的是**脱敏后、截断前**的内容：截断只影响能看到多少，
    指纹要能代表当时完整存下来的那一份。
    """
    if text is None or not settings.LLM_TRACE_BODY:
        return None, None, False
    redacted = _redact_sensitive(text)
    digest = hashlib.sha256(redacted.encode("utf-8", errors="replace")).hexdigest()
    limit = settings.LLM_TRACE_BODY_MAX_CHARS
    if limit and len(redacted) > limit:
        return redacted[:limit], digest, True
    return redacted, digest, False


def _append_api_key_query(url: str, api_key: str | None) -> str:
    if not api_key:
        return url
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    qs["key"] = [api_key]
    return urlunparse(parsed._replace(query=urlencode(qs, doseq=True)))


def _normalize_gemini_base_url(base_url: str | None) -> str:
    base = (base_url or PROVIDER_DEFAULTS["gemini"]["base_url"]).rstrip("/")
    if base.endswith("/openai"):
        base = base[: -len("/openai")]
    if base.endswith("/v1") or base.endswith("/v1beta"):
        return base
    return f"{base}/v1beta"


def _build_gemini_target_url(base_url: str | None, api_key: str | None, path: str) -> str:
    url = f"{_normalize_gemini_base_url(base_url)}/{path.strip('/')}"
    return _append_api_key_query(url, api_key)


def _gemini_text_from_content(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        chunks: list[str] = []
        for item in content:
            if isinstance(item, str):
                chunks.append(item)
            elif isinstance(item, dict):
                if isinstance(item.get("text"), str):
                    chunks.append(item["text"])
                elif isinstance(item.get("content"), str):
                    chunks.append(item["content"])
        return "\n".join(chunks)
    return str(content)


def _openai_content_to_gemini_parts(content: Any) -> list[dict]:
    if content is None:
        return []
    if isinstance(content, str):
        return [{"text": content}]
    if not isinstance(content, list):
        return [{"text": str(content)}]

    parts: list[dict] = []
    for item in content:
        if isinstance(item, str):
            parts.append({"text": item})
            continue
        if not isinstance(item, dict):
            continue
        item_type = item.get("type")
        if item_type in {"text", "input_text"} and isinstance(item.get("text"), str):
            parts.append({"text": item["text"]})
            continue
        if item_type == "image_url":
            image_url = item.get("image_url")
            url = image_url.get("url") if isinstance(image_url, dict) else image_url
            if isinstance(url, str) and url.startswith("data:") and ";base64," in url:
                header, data = url.split(";base64,", 1)
                mime_type = header.removeprefix("data:") or "image/png"
                parts.append({"inlineData": {"mimeType": mime_type, "data": data}})
            elif isinstance(url, str) and url:
                parts.append({"fileData": {"fileUri": url}})
            continue
        if isinstance(item.get("text"), str):
            parts.append({"text": item["text"]})
    return parts


def _json_object_from_arguments(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {"arguments": raw}
    return parsed if isinstance(parsed, dict) else {"value": parsed}


def _sanitize_gemini_schema(value: Any) -> Any:
    if isinstance(value, list):
        return [_sanitize_gemini_schema(item) for item in value]
    if not isinstance(value, dict):
        return value
    cleaned: dict[str, Any] = {}
    for key, item in value.items():
        if key in _GEMINI_UNSUPPORTED_SCHEMA_KEYS:
            continue
        cleaned[key] = _sanitize_gemini_schema(item)
    return cleaned


def _openai_tools_to_gemini(tools: Any) -> list[dict]:
    if not isinstance(tools, list):
        return []
    declarations: list[dict] = []
    for tool in tools:
        if not isinstance(tool, dict) or tool.get("type") != "function":
            continue
        fn = tool.get("function")
        if not isinstance(fn, dict):
            continue
        name = str(fn.get("name", "") or "").strip()
        if not name:
            continue
        declaration: dict[str, Any] = {"name": name}
        if isinstance(fn.get("description"), str):
            declaration["description"] = fn["description"]
        parameters = fn.get("parameters")
        if isinstance(parameters, dict):
            declaration["parameters"] = _sanitize_gemini_schema(parameters)
        declarations.append(declaration)
    return [{"functionDeclarations": declarations}] if declarations else []


def _openai_tool_choice_to_gemini(tool_choice: Any) -> dict | None:
    if tool_choice in (None, "auto"):
        return None
    if tool_choice == "none":
        return {"functionCallingConfig": {"mode": "NONE"}}
    if tool_choice == "required":
        return {"functionCallingConfig": {"mode": "ANY"}}
    if isinstance(tool_choice, dict):
        fn = tool_choice.get("function")
        name = fn.get("name") if isinstance(fn, dict) else None
        if isinstance(name, str) and name.strip():
            return {"functionCallingConfig": {"mode": "ANY", "allowedFunctionNames": [name.strip()]}}
    return None


def _openai_chat_to_gemini_request(payload: dict) -> dict:
    messages = payload.get("messages")
    if not isinstance(messages, list) or not messages:
        raise ValueError("Gemini 请求缺少 messages")

    contents: list[dict] = []
    system_parts: list[dict] = []
    tool_call_names: dict[str, str] = {}

    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role", "user") or "user")
        if role in {"system", "developer"}:
            text = _gemini_text_from_content(msg.get("content")).strip()
            if text:
                system_parts.append({"text": text})
            continue

        if role == "tool":
            tool_call_id = str(msg.get("tool_call_id", "") or "")
            name = str(msg.get("name", "") or tool_call_names.get(tool_call_id, "") or "tool_result")
            contents.append({
                "role": "user",
                "parts": [{
                    "functionResponse": {
                        "name": name,
                        "response": {"result": _gemini_text_from_content(msg.get("content"))},
                    }
                }],
            })
            continue

        gemini_role = "model" if role == "assistant" else "user"
        parts = _openai_content_to_gemini_parts(msg.get("content"))
        if role == "assistant":
            for tool_call in msg.get("tool_calls") or []:
                if not isinstance(tool_call, dict):
                    continue
                fn = tool_call.get("function")
                if not isinstance(fn, dict):
                    continue
                name = str(fn.get("name", "") or "").strip()
                if not name:
                    continue
                tool_call_id = str(tool_call.get("id", "") or "")
                if tool_call_id:
                    tool_call_names[tool_call_id] = name
                parts.append({
                    "functionCall": {
                        "name": name,
                        "args": _json_object_from_arguments(fn.get("arguments")),
                    }
                })
        if parts:
            contents.append({"role": gemini_role, "parts": parts})

    if not contents:
        raise ValueError("Gemini 请求没有可发送内容")

    request_body: dict[str, Any] = {"contents": contents}
    if system_parts:
        request_body["systemInstruction"] = {"parts": system_parts}

    generation_config: dict[str, Any] = {}
    if "temperature" in payload and payload.get("temperature") is not None:
        generation_config["temperature"] = payload["temperature"]
    if "top_p" in payload and payload.get("top_p") is not None:
        generation_config["topP"] = payload["top_p"]
    if "max_tokens" in payload and payload.get("max_tokens") is not None:
        generation_config["maxOutputTokens"] = payload["max_tokens"]
    stop = payload.get("stop")
    if isinstance(stop, str):
        generation_config["stopSequences"] = [stop]
    elif isinstance(stop, list):
        generation_config["stopSequences"] = [str(item) for item in stop if item]
    if generation_config:
        request_body["generationConfig"] = generation_config

    tools = _openai_tools_to_gemini(payload.get("tools"))
    if tools:
        request_body["tools"] = tools
    tool_config = _openai_tool_choice_to_gemini(payload.get("tool_choice"))
    if tool_config:
        request_body["toolConfig"] = tool_config

    return request_body


def _map_gemini_finish_reason(reason: str, has_tool_calls: bool) -> str:
    if has_tool_calls:
        return "tool_calls"
    normalized = (reason or "").upper()
    if normalized in {"STOP", ""}:
        return "stop"
    if normalized == "MAX_TOKENS":
        return "length"
    if normalized in {"SAFETY", "RECITATION", "PROHIBITED_CONTENT", "BLOCKLIST"}:
        return "content_filter"
    return "stop"


def _gemini_usage_to_openai(payload: dict) -> dict:
    usage = payload.get("usageMetadata") if isinstance(payload.get("usageMetadata"), dict) else {}
    prompt_tokens = usage.get("promptTokenCount", 0) or 0
    completion_tokens = usage.get("candidatesTokenCount", 0) or 0
    total_tokens = usage.get("totalTokenCount") or (prompt_tokens + completion_tokens)
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
    }


def _gemini_response_to_openai(payload: dict, model: str) -> dict:
    choices: list[dict] = []
    candidates = payload.get("candidates") if isinstance(payload.get("candidates"), list) else []
    for index, candidate in enumerate(candidates):
        content = candidate.get("content") if isinstance(candidate, dict) else {}
        parts = content.get("parts") if isinstance(content, dict) and isinstance(content.get("parts"), list) else []
        text_chunks: list[str] = []
        tool_calls: list[dict] = []
        for part in parts:
            if not isinstance(part, dict):
                continue
            if isinstance(part.get("text"), str):
                text_chunks.append(part["text"])
            function_call = part.get("functionCall")
            if isinstance(function_call, dict):
                name = str(function_call.get("name", "") or "")
                args = function_call.get("args")
                tool_calls.append({
                    "id": f"call_{uuid.uuid4().hex[:24]}",
                    "type": "function",
                    "function": {
                        "name": name,
                        "arguments": json.dumps(args if isinstance(args, dict) else {}, ensure_ascii=False),
                    },
                })
        message: dict[str, Any] = {
            "role": "assistant",
            "content": "".join(text_chunks) if text_chunks else (None if tool_calls else ""),
        }
        if tool_calls:
            message["tool_calls"] = tool_calls
        choices.append({
            "index": index,
            "message": message,
            "finish_reason": _map_gemini_finish_reason(
                str(candidate.get("finishReason", "") if isinstance(candidate, dict) else ""),
                bool(tool_calls),
            ),
        })

    if not choices:
        choices.append({
            "index": 0,
            "message": {"role": "assistant", "content": ""},
            "finish_reason": "stop",
        })

    return {
        "id": f"chatcmpl-gemini-{uuid.uuid4().hex}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": choices,
        "usage": _gemini_usage_to_openai(payload),
    }


def _gemini_models_to_openai(payload: dict) -> dict:
    data: list[dict] = []
    models = payload.get("models") if isinstance(payload.get("models"), list) else []
    for item in models:
        if not isinstance(item, dict):
            continue
        methods = item.get("supportedGenerationMethods")
        if isinstance(methods, list) and "generateContent" not in methods:
            continue
        raw_name = str(item.get("name", "") or "").strip()
        model_id = raw_name.removeprefix("models/")
        if not model_id:
            continue
        data.append({
            "id": model_id,
            "object": "model",
            "created": 0,
            "owned_by": "google",
        })
    return {"object": "list", "data": data}


def _gemini_error_from_response(resp: httpx.Response) -> dict:
    message = resp.text[:512] if resp.text else f"Gemini upstream HTTP {resp.status_code}"
    code = None
    try:
        payload = resp.json()
        err = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(err, dict):
            message = str(err.get("message") or message)
            code = err.get("status") or err.get("code")
    except ValueError:
        pass
    return {
        "error": {
            "message": message,
            "type": "google_gemini_error",
            "code": code,
        }
    }


def _is_codex_path(path: str, *candidates: str) -> bool:
    normalized = path.strip("/")
    return normalized in candidates


async def _handle_codex_proxy(
    request: Request,
    path: str,
    ctx: "_RequestContext",
    *,
    api_key: str | None,
) -> JSONResponse | StreamingResponse | Response:
    normalized_path = path.strip("/")

    if request.method == "GET" and _is_codex_path(normalized_path, "v1/models", "models"):
        models = list_codex_models()
        return JSONResponse(status_code=200, content={"object": "list", "data": models})

    if request.method != "POST" or not _is_codex_path(normalized_path, "v1/chat/completions", "chat/completions"):
        return JSONResponse(
            status_code=404,
            content={"error": f"Codex 暂不支持路径 /{normalized_path or path}"},
        )

    start = time.monotonic()
    raw_body = await request.body()
    try:
        payload = json.loads(raw_body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        await _record_usage(
            ctx,
            usage={},
            status_code=400,
            latency_ms=int((time.monotonic() - start) * 1000),
            error_message="请求体不是合法 JSON",
        )
        return JSONResponse(status_code=400, content={"error": "请求体不是合法 JSON"})

    messages = payload.get("messages")
    if not isinstance(messages, list) or not messages:
        await _record_usage(
            ctx,
            usage={},
            status_code=400,
            latency_ms=int((time.monotonic() - start) * 1000),
            error_message="Codex 请求缺少 messages",
        )
        return JSONResponse(status_code=400, content={"error": "Codex 请求缺少 messages"})

    request_model = payload.get("model")
    is_stream = bool(payload.get("stream"))

    try:
        result = await run_codex_chat_completion(
            messages=messages,
            model=request_model if isinstance(request_model, str) else None,
            api_key=api_key,
        )
    except CodexExecutionError as exc:
        latency_ms = int((time.monotonic() - start) * 1000)
        error_message = str(exc)
        logger.error("Codex request failed: %s", error_message)
        await _record_usage(
            ctx,
            usage={},
            status_code=503,
            latency_ms=latency_ms,
            error_message=error_message[:512],
        )
        return JSONResponse(status_code=503, content={"error": error_message})

    latency_ms = int((time.monotonic() - start) * 1000)
    usage = {
        "prompt_tokens": result.prompt_tokens,
        "completion_tokens": result.completion_tokens,
        "total_tokens": result.total_tokens,
        "model": request_model if isinstance(request_model, str) and request_model else result.model,
    }

    if is_stream:
        events = build_chat_completion_stream_events(
            result=result,
            request_model=request_model if isinstance(request_model, str) else None,
        )

        async def stream_generator():
            try:
                for event in events:
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                yield "data: [DONE]\n\n"
            finally:
                response_meta = json.dumps(usage, ensure_ascii=False)
                await _record_usage(
                    ctx,
                    usage=usage,
                    status_code=200,
                    latency_ms=latency_ms,
                    response_body=response_meta,
                )

        return StreamingResponse(
            stream_generator(),
            status_code=200,
            headers={
                "cache-control": "no-transform",
                "x-accel-buffering": "no",
            },
            media_type="text/event-stream",
        )

    response_data = build_chat_completion_response(
        result=result,
        request_model=request_model if isinstance(request_model, str) else None,
    )
    response_meta = _strip_content_from_response(json.dumps(response_data, ensure_ascii=False).encode("utf-8"))
    await _record_usage(
        ctx,
        usage=usage,
        status_code=200,
        latency_ms=latency_ms,
        response_body=response_meta,
    )
    return JSONResponse(status_code=200, content=response_data)


async def _handle_gemini_proxy(
    request: Request,
    path: str,
    ctx: "_RequestContext",
    *,
    client: httpx.AsyncClient,
    base_url: str | None,
    api_key: str | None,
) -> JSONResponse | Response:
    normalized_path = path.strip("/")

    if not api_key:
        return JSONResponse(
            status_code=400,
            content={"error": {"message": "Gemini API Key 缺失", "type": "invalid_request_error"}},
        )

    if request.method == "GET" and _is_codex_path(normalized_path, "v1/models", "models"):
        try:
            resp = await client.get(_build_gemini_target_url(base_url, api_key, "models"), timeout=30)
        except httpx.RequestError as e:
            return JSONResponse(status_code=502, content={"error": {"message": f"上游请求失败: {e}"}})
        if resp.status_code >= 400:
            return JSONResponse(status_code=resp.status_code, content=_gemini_error_from_response(resp))
        try:
            return JSONResponse(status_code=200, content=_gemini_models_to_openai(resp.json()))
        except ValueError:
            return JSONResponse(
                status_code=502,
                content={"error": {"message": "Gemini models 响应不是合法 JSON", "type": "upstream_error"}},
            )

    if request.method != "POST" or not _is_codex_path(
        normalized_path,
        "v1/chat/completions",
        "chat/completions",
    ):
        return JSONResponse(
            status_code=404,
            content={"error": {"message": f"Gemini 暂不支持路径 /{normalized_path or path}"}},
        )

    start = time.monotonic()
    raw_body = await request.body()
    try:
        payload = json.loads(raw_body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        latency_ms = int((time.monotonic() - start) * 1000)
        await _record_usage(
            ctx,
            usage={},
            status_code=400,
            latency_ms=latency_ms,
            error_message="请求体不是合法 JSON",
        )
        return JSONResponse(
            status_code=400,
            content={"error": {"message": "请求体不是合法 JSON", "type": "invalid_request_error"}},
        )

    if payload.get("stream") is True:
        latency_ms = int((time.monotonic() - start) * 1000)
        await _record_usage(
            ctx,
            usage={},
            status_code=400,
            latency_ms=latency_ms,
            error_message="Gemini proxy 暂不支持 stream=true",
        )
        return JSONResponse(
            status_code=400,
            content={"error": {"message": "Gemini proxy 暂不支持 stream=true", "type": "invalid_request_error"}},
        )

    model = payload.get("model")
    if not isinstance(model, str) or not model.strip():
        latency_ms = int((time.monotonic() - start) * 1000)
        await _record_usage(
            ctx,
            usage={},
            status_code=400,
            latency_ms=latency_ms,
            error_message="Gemini 请求缺少 model",
        )
        return JSONResponse(
            status_code=400,
            content={"error": {"message": "Gemini 请求缺少 model", "type": "invalid_request_error"}},
        )
    model = model.strip()

    try:
        req_body = _openai_chat_to_gemini_request(payload)
    except ValueError as e:
        latency_ms = int((time.monotonic() - start) * 1000)
        error_message = str(e)
        await _record_usage(
            ctx,
            usage={},
            status_code=400,
            latency_ms=latency_ms,
            error_message=error_message,
        )
        return JSONResponse(
            status_code=400,
            content={"error": {"message": error_message, "type": "invalid_request_error"}},
        )

    target_url = _build_gemini_target_url(base_url, api_key, f"models/{model}:generateContent")
    try:
        resp = await client.post(target_url, json=req_body, headers={}, timeout=300)
    except httpx.RequestError as e:
        latency_ms = int((time.monotonic() - start) * 1000)
        error_message = f"上游请求失败: {e}"
        await _record_usage(
            ctx,
            usage={},
            status_code=502,
            latency_ms=latency_ms,
            error_message=error_message[:512],
        )
        return JSONResponse(status_code=502, content={"error": {"message": error_message, "type": "upstream_error"}})

    latency_ms = int((time.monotonic() - start) * 1000)
    if resp.status_code >= 400:
        error_payload = _gemini_error_from_response(resp)
        error_message = str(error_payload.get("error", {}).get("message", ""))[:512]
        await _record_usage(
            ctx,
            usage={},
            status_code=resp.status_code,
            latency_ms=latency_ms,
            error_message=error_message,
            response_body=_strip_content_from_response(resp.content),
        )
        return JSONResponse(status_code=resp.status_code, content=error_payload)

    try:
        response_data = _gemini_response_to_openai(resp.json(), model)
    except ValueError:
        await _record_usage(
            ctx,
            usage={},
            status_code=502,
            latency_ms=latency_ms,
            error_message="Gemini 响应不是合法 JSON",
        )
        return JSONResponse(
            status_code=502,
            content={"error": {"message": "Gemini 响应不是合法 JSON", "type": "upstream_error"}},
        )

    response_body = json.dumps(response_data, ensure_ascii=False).encode("utf-8")
    usage = _parse_usage_from_response(response_body)
    await _record_usage(
        ctx,
        usage=usage,
        status_code=200,
        latency_ms=latency_ms,
        response_body=_strip_content_from_response(response_body),
    )
    return JSONResponse(status_code=200, content=response_data)


@router.post("/internal/test-connection")
async def internal_test_connection(request: Request):
    """Test upstream provider connectivity using the same URL construction as real traffic."""
    body = await request.json()
    provider: str = body.get("provider", "")
    base_url: str | None = body.get("base_url")
    api_key: str = body.get("api_key", "")
    api_type: str = body.get("api_type") or "openai-completions"
    model: str = body.get("model", "")
    skip_ssl_verify: bool = body.get("skip_ssl_verify", False)

    if not provider or not api_key or not model:
        return JSONResponse(status_code=400, content={
            "ok": False, "message": "provider, api_key, model 为必填",
        })

    t0 = time.monotonic()
    try:
        if api_type == "google-generative-ai":
            target_url = _build_gemini_target_url(base_url, api_key, f"models/{model}:generateContent")
            req_body = {
                "contents": [{"parts": [{"text": "hi"}]}],
                "generationConfig": {"maxOutputTokens": 1},
            }
            req_headers: dict = {}
        elif api_type == "anthropic-messages":
            path = "v1/messages"
            target_url = _build_target_url(provider, path, base_url, api_key)
            req_body = {"model": model, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 1}
            req_headers = _build_auth_headers(provider, api_key, {}, api_type=api_type)
        else:
            path = "v1/chat/completions"
            target_url = _build_target_url(provider, path, base_url, api_key)
            req_body = {"model": model, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 1}
            req_headers = _build_auth_headers(provider, api_key, {}, api_type=api_type)

        client = _get_http_client(skip_ssl_verify)
        resp = await client.post(target_url, json=req_body, headers=req_headers, timeout=30)
        resp.raise_for_status()

        latency_ms = int((time.monotonic() - t0) * 1000)
        return JSONResponse(content={
            "ok": True, "message": "连接成功", "model": model, "latency_ms": latency_ms,
        })

    except httpx.HTTPStatusError as e:
        latency_ms = int((time.monotonic() - t0) * 1000)
        status = e.response.status_code
        resp_text = e.response.text[:300] if e.response.text else ""
        if status in (401, 403):
            msg = f"认证失败 (HTTP {status})，请检查 API Key 是否有效"
        elif status == 404:
            msg = "端点不存在 (HTTP 404)，请检查 Base URL 是否正确"
        else:
            msg = f"HTTP {status}"
        return JSONResponse(content={
            "ok": False, "message": msg, "model": model, "latency_ms": latency_ms,
            "error_detail": f"URL: {e.request.url} | HTTP {status} | {resp_text}",
        })
    except Exception as e:
        latency_ms = int((time.monotonic() - t0) * 1000)
        return JSONResponse(content={
            "ok": False, "message": f"连接失败: {type(e).__name__}",
            "model": model, "latency_ms": latency_ms,
            "error_detail": str(e)[:300],
        })


def _is_platform_token(token: str) -> bool:
    """判断是否平台主体 token。

    ``PLATFORM_API_KEY`` 未配置时恒为 False —— 空 key 绝不能放行任何请求。
    用 ``compare_digest`` 避免按字节比较泄漏前缀信息。
    """
    configured = settings.PLATFORM_API_KEY
    if not configured:
        return False
    return hmac.compare_digest(token, configured)


async def _handle_platform_request(
    provider: str, path: str, request: Request,
) -> Response:
    """平台自身的推理请求 —— 凭证取全局 SystemLlmKey。

    移除多租户后不再有组织概念，平台 key 直接查全局唯一的 system_llm_keys。
    """
    async with get_session() as db:
        sys_key = (await db.execute(
            select(SystemLlmKey).where(
                SystemLlmKey.provider == provider,
                SystemLlmKey.is_active.is_(True),
                not_deleted(SystemLlmKey),
            ).order_by(SystemLlmKey.created_at).limit(1)
        )).scalar_one_or_none()
        if sys_key is None:
            return JSONResponse(status_code=404, content={
                "error": f"系统未配置 {provider} 的 Working Plan Key，请联系管理员",
            })

        ok, msg = await _check_quota(sys_key.id, sys_key.system_token_limit, db)
        if not ok:
            return JSONResponse(status_code=429, content={"error": msg})

        system_key_id = sys_key.id
        cred = _Cred(
            real_key=sys_key.api_key,
            base_url=sys_key.base_url,
            api_type=sys_key.api_type,
            skip_ssl_verify=sys_key.skip_ssl_verify,
        )

    return await _forward(
        request, provider, path,
        principal=_Principal(user_id=None, instance_id=None),
        key_source="org",
        system_key_id=system_key_id,
        cred=cred,
    )


#: 轮换后旧 token 仍被接受的时长。必须与 backend 的
#: ``services/instance_gateway_token.ROTATION_GRACE`` 一致 —— 两边对不上的话，
#: 要么旧 token 提前失效（正在跑的一轮 401），要么多活一段时间。
ROTATION_GRACE_SECONDS = 15 * 60


async def _resolve_instance(db, proxy_token: str):
    """按 token 找实例。三条路依次试：当前 token、宽限期内的旧 token、控制台 token。

    旧 token 那一条是给轮换用的：新 token 写进实例配置后引擎要重启进程才读得到，
    这中间在途的请求还拿着旧的。窗口由 ``wp_api_key_rotated_at`` 算，过期即失效，
    不需要另跑清理。

    **按哈希列查**（P1-E-5）：库里不再存明文。明文列的等值匹配作为回落留着，
    覆盖「网关已经上新版、后端那次迁移还没跑」的那一段。
    """
    token_hash = hashlib.sha256(proxy_token.encode("utf-8")).hexdigest()
    instance = (await db.execute(
        select(Instance).where(
            or_(
                Instance.wp_api_key_hash == token_hash,
                Instance.wp_api_key == proxy_token,
            ),
            Instance.deleted_at.is_(None),
        )
    )).scalar_one_or_none()
    if instance is not None:
        return instance

    cutoff = datetime.now(timezone.utc) - timedelta(seconds=ROTATION_GRACE_SECONDS)
    instance = (await db.execute(
        select(Instance).where(
            or_(
                Instance.wp_api_key_previous_hash == token_hash,
                Instance.wp_api_key_previous == proxy_token,
            ),
            Instance.wp_api_key_rotated_at.is_not(None),
            Instance.wp_api_key_rotated_at >= cutoff,
            Instance.deleted_at.is_(None),
        )
    )).scalar_one_or_none()
    if instance is not None:
        logger.info(
            "instance %s 用的是轮换宽限期内的旧 token", instance.id,
        )
        return instance

    return (await db.execute(
        select(Instance).where(
            Instance.proxy_token == proxy_token,
            Instance.deleted_at.is_(None),
        )
    )).scalar_one_or_none()


@router.api_route(
    "/{provider}/{path:path}",
    methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"],
)
async def llm_proxy(provider: str, path: str, request: Request):
    proxy_token = _extract_proxy_token(request)
    if not proxy_token:
        return JSONResponse(status_code=401, content={"error": "Missing proxy token"})

    if _is_platform_token(proxy_token):
        return await _handle_platform_request(provider, path, request)

    async with get_session() as db:
        instance = await _resolve_instance(db, proxy_token)
        if instance is None:
            return JSONResponse(status_code=401, content={"error": "Invalid proxy token"})

        ipc_result = await db.execute(
            select(InstanceProviderConfig).where(
                InstanceProviderConfig.instance_id == instance.id,
                InstanceProviderConfig.provider == provider,
                not_deleted(InstanceProviderConfig),
            )
        )
        ipc = ipc_result.scalar_one_or_none()

        if ipc is None:
            fallback_result = await db.execute(
                select(UserLlmConfig).where(
                    UserLlmConfig.user_id == instance.created_by,
                    UserLlmConfig.provider == provider,
                    not_deleted(UserLlmConfig),
                )
            )
            fallback_config = fallback_result.scalar_one_or_none()
            key_source = fallback_config.key_source if fallback_config else "org"
        else:
            key_source = ipc.key_source

        is_org_key = key_source == "org"
        real_key: str | None = None
        base_url: str | None = None
        api_type: str | None = None
        system_key_id: str | None = None
        skip_ssl_verify: bool = False

        if is_org_key:
            key_result = await db.execute(
                select(SystemLlmKey).where(
                    SystemLlmKey.provider == provider,
                    SystemLlmKey.is_active.is_(True),
                    not_deleted(SystemLlmKey),
                ).order_by(SystemLlmKey.created_at).limit(1)
            )
            sys_key = key_result.scalar_one_or_none()
            if sys_key is None:
                return JSONResponse(status_code=404, content={
                    "error": f"系统未配置 {provider} 的 Working Plan Key，请联系管理员"
                })
            real_key = sys_key.api_key
            base_url = sys_key.base_url
            api_type = sys_key.api_type
            system_key_id = sys_key.id
            skip_ssl_verify = sys_key.skip_ssl_verify

            ok, msg = await _check_quota(sys_key.id, sys_key.system_token_limit, db)
            if not ok:
                return JSONResponse(status_code=429, content={"error": msg})
        else:
            key_result = await db.execute(
                select(UserLlmKey).where(
                    UserLlmKey.user_id == instance.created_by,
                    UserLlmKey.provider == provider,
                    not_deleted(UserLlmKey),
                )
            )
            user_key = key_result.scalar_one_or_none()
            if user_key is None:
                return JSONResponse(status_code=404, content={
                    "error": f"未找到 {provider} 的个人 Key"
                })
            real_key = user_key.api_key
            # 实例可在 InstanceProviderConfig 上覆写 base_url / api_type，
            # 优先采用，回退到个人 Key 自身的配置。
            base_url = (ipc.base_url if ipc and ipc.base_url else user_key.base_url)
            api_type = (ipc.api_type if ipc and ipc.api_type else user_key.api_type)
            skip_ssl_verify = user_key.skip_ssl_verify

    return await _forward(
        request, provider, path,
        principal=_Principal(
            user_id=instance.created_by,
            instance_id=instance.id,
        ),
        key_source=key_source,
        system_key_id=system_key_id,
        cred=_Cred(
            real_key=real_key,
            base_url=base_url,
            api_type=api_type,
            skip_ssl_verify=skip_ssl_verify,
        ),
    )


class _Principal(NamedTuple):
    """请求主体。平台自身发起时 ``user_id`` / ``instance_id`` 为 None。"""

    user_id: str | None
    instance_id: str | None


class _Cred(NamedTuple):
    """解析出的上游凭证与连接参数。"""

    real_key: str
    base_url: str | None
    api_type: str | None
    skip_ssl_verify: bool


async def _forward(
    request: Request,
    provider: str,
    path: str,
    *,
    principal: _Principal,
    key_source: str,
    system_key_id: str | None,
    cred: _Cred,
) -> Response:
    """凭证已解析后的统一转发路径。调用前 DB 会话应已关闭 —— 流式响应可能
    持续数分钟，不能占着连接。"""
    real_key = cred.real_key
    base_url = cred.base_url
    api_type = cred.api_type

    raw_body = await request.body()
    body = _maybe_inject_stream_options(raw_body, provider, api_type)

    is_stream = False
    try:
        req_data = json.loads(body)
        is_stream = req_data.get("stream", False)
    except (json.JSONDecodeError, UnicodeDecodeError):
        pass

    ctx = _RequestContext(
        user_id=principal.user_id,
        instance_id=principal.instance_id,
        provider=provider,
        key_source=key_source,
        system_key_id=system_key_id,
        request_path=f"/{path}",
        is_stream=is_stream,
        raw_body=raw_body,
        session_key=_header_value(request, SESSION_KEY_HEADER, 64),
        engine_trace_id=_header_value(request, ENGINE_TRACE_ID_HEADER, 64),
    )

    if provider == CODEX_PROVIDER:
        if key_source != "personal":
            return JSONResponse(status_code=400, content={"error": "Codex 仅支持个人配置"})
        return await _handle_codex_proxy(request, path, ctx, api_key=real_key)

    client = _get_http_client(skip_ssl_verify=cred.skip_ssl_verify)

    if provider == "gemini" or api_type == "google-generative-ai":
        return await _handle_gemini_proxy(
            request,
            path,
            ctx,
            client=client,
            base_url=base_url,
            api_key=real_key,
        )

    target_url = _build_target_url(provider, path, base_url, real_key)
    req_headers = _build_auth_headers(provider, real_key, dict(request.headers), api_type=api_type)

    if is_stream:
        return await _handle_stream(client, request.method, target_url, req_headers, body, ctx)
    else:
        return await _handle_non_stream(client, request.method, target_url, req_headers, body, ctx)


class _RequestContext:
    """一次代理请求的计量上下文。

    主体可以是一个 AI 员工实例，也可以是平台自身（``instance_id`` / ``user_id``
    皆为 None），所以这里存的是散列字段而不是 Instance 对象。
    """

    __slots__ = ("user_id", "instance_id", "provider", "key_source",
                 "system_key_id", "request_path", "is_stream", "raw_body",
                 "session_key", "engine_trace_id")

    def __init__(self, *, user_id: str | None,
                 instance_id: str | None, provider: str, key_source: str,
                 system_key_id: str | None, request_path: str, is_stream: bool,
                 raw_body: bytes, session_key: str | None = None,
                 engine_trace_id: str | None = None):
        self.user_id = user_id
        self.instance_id = instance_id
        self.provider = provider
        self.key_source = key_source
        self.system_key_id = system_key_id
        self.request_path = request_path
        self.is_stream = is_stream
        self.raw_body = raw_body
        # 审计用的会话归属。引擎不带这两个头时为空 —— 平台自身的推理本来就没有会话，
        # 改不动的引擎则是不支持，两者在审计页要分开说明。
        self.session_key = session_key
        self.engine_trace_id = engine_trace_id


async def _handle_non_stream(
    client: httpx.AsyncClient,
    method: str, url: str, headers: dict, body: bytes,
    ctx: _RequestContext,
) -> JSONResponse:
    start = time.monotonic()
    try:
        resp = await client.request(method, url, headers=headers, content=body)
    except httpx.RequestError as e:
        latency_ms = int((time.monotonic() - start) * 1000)
        logger.error("LLM proxy request failed: %s", e)
        await _record_usage(ctx, usage={}, status_code=502, latency_ms=latency_ms,
                            error_message=str(e)[:512])
        return JSONResponse(status_code=502, content={"error": f"上游请求失败: {e}"})

    latency_ms = int((time.monotonic() - start) * 1000)
    resp_body = resp.content

    usage = _parse_usage_from_response(resp_body) if resp.status_code < 400 else {}
    response_meta = _strip_content_from_response(resp_body)
    error_msg = None
    if resp.status_code >= 400:
        try:
            err_data = json.loads(resp_body)
            error_msg = str(err_data.get("error", ""))[:512]
        except (json.JSONDecodeError, UnicodeDecodeError):
            error_msg = resp_body[:512].decode("utf-8", errors="replace") if resp_body else None

    await _record_usage(ctx, usage=usage, status_code=resp.status_code,
                        latency_ms=latency_ms, error_message=error_msg,
                        response_body=response_meta)

    resp_headers = {}
    for k, v in resp.headers.items():
        if k.lower() not in ("content-encoding", "content-length", "transfer-encoding"):
            resp_headers[k] = v

    if resp_body:
        try:
            parsed = json.loads(resp_body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return Response(
                status_code=resp.status_code,
                content=resp_body,
                headers=resp_headers,
                media_type=resp.headers.get("content-type", "application/json"),
            )
    else:
        parsed = None

    return JSONResponse(
        status_code=resp.status_code,
        content=parsed,
        headers=resp_headers,
    )


def _extract_sse_error(line: str) -> str | None:
    """Parse an SSE data line for error content (OpenAI-compatible format)."""
    stripped = line.strip()
    if not stripped.startswith("data: ") or stripped == "data: [DONE]":
        return None
    try:
        obj = json.loads(stripped[6:])
    except (json.JSONDecodeError, TypeError):
        return None
    if isinstance(obj.get("error"), dict):
        err = obj["error"]
        return f"{err.get('type', 'error')}: {err.get('message', str(err))}"[:512]
    if isinstance(obj.get("error"), str):
        return obj["error"][:512]
    for choice in obj.get("choices") or []:
        reason = choice.get("finish_reason")
        if reason and reason not in ("stop", "length", "tool_calls", "function_call"):
            return f"finish_reason={reason}"
    return None


async def _handle_stream(
    client: httpx.AsyncClient,
    method: str, url: str, headers: dict, body: bytes,
    ctx: _RequestContext,
) -> StreamingResponse:
    start = time.monotonic()
    try:
        req = client.build_request(method, url, headers=headers, content=body)
        resp = await client.send(req, stream=True)
    except httpx.RequestError as e:
        latency_ms = int((time.monotonic() - start) * 1000)
        logger.error("LLM proxy stream request failed: %s", e)
        await _record_usage(ctx, usage={}, status_code=502, latency_ms=latency_ms,
                            error_message=str(e)[:512])
        return JSONResponse(status_code=502, content={"error": f"上游请求失败: {e}"})

    usage_data: dict = {}

    async def stream_generator():
        nonlocal usage_data
        seen_done = False
        stream_error: str | None = None
        # 审计要留响应原文，而流式响应是逐行 yield 出去就没了的 —— 想事后看见，
        # 只能在转发的同时抄一份。抄到上限就停手：这里是热路径，长回答不能把
        # 内存吃光，截断的事实由 body_truncated 记着。
        capture_limit = settings.LLM_TRACE_BODY_MAX_CHARS if settings.LLM_TRACE_BODY else 0
        captured: list[str] = []
        captured_chars = 0
        try:
            async for line in resp.aiter_lines():
                parsed = _parse_usage_from_sse_chunk(line)
                if parsed:
                    usage_data = _merge_usage(usage_data, parsed)
                if not stream_error:
                    stream_error = _extract_sse_error(line)
                if line.strip() == "data: [DONE]":
                    seen_done = True
                if captured_chars < capture_limit:
                    captured.append(line)
                    captured_chars += len(line) + 1
                yield line + "\n"
            if not seen_done:
                yield "data: [DONE]\n\n"
        except Exception as e:
            stream_error = stream_error or f"stream interrupted: {e}"
            raise
        finally:
            await resp.aclose()
            latency_ms = int((time.monotonic() - start) * 1000)
            if stream_error:
                logger.warning("SSE stream error from %s: %s", ctx.provider, stream_error[:512])
            if captured:
                response_meta = "\n".join(captured)
            else:
                response_meta = json.dumps(usage_data, ensure_ascii=False) if usage_data else None
            await _record_usage(ctx, usage=usage_data, status_code=resp.status_code,
                                latency_ms=latency_ms,
                                error_message=stream_error[:512] if stream_error else None,
                                response_body=response_meta)

    resp_headers = {}
    for k, v in resp.headers.items():
        if k.lower() not in ("content-encoding", "content-length", "transfer-encoding"):
            resp_headers[k] = v

    resp_headers["cache-control"] = "no-transform"
    resp_headers["x-accel-buffering"] = "no"

    return StreamingResponse(
        stream_generator(),
        status_code=resp.status_code,
        headers=resp_headers,
        media_type=resp.headers.get("content-type", "text/event-stream"),
    )


async def _record_usage(
    ctx: _RequestContext,
    *,
    usage: dict,
    status_code: int | None = None,
    latency_ms: int | None = None,
    error_message: str | None = None,
    response_body: str | None = None,
):
    try:
        prompt_tokens = _int(usage.get("prompt_tokens"))
        completion_tokens = _int(usage.get("completion_tokens"))
        # 上游不给 total 的自己补：Anthropic Messages 的 usage 里就没有这个字段，
        # 而系统额度检查（``_check_quota``）是按 total_tokens 求和的 —— 不补的话，
        # 走这类 provider 的开销在额度上等于免费。
        total_tokens = _int(usage.get("total_tokens")) or (prompt_tokens + completion_tokens)

        raw_request: str | None = None
        if settings.LLM_LOG_CONTENT or settings.LLM_TRACE_BODY:
            try:
                raw_request = ctx.raw_body.decode("utf-8")
            except UnicodeDecodeError:
                pass

        if settings.LLM_TRACE_BODY:
            request_body, request_sha, req_truncated = _prepare_trace_body(raw_request)
            response_body, response_sha, resp_truncated = _prepare_trace_body(response_body)
            body_truncated = req_truncated or resp_truncated
        else:
            # 旧开关的语义原样保留：只存请求体、不脱敏、不截断、不记指纹。
            request_body = raw_request if settings.LLM_LOG_CONTENT else None
            request_sha = response_sha = None
            body_truncated = False

        # 用量日志是非关键路径，不应因连接池满而阻塞请求释放。
        # pool_timeout=10 已在 engine 层设置，这里再套一层容错确保不会
        # 因记录用量失败而影响主流程。
        async with get_session() as db:
            log = LlmUsageLog(
                system_llm_key_id=ctx.system_key_id,
                user_id=ctx.user_id,
                instance_id=ctx.instance_id,
                provider=ctx.provider,
                model=usage.get("model"),
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                key_source=ctx.key_source,
                request_path=ctx.request_path,
                is_stream=ctx.is_stream,
                status_code=status_code,
                latency_ms=latency_ms,
                error_message=error_message,
                request_body=request_body,
                response_body=response_body,
                session_key=ctx.session_key,
                engine_trace_id=ctx.engine_trace_id,
                request_body_sha256=request_sha,
                response_body_sha256=response_sha,
                body_truncated=body_truncated,
            )
            db.add(log)
            await db.commit()
    except Exception:
        logger.warning("Failed to record LLM usage", exc_info=True)
