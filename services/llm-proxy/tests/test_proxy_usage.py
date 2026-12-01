"""SSE 用量解析：Anthropic Messages 与 OpenAI 兼容两种形状都要记全。

回归的是一个静默失效：``anthropic-messages``（Claude CLI 系的引擎全走它）的流式
请求，老写法 prompt / completion / total 三项全记 0 —— 只认顶层 ``usage``，而
Anthropic 把输入侧藏在 ``message_start`` 的 ``message`` 里；后一帧又会直接覆盖
前一帧。记不上的直接后果是系统额度检查和轮内预算门禁对这类 provider 形同虚设。
"""

import json
import os
import sys
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://x:x@localhost:5432/x")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import proxy


def _sse(obj: dict) -> str:
    return "data: " + json.dumps(obj)


# Anthropic Messages 一次流式回复的用量帧（其余帧不带 usage，略）。
ANTHROPIC_MESSAGE_START = _sse({
    "type": "message_start",
    "message": {
        "id": "msg_1",
        "model": "claude-opus-5",
        "usage": {
            "input_tokens": 1200,
            "cache_read_input_tokens": 8000,
            "cache_creation_input_tokens": 300,
            "output_tokens": 1,
        },
    },
})
ANTHROPIC_MESSAGE_DELTA = _sse({
    "type": "message_delta",
    "delta": {"stop_reason": "end_turn"},
    "usage": {"output_tokens": 450},
})


def _accumulate(lines: list[str]) -> dict:
    """照 ``_handle_stream`` 的做法把片段并起来。"""
    usage: dict = {}
    for line in lines:
        parsed = proxy._parse_usage_from_sse_chunk(line)
        if parsed:
            usage = proxy._merge_usage(usage, parsed)
    return usage


def test_anthropic_stream_records_both_halves() -> None:
    usage = _accumulate([ANTHROPIC_MESSAGE_START, ANTHROPIC_MESSAGE_DELTA])

    assert usage["prompt_tokens"] == 1200
    assert usage["completion_tokens"] == 450
    assert usage["model"] == "claude-opus-5"


def test_anthropic_later_frame_does_not_wipe_the_earlier_one() -> None:
    """message_delta 只带输出侧，覆盖式赋值会把输入侧抹成 0。"""
    usage = _accumulate([ANTHROPIC_MESSAGE_START, ANTHROPIC_MESSAGE_DELTA])
    assert usage["prompt_tokens"] > 0


def test_prompt_tokens_exclude_cached_input() -> None:
    """口径跟着平台预算走：缓存命中的那部分不计（见 backend session_budget）。"""
    usage = _accumulate([ANTHROPIC_MESSAGE_START])
    assert usage["prompt_tokens"] == 1200  # 不是 1200+8000+300


def test_openai_shaped_stream_still_works() -> None:
    usage = _accumulate([
        _sse({"model": "gpt-x", "choices": [{"delta": {"content": "hi"}}]}),
        _sse({
            "model": "gpt-x",
            "usage": {"prompt_tokens": 30, "completion_tokens": 7, "total_tokens": 37},
        }),
    ])

    assert (usage["prompt_tokens"], usage["completion_tokens"], usage["total_tokens"]) == (30, 7, 37)


def test_frames_without_usage_are_ignored() -> None:
    assert proxy._parse_usage_from_sse_chunk("data: [DONE]") is None
    assert proxy._parse_usage_from_sse_chunk(": ping") is None
    assert proxy._parse_usage_from_sse_chunk(_sse({"type": "content_block_delta"})) is None
    # message_start 里没有 usage 的（异常上游）也不该炸
    assert proxy._parse_usage_from_sse_chunk(
        _sse({"type": "message_start", "message": {"id": "m"}})
    ) is None


def test_malformed_numbers_do_not_raise() -> None:
    usage = _accumulate([
        _sse({"usage": {"prompt_tokens": None, "completion_tokens": "12"}}),
    ])
    assert usage["completion_tokens"] == 12


def test_total_tokens_falls_back_to_prompt_plus_completion() -> None:
    """Anthropic 的 usage 里没有 total_tokens，而系统额度检查按它求和。"""
    src = Path(proxy.__file__).read_text(encoding="utf-8")
    assert 'total_tokens = _int(usage.get("total_tokens")) or (prompt_tokens + completion_tokens)' in src


def test_quota_check_reads_the_same_column_the_fallback_fills() -> None:
    """补 total_tokens 的意义全在这条链上，改了任一端都要一起改。"""
    import inspect

    assert "LlmUsageLog.total_tokens" in inspect.getsource(proxy._check_quota)
