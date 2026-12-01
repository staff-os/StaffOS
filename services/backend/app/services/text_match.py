"""中文友好的轻量文本匹配 — 知识库检索、智能体分诊、消息路由共用一份实现。

中文自然语言不含空格，用 ``text.split()`` 切词会让整句变成一个 token，任何子串
匹配都近似恒不命中。这里用 CJK bigram 近似分词，无外部分词依赖。
"""

from __future__ import annotations

import re

_CJK_RUN_RE = re.compile(r"[一-鿿㐀-䶿豈-﫿]+")
_ASCII_TOKEN_RE = re.compile(r"[a-z0-9]+")


def tokenize(text: str) -> list[str]:
    """切成关键词表：ASCII/数字整体成词，CJK 连续串切二元组（串长为 1 时取单字）。

    返回去重保序的词表。
    """
    q = (text or "").strip().lower()
    if not q:
        return []
    terms: list[str] = []
    for token in _ASCII_TOKEN_RE.findall(q):
        # 丢弃单字母噪声（如 a/i），保留单数字与多字母词
        if len(token) >= 2 or token.isdigit():
            terms.append(token)
    for run in _CJK_RUN_RE.findall(q):
        if len(run) == 1:
            terms.append(run)
        else:
            terms.extend(run[i:i + 2] for i in range(len(run) - 1))
    seen: set[str] = set()
    uniq: list[str] = []
    for t in terms:
        if t not in seen:
            seen.add(t)
            uniq.append(t)
    return uniq


def coverage_score(text: str, terms: list[str]) -> float:
    """按查询词覆盖率打分，归一到 [0.5, 1.0]；无命中返回 0.0。

    下限取 0.5 是为了让「有命中」和「无命中」之间有明确断层，便于调用方用
    ``> 0`` 判断是否命中。
    """
    if not terms:
        return 0.0
    text_lower = (text or "").lower()
    matched = sum(1 for t in terms if t in text_lower)
    if matched == 0:
        return 0.0
    coverage = matched / len(terms)
    return round(0.5 + 0.5 * coverage, 4)
