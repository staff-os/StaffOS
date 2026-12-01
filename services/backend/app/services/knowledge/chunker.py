"""文本分段（chunking）— 多策略分发。

支持的 parse_type：
- general: 段落级分块，按 \\n\\n 切段、超长段落在标点处断开，可选重叠。
- naive:   定长字符滑窗，按 chunk_size 切、相邻块重叠 chunk_overlap。
- qa:      问答对分块，按问题标记（Q:/问:/数字编号）切分，每个问答对一块；
           未识别到问题标记时回退 general。

CJK 友好——以字符数而非字节数为单位。
"""

from __future__ import annotations

import re

MAX_CHARS_PER_CHUNK = 500
MIN_CHARS_PER_CHUNK = 50
MAX_CHARS_LIMIT = 4000

# qa 策略的问题行标记：Q:/Q：/问:/问：/「1.」「1、」开头
_QA_MARKER = re.compile(r"^\s*(?:[QqＱ]\s*[:：]|问\s*[:：]|\d+\s*[.、)）])")


def _clamp(value: int, low: int, high: int, default: int) -> int:
    try:
        v = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, v))


def _split_long_paragraph(text: str, max_chars: int) -> list[str]:
    """超长段落按 max_chars 强切，尽量在标点/空白处断开。"""
    if len(text) <= max_chars:
        return [text]
    pieces: list[str] = []
    cursor = 0
    while cursor < len(text):
        end = min(cursor + max_chars, len(text))
        if end < len(text):
            window = text[cursor:end]
            for sep in ["\n", "。", "！", "？", ".", "!", "?", "；", ";", " "]:
                idx = window.rfind(sep)
                if idx >= max_chars // 2:
                    end = cursor + idx + 1
                    break
        pieces.append(text[cursor:end].strip())
        cursor = end
    return [p for p in pieces if p]


def _apply_overlap(chunks: list[str], overlap: int) -> list[str]:
    """为相邻块追加重叠：把上一块的末尾 overlap 个字符接到下一块开头。"""
    if overlap <= 0 or len(chunks) <= 1:
        return chunks
    out = [chunks[0]]
    for i in range(1, len(chunks)):
        tail = chunks[i - 1][-overlap:]
        out.append(f"{tail}\n{chunks[i]}" if tail else chunks[i])
    return out


def _chunk_general(text: str, max_chars: int, overlap: int) -> list[str]:
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    if not paragraphs:
        paragraphs = [text.strip()]

    chunks: list[str] = []
    buf: list[str] = []
    buf_len = 0
    for para in paragraphs:
        if len(para) > max_chars:
            if buf:
                chunks.append("\n\n".join(buf))
                buf, buf_len = [], 0
            chunks.extend(_split_long_paragraph(para, max_chars))
            continue
        if buf_len + len(para) + 2 > max_chars and buf:
            chunks.append("\n\n".join(buf))
            buf, buf_len = [], 0
        buf.append(para)
        buf_len += len(para) + 2
    if buf:
        chunks.append("\n\n".join(buf))
    return _apply_overlap(chunks, overlap)


def _chunk_naive(text: str, max_chars: int, overlap: int) -> list[str]:
    """定长滑窗：步长 = max_chars - overlap。"""
    body = text.strip()
    if not body:
        return []
    step = max(1, max_chars - max(0, overlap))
    chunks: list[str] = []
    cursor = 0
    while cursor < len(body):
        piece = body[cursor:cursor + max_chars].strip()
        if piece:
            chunks.append(piece)
        cursor += step
    return chunks


def _chunk_qa(text: str, max_chars: int, overlap: int) -> list[str]:
    """按问题标记切分；未识别到任何标记时回退 general。"""
    lines = text.split("\n")
    marker_idx = [i for i, ln in enumerate(lines) if _QA_MARKER.match(ln)]
    if not marker_idx:
        return _chunk_general(text, max_chars, overlap)

    blocks: list[str] = []
    # 第一个标记之前的前言（如有）单独成块
    if marker_idx[0] > 0:
        preamble = "\n".join(lines[: marker_idx[0]]).strip()
        if preamble:
            blocks.append(preamble)
    bounds = marker_idx + [len(lines)]
    for i in range(len(marker_idx)):
        block = "\n".join(lines[bounds[i]:bounds[i + 1]]).strip()
        if not block:
            continue
        # 超长问答对仍按 max_chars 拆分，避免单块过大
        if len(block) > max_chars:
            blocks.extend(_split_long_paragraph(block, max_chars))
        else:
            blocks.append(block)
    return blocks


VALID_PARSE_TYPES = ("general", "naive", "qa")


def parse_settings(settings: dict | None) -> dict:
    """从 KB 的 settings JSONB 解析分段配置，缺省时返回默认值。"""
    settings = settings or {}
    parse_type = settings.get("parse_type")
    if parse_type not in VALID_PARSE_TYPES:
        parse_type = "general"
    return {
        "parse_type": parse_type,
        "chunk_size": _clamp(
            settings.get("chunk_size", MAX_CHARS_PER_CHUNK),
            MIN_CHARS_PER_CHUNK, MAX_CHARS_LIMIT, MAX_CHARS_PER_CHUNK,
        ),
        "chunk_overlap": _clamp(settings.get("chunk_overlap", 0), 0, MAX_CHARS_LIMIT // 2, 0),
    }


def chunk(
    text: str,
    max_chars: int = MAX_CHARS_PER_CHUNK,
    *,
    parse_type: str = "general",
    chunk_overlap: int = 0,
) -> list[tuple[int, str, int]]:
    """切片并返回 [(ordinal, chunk_text, char_count)] 列表。

    max_chars / chunk_overlap 会被收敛到合理范围；未知 parse_type 回退 general。
    """
    if not text or not text.strip():
        return []

    max_chars = _clamp(max_chars, MIN_CHARS_PER_CHUNK, MAX_CHARS_LIMIT, MAX_CHARS_PER_CHUNK)
    chunk_overlap = _clamp(chunk_overlap, 0, max_chars // 2, 0)

    if parse_type == "naive":
        raw = _chunk_naive(text, max_chars, chunk_overlap)
    elif parse_type == "qa":
        raw = _chunk_qa(text, max_chars, chunk_overlap)
    else:
        raw = _chunk_general(text, max_chars, chunk_overlap)

    return [(idx, c, len(c)) for idx, c in enumerate(p for p in raw if p)]
