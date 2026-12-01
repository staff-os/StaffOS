"""LLM-driven session title summarization.

Used by the workbench chat endpoint to auto-rename "新对话" sessions based on
the user's first message. Calls the org's default AI employee's LLM via
``llm_internal``. Failures are non-fatal — caller falls back to a truncated
prefix of the user message.
"""
from __future__ import annotations

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from app.services import llm_internal

logger = logging.getLogger(__name__)

_SYSTEM_PROMPT = (
    "你是一个标题生成助手。请根据用户给出的首问，用 10-15 个汉字写一个简短、"
    "贴合主题的对话标题。不要带任何标点符号或前后引号；不要使用 emoji；"
    "如果用户输入是非中文，请直接生成对应语言的等长标题。只输出标题本身。"
)
_FALLBACK_LIMIT = 16
_TITLE_MAX = 24
# 后台档：调用方是独立 session 里的后台任务，父请求早就返回了，没人在等这一步
_TIMEOUT_S = llm_internal.DEFAULT_TIMEOUT_S


def _fallback_title(user_message: str) -> str:
    """Truncate the user's first message as a last-resort title."""
    text = (user_message or "").strip().replace("\n", " ")
    if len(text) <= _FALLBACK_LIMIT:
        return text or "新对话"
    return text[:_FALLBACK_LIMIT] + "…"


def _clean(title: str) -> str:
    """Normalize an LLM-generated title: strip surrounding punctuation/quotes."""
    t = (title or "").strip()
    # Strip common wrapping quotes/punctuation
    for ch in '"\'“”‘’「」『』 ':
        t = t.strip(ch)
    t = t.replace("\n", " ").strip()
    if len(t) > _TITLE_MAX:
        t = t[:_TITLE_MAX]
    return t


async def generate_session_title(
    db: AsyncSession, user_message: str,
) -> str:
    """Generate a concise session title via the system default LLM.

    Returns a title string. Always returns something usable — falls back to a
    truncated prefix of `user_message` if anything goes wrong.
    """
    fallback = _fallback_title(user_message)

    content = await llm_internal.chat_completion(
        db, _SYSTEM_PROMPT, user_message[:500],
        temperature=0.3, max_tokens=64, timeout=_TIMEOUT_S,
        purpose="title_summary",
    )
    if content is None:
        return fallback

    cleaned = _clean(content)
    # 防御：LLM 偶尔返回字面 "None" / "null" / 空，不应作为标题写入数据库
    if not cleaned or cleaned.lower() in ("none", "null"):
        return fallback
    return cleaned
