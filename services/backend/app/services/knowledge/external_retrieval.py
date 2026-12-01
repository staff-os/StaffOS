"""外部知识库检索 — 调用 Dify 外部知识库规范的 /retrieval 接口。

规范：POST {endpoint}/retrieval，Authorization: Bearer {api_key}，
请求体 {"knowledge_id", "query", "retrieval_setting": {"top_k", "score_threshold"}}，
响应 {"records": [{"content", "score", "title", "metadata"}]}。
错误响应 {"error_code": int, "error_msg": str}（1001/1002 鉴权、2001 知识库不存在）。

外部检索无本地降级路径，失败一律抛 ExternalRetrievalError（502 + message_key），
不静默返回空结果。
"""

from __future__ import annotations

import logging

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException, NotFoundError
from app.core.security import decrypt_sensitive
from app.models.base import not_deleted
from app.models.knowledge import ExternalKnowledgeApi, KnowledgeBase
from app.schemas.knowledge import KnowledgeSearchHit, KnowledgeSearchResult

logger = logging.getLogger(__name__)

EXTERNAL_RETRIEVAL_TIMEOUT_S = 30.0


class ExternalRetrievalError(AppException):
    def __init__(
        self,
        message: str,
        message_key: str = "errors.knowledge.external_retrieval_failed",
    ):
        super().__init__(
            code=50230, message=message, status_code=502, message_key=message_key,
        )


def _make_client(timeout: float = EXTERNAL_RETRIEVAL_TIMEOUT_S) -> httpx.AsyncClient:
    # trust_env=False：外部 RAG 多为内网自托管，直连不经环境 HTTP(S)_PROXY
    return httpx.AsyncClient(timeout=timeout, trust_env=False)


def _upstream_error(status_code: int, body_text: str, payload: dict | None) -> ExternalRetrievalError:
    """按 Dify 规范错误码映射 message_key。"""
    error_code = (payload or {}).get("error_code")
    error_msg = str((payload or {}).get("error_msg") or body_text[:200])
    if error_code in (1001, 1002):
        return ExternalRetrievalError(
            f"外部知识库鉴权失败: {error_msg}",
            "errors.knowledge.external_auth_failed",
        )
    if error_code == 2001:
        return ExternalRetrievalError(
            f"外部知识库不存在: {error_msg}",
            "errors.knowledge.external_kb_not_found_upstream",
        )
    return ExternalRetrievalError(
        f"外部知识库检索失败 (HTTP {status_code}): {error_msg}",
    )


async def retrieve(
    api: ExternalKnowledgeApi,
    external_knowledge_id: str,
    query: str,
    *,
    top_k: int,
    score_threshold: float,
) -> list[dict]:
    """调用外部 /retrieval 接口，返回原始 records 列表。"""
    try:
        api_key = decrypt_sensitive(api.api_key_encrypted)
    except Exception as exc:
        raise ExternalRetrievalError(
            "外部知识库 API Key 解密失败，请检查 ENCRYPTION_KEY 配置",
        ) from exc

    url = f"{api.endpoint.rstrip('/')}/retrieval"
    payload = {
        "knowledge_id": external_knowledge_id,
        "query": query,
        "retrieval_setting": {
            "top_k": top_k,
            "score_threshold": score_threshold,
        },
    }
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    }
    async with _make_client() as client:
        try:
            resp = await client.post(url, headers=headers, json=payload)
        except httpx.RequestError as exc:
            raise ExternalRetrievalError(f"外部知识库请求失败: {exc}") from exc

    if resp.status_code >= 400:
        try:
            body = resp.json()
        except ValueError:
            body = None
        raise _upstream_error(
            resp.status_code, resp.text,
            body if isinstance(body, dict) else None,
        )

    try:
        data = resp.json()
    except ValueError as exc:
        raise ExternalRetrievalError(
            f"外部知识库响应非 JSON: {resp.text[:200]}",
        ) from exc
    records = data.get("records") if isinstance(data, dict) else None
    if not isinstance(records, list):
        raise ExternalRetrievalError("外部知识库响应缺少 records 数组")
    return records


def _record_to_hit(record: dict, index: int) -> KnowledgeSearchHit:
    try:
        score = float(record.get("score") or 0.0)
    except (TypeError, ValueError):
        score = 0.0
    raw_meta = record.get("metadata")
    metadata = raw_meta if isinstance(raw_meta, dict) else None
    content = str(record.get("content") or "")
    # Dify 原生适配器在 metadata 里带回引用文档/分段的定位信息，控制台据此显式展示；
    # 通用外部 API 可能缺省这些字段，此时回退到结果序号。
    document_id = str((metadata or {}).get("document_id") or "")
    segment_id = (metadata or {}).get("segment_id")
    position = (metadata or {}).get("position")
    chunk_ordinal = position if isinstance(position, int) else index
    chunk_id = str(segment_id) if segment_id else f"ext-{index}"
    return KnowledgeSearchHit(
        document_id=document_id,
        document_title=str(record.get("title") or ""),
        chunk_id=chunk_id,
        chunk_ordinal=chunk_ordinal,
        # 外部记录已是完整正文，snippet 与 content 一致
        snippet=content,
        content=content,
        score=min(max(score, 0.0), 1.0),
        metadata=metadata,
    )


async def search(
    db: AsyncSession,
    kb: KnowledgeBase,
    query: str,
    *,
    top_k: int,
    score_threshold: float,
) -> KnowledgeSearchResult:
    """外部知识库检索入口：加载 API 连接、根据 adapter_type 选择适配器、映射为统一结果。"""
    query = (query or "").strip()

    def _result(hits: list[KnowledgeSearchHit]) -> KnowledgeSearchResult:
        return KnowledgeSearchResult(
            query=query,
            hits=hits,
            mode="external",
            similarity_threshold=score_threshold,
            vector_weight=0.0,
            rerank_model=None,
        )

    if not query:
        return _result([])

    if not kb.external_api_id or not kb.external_knowledge_id:
        raise NotFoundError(
            "外部知识库 API 连接不存在",
            "errors.knowledge.external_api_not_found",
        )
    result = await db.execute(
        select(ExternalKnowledgeApi).where(
            ExternalKnowledgeApi.id == kb.external_api_id,
            not_deleted(ExternalKnowledgeApi),
        )
    )
    api = result.scalar_one_or_none()
    if api is None:
        raise NotFoundError(
            "外部知识库 API 连接不存在",
            "errors.knowledge.external_api_not_found",
        )

    if api.adapter_type == "dify":
        from app.schemas.knowledge import RetrievalConfig
        from app.services.knowledge import dify_adapter

        cfg = RetrievalConfig.from_settings(kb.settings)
        try:
            records = await dify_adapter.retrieve(
                api, kb.external_knowledge_id, query,
                top_k=top_k, score_threshold=score_threshold,
                search_method=cfg.search_method,
            )
        except dify_adapter.DifyAdapterError as exc:
            raise ExternalRetrievalError(str(exc), exc.message_key) from exc
    else:
        records = await retrieve(
            api, kb.external_knowledge_id, query,
            top_k=top_k, score_threshold=score_threshold,
        )
    hits = [
        _record_to_hit(rec, i)
        for i, rec in enumerate(records)
        if isinstance(rec, dict)
    ]
    # 防上游超发
    return _result(hits[:top_k])
