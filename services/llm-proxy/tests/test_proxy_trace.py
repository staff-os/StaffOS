"""审计追踪：会话归属、原文脱敏与截断。

守两条容易悄悄失效的线：

1. 脱敏正则一旦写宽，``input_tokens`` / ``max_tokens`` 这类计数字段会被当成
   凭证抹掉 —— 而它们正是审计要读的数；写窄了则 ``api_key`` 原样落库。
   ``token(?!s)`` 就是踩在这两者中间的那一脚。
2. ``LLM_TRACE_BODY`` 关掉时必须退回原来的行为（响应内容剥离、不记指纹），
   否则「关掉开关」这件事本身没法验证。
"""

import json
import os
import sys
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://x:x@localhost:5432/x")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import proxy
from app.config import settings


class _FakeRequest:
    """只提供 headers 的替身 —— 被测的两个函数不碰别的。"""

    def __init__(self, headers: dict[str, str]):
        self.headers = headers


def test_redact_keeps_token_counts_but_hides_credentials() -> None:
    body = json.dumps({
        "api_key": "sk-must-not-survive",
        "authorization": "Bearer secret-value",
        "max_tokens": 4096,
        "usage": {"input_tokens": 1200, "output_tokens": 450},
    })

    redacted = proxy._redact_sensitive(body)

    assert "sk-must-not-survive" not in redacted
    assert "secret-value" not in redacted
    # 计数字段原样保留，键名也留着，排查时能看出这里本来有个凭证。
    assert '"max_tokens": 4096' in redacted
    assert '"input_tokens": 1200' in redacted
    assert '"api_key": "[REDACTED]"' in redacted


def test_prepare_trace_body_truncates_and_fingerprints(monkeypatch) -> None:
    monkeypatch.setattr(settings, "LLM_TRACE_BODY", True)
    monkeypatch.setattr(settings, "LLM_TRACE_BODY_MAX_CHARS", 32)
    text = "x" * 100

    body, digest, truncated = proxy._prepare_trace_body(text)

    assert len(body) == 32
    assert truncated is True
    # 指纹要代表完整那一份，不是截断后的片段 —— 否则事后没法核对存的是哪一版。
    assert digest == proxy.hashlib.sha256(text.encode()).hexdigest()


def test_prepare_trace_body_disabled_returns_nothing(monkeypatch) -> None:
    monkeypatch.setattr(settings, "LLM_TRACE_BODY", False)

    assert proxy._prepare_trace_body("anything") == (None, None, False)


def test_strip_content_respects_trace_switch(monkeypatch) -> None:
    payload = json.dumps({
        "choices": [{"message": {"content": "模型说了这句话"}}],
    }).encode()

    monkeypatch.setattr(settings, "LLM_TRACE_BODY", True)
    assert "模型说了这句话" in proxy._strip_content_from_response(payload)

    monkeypatch.setattr(settings, "LLM_TRACE_BODY", False)
    assert "模型说了这句话" not in proxy._strip_content_from_response(payload)


def test_session_headers_are_read_and_clamped() -> None:
    request = _FakeRequest({
        proxy.SESSION_KEY_HEADER: "  dispatch-sess-0001  ",
        proxy.ENGINE_TRACE_ID_HEADER: "t" * 200,
    })

    assert proxy._header_value(request, proxy.SESSION_KEY_HEADER, 64) == "dispatch-sess-0001"
    # 头是引擎给的，超长要按列宽截断而不是让 insert 炸掉。
    assert len(proxy._header_value(request, proxy.ENGINE_TRACE_ID_HEADER, 64)) == 64


def test_missing_session_header_is_none() -> None:
    """平台自身的推理没有会话，改不动的引擎也不带 —— 都不能让记账失败。"""
    request = _FakeRequest({})

    assert proxy._header_value(request, proxy.SESSION_KEY_HEADER, 64) is None
