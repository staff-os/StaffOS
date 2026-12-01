"""知识库检索命中 -> 引用来源（Citation）聚合。

工具 staffos_knowledge 的 search 命中在对话中展示为"引用来源"文件列表
（参照 Dify 引用文件展示）。两条工作引擎链路取命中的方式不同：
  - openclaw：agent-event 结果 VERBATIM 透传完整工具返回，后端从原始结果里挖 hits；
  - qwenpaw：channel 把工具结果扁平化并截断到 8000 字符，无法可靠解析，故 bridge 侧
    预先抽取精简 hits 经隧道帧 payload.kb_hits 透传，后端直接消费。
两路最终都汇聚到 build_kb_citations，按文档去重后转成 Citation。
工作台单聊（run 事件）与群聊（SSE 事件 + 消息附件）共用本模块。
"""

import json
import logging
from typing import Any

logger = logging.getLogger(__name__)

KB_TOOL_NAME = "staffos_knowledge"


def kb_hits_from_tool_result(result: Any) -> list[Any] | None:
    """从 openclaw 透传的完整工具返回里挖出检索命中数组。

    channel 的 jsonResult 返回 ``{content: [{type, text: <json>}], details: <payload>}``，
    payload 为后端 ApiResponse ``{code, ..., data: KnowledgeSearchResult}``。逐层防御式
    解析，结构不符时返回 None（不发引用，不影响主流程）。
    """
    payload: Any = None
    if isinstance(result, dict):
        payload = result.get("details")
        if payload is None:
            content = result.get("content")
            if isinstance(content, list) and content and isinstance(content[0], dict):
                text = content[0].get("text")
                if isinstance(text, str):
                    try:
                        payload = json.loads(text)
                    except ValueError:
                        payload = None
    elif isinstance(result, str):
        try:
            payload = json.loads(result)
        except ValueError:
            payload = None
    if not isinstance(payload, dict):
        return None
    data = payload.get("data")
    src = data if isinstance(data, dict) else payload
    hits = src.get("hits")
    if not isinstance(hits, list):
        return None
    # kb_id 在 KnowledgeSearchResult 顶层，注入每条命中供引用聚合时透传（跳转链接用）
    kb_id = str(src.get("kb_id") or "").strip()
    if kb_id:
        for h in hits:
            if isinstance(h, dict):
                h.setdefault("kb_id", kb_id)
    return hits


def build_kb_citations(hits: Any, seen: set[str]) -> list[Any]:
    """把检索命中聚合成按文档去重的 Citation 列表。

    ``seen`` 为本轮回复已发过引用的文档键集合，跨多次 search 调用去重，保证同一文档
    在一条回复里只出现一次。命中已按分数降序，取每个文档首个命中作为代表片段。
    """
    from app.schemas.agent_event import Citation

    if not isinstance(hits, list):
        return []
    agg: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for h in hits:
        if not isinstance(h, dict):
            continue
        doc_id = str(h.get("document_id") or "").strip()
        meta = h.get("metadata") if isinstance(h.get("metadata"), dict) else {}
        title = str(
            h.get("document_title") or (meta or {}).get("document_name") or ""
        ).strip()
        key = doc_id or title
        if not key:
            continue
        if key not in agg:
            # content 是召回文本块正文（引用点击展开时展示），比高亮 snippet 优先；
            # 上限对齐 bridge 侧 _CITE_CONTENT_MAX_CHARS，控制事件持久化体积。
            snippet = str(h.get("content") or h.get("snippet") or "").strip()
            ordinal = h.get("chunk_ordinal")
            agg[key] = {
                "doc_id": doc_id,
                "title": title,
                "snippet": snippet[:2000],
                "count": 0,
                "ordinal": ordinal if isinstance(ordinal, int) else None,
                "kb_id": str(h.get("kb_id") or "").strip() or None,
            }
            order.append(key)
        agg[key]["count"] += 1
    citations: list[Any] = []
    for key in order:
        if key in seen:
            continue
        seen.add(key)
        a = agg[key]
        if a["count"] > 1:
            location = f"命中 {a['count']} 段"
        elif a["ordinal"] is not None:
            location = f"分段 #{a['ordinal'] + 1}"
        else:
            location = None
        citations.append(Citation(
            id=f"kb-{key}",
            source_type="kb",
            source_id=a["doc_id"] or key,
            title=a["title"] or "未命名文档",
            snippet=a["snippet"] or None,
            location=location,
            kb_id=a["kb_id"],
        ))
    return citations
