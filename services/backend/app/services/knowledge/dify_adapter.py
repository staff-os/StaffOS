"""Dify 原生知识库 API 适配器 — 直接对接 Dify 实例的知识库检索。

Dify Knowledge API 规范：
- 列出知识库: GET {base_url}/datasets?page=1&limit=20
- 检索知识库: POST {base_url}/datasets/{dataset_id}/retrieve
- 认证: Authorization: Bearer {dataset_api_key}

与 external_retrieval（Dify 外部知识库 API 规范）的区别：
- URL 路径不同：/datasets/{dataset_id}/retrieve vs /retrieval
- 请求体不同：retrieval_model vs retrieval_setting
- 响应结构不同：records[].segment.content vs records[].content
"""

from __future__ import annotations

import logging

import httpx

from app.core.security import decrypt_sensitive
from app.models.knowledge import ExternalKnowledgeApi
from app.schemas.knowledge import DifyDatasetInfo, DifyDocumentInfo

logger = logging.getLogger(__name__)

DIFY_API_TIMEOUT_S = 30.0

_SEARCH_METHOD_MAP = {
    "vector": "semantic_search",
    "full_text": "full_text_search",
    "hybrid": "hybrid_search",
}


class DifyAdapterError(Exception):
    """Dify 适配器调用异常，携带 message_key 供上层映射。"""

    def __init__(self, message: str, message_key: str = "errors.knowledge.external_retrieval_failed"):
        super().__init__(message)
        self.message_key = message_key


def _make_client(timeout: float = DIFY_API_TIMEOUT_S) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=timeout, trust_env=False)


def _resolve_api_key(api: ExternalKnowledgeApi) -> str:
    try:
        return decrypt_sensitive(api.api_key_encrypted)
    except Exception as exc:
        raise DifyAdapterError(
            "Dify API Key 解密失败，请检查 ENCRYPTION_KEY 配置",
        ) from exc


def _build_headers(api_key: str) -> dict[str, str]:
    return {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    }


def _normalize_base_url(endpoint: str) -> str:
    """规整 Dify base URL，确保以 /v1 结尾。"""
    base = endpoint.rstrip("/")
    if not base.endswith("/v1"):
        base = f"{base}/v1"
    return base


async def list_datasets(
    api: ExternalKnowledgeApi,
    *,
    page: int = 1,
    limit: int = 100,
    timeout: float = DIFY_API_TIMEOUT_S,
) -> list[DifyDatasetInfo]:
    """调用 Dify 的 GET /datasets 列出知识库，返回精简后的列表。"""
    api_key = _resolve_api_key(api)
    base_url = _normalize_base_url(api.endpoint)
    url = f"{base_url}/datasets"
    params = {"page": page, "limit": limit}
    headers = _build_headers(api_key)

    async with _make_client(timeout) as client:
        try:
            resp = await client.get(url, headers=headers, params=params)
        except httpx.RequestError as exc:
            raise DifyAdapterError(f"Dify 知识库列表请求失败: {exc}") from exc

    if resp.status_code >= 400:
        _raise_for_status(resp)

    try:
        data = resp.json()
    except ValueError as exc:
        raise DifyAdapterError(f"Dify 知识库列表响应非 JSON: {resp.text[:200]}") from exc

    items = data.get("data") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise DifyAdapterError("Dify 知识库列表响应缺少 data 数组")

    return [
        DifyDatasetInfo(
            id=str(item.get("id") or ""),
            name=str(item.get("name") or ""),
            description=str(item.get("description") or ""),
            document_count=int(item.get("document_count") or 0),
            word_count=int(item.get("word_count") or 0),
            indexing_technique=item.get("indexing_technique"),
            embedding_model=item.get("embedding_model"),
            created_at=item.get("created_at"),
        )
        for item in items
        if isinstance(item, dict) and item.get("id") and item.get("name")
    ]


async def list_documents(
    api: ExternalKnowledgeApi,
    dataset_id: str,
    *,
    page: int = 1,
    limit: int = 100,
) -> tuple[list[DifyDocumentInfo], int]:
    """调用 Dify 的 GET /datasets/{dataset_id}/documents 列出文档。

    返回 (文档列表, 总数)。
    """
    api_key = _resolve_api_key(api)
    base_url = _normalize_base_url(api.endpoint)
    url = f"{base_url}/datasets/{dataset_id}/documents"
    params = {"page": page, "limit": limit}
    headers = _build_headers(api_key)

    async with _make_client() as client:
        try:
            resp = await client.get(url, headers=headers, params=params)
        except httpx.RequestError as exc:
            raise DifyAdapterError(f"Dify 文档列表请求失败: {exc}") from exc

    if resp.status_code >= 400:
        _raise_for_status(resp)

    try:
        data = resp.json()
    except ValueError as exc:
        raise DifyAdapterError(f"Dify 文档列表响应非 JSON: {resp.text[:200]}") from exc

    items = data.get("data") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise DifyAdapterError("Dify 文档列表响应缺少 data 数组")

    total = 0
    if isinstance(data, dict):
        try:
            total = int(data.get("total") or len(items))
        except (TypeError, ValueError):
            total = len(items)

    docs = [
        DifyDocumentInfo(
            id=str(item.get("id") or ""),
            name=str(item.get("name") or ""),
            extension=str(item.get("extension") or ""),
            mime_type=str(item.get("mime_type") or ""),
            size=int(item.get("size") or 0),
            word_count=int(item.get("word_count") or 0),
            display_status=str(item.get("display_status") or ""),
            indexing_status=str(item.get("indexing_status") or ""),
            created_at=item.get("created_at"),
        )
        for item in items
        if isinstance(item, dict) and item.get("id") and item.get("name")
    ]
    return docs, total


async def retrieve(
    api: ExternalKnowledgeApi,
    dataset_id: str,
    query: str,
    *,
    top_k: int,
    score_threshold: float,
    search_method: str = "hybrid",
    score_threshold_enabled: bool | None = None,
) -> list[dict]:
    """调用 Dify 的 POST /datasets/{dataset_id}/retrieve，返回统一格式的 records。

    返回格式与 external_retrieval.retrieve 一致：
    [{"content": str, "score": float, "title": str, "metadata": dict}]
    """
    api_key = _resolve_api_key(api)
    base_url = _normalize_base_url(api.endpoint)
    url = f"{base_url}/datasets/{dataset_id}/retrieve"
    headers = _build_headers(api_key)

    dify_search_method = _SEARCH_METHOD_MAP.get(search_method, "semantic_search")
    # Dify 的 hybrid_search 需要 rerank 模型或加权分权重（weights）才能对语义/全文两路
    # 结果做统一排序；本适配器不下发 reranking_model / weights（缺少上游数据集的
    # embedding 模型信息，无法构造 weighted_score），hybrid 会退化为两路结果无序拼接、
    # 不截断 top_k，反而拉低召回质量。故归一为 semantic_search（纯向量，按 cosine 稳定排序）。
    if dify_search_method == "hybrid_search":
        dify_search_method = "semantic_search"
    if score_threshold_enabled is None:
        score_threshold_enabled = score_threshold > 0.0

    payload = {
        "query": query,
        "retrieval_model": {
            "search_method": dify_search_method,
            "top_k": top_k,
            "score_threshold_enabled": score_threshold_enabled,
            "score_threshold": score_threshold,
            "reranking_enable": False,
        },
    }

    async with _make_client() as client:
        try:
            resp = await client.post(url, headers=headers, json=payload)
        except httpx.RequestError as exc:
            raise DifyAdapterError(f"Dify 知识库检索请求失败: {exc}") from exc

    if resp.status_code >= 400:
        _raise_for_status(resp)

    try:
        data = resp.json()
    except ValueError as exc:
        raise DifyAdapterError(f"Dify 知识库检索响应非 JSON: {resp.text[:200]}") from exc

    raw_records = data.get("records") if isinstance(data, dict) else None
    if not isinstance(raw_records, list):
        raise DifyAdapterError("Dify 知识库检索响应缺少 records 数组")

    # 将 Dify 响应映射为统一格式
    unified: list[dict] = []
    for rec in raw_records:
        if not isinstance(rec, dict):
            continue
        segment = rec.get("segment")
        if not isinstance(segment, dict):
            continue
        document = segment.get("document") or {}
        try:
            score = float(rec.get("score") or 0.0)
        except (TypeError, ValueError):
            score = 0.0
        unified.append({
            "content": str(segment.get("content") or ""),
            "score": min(max(score, 0.0), 1.0),
            "title": str(document.get("name") or ""),
            # 控制台需显式展示引用的文档与文本块，透传上游文档/分段定位信息
            "metadata": {
                "segment_id": segment.get("id"),
                "position": segment.get("position"),
                "document_id": document.get("id"),
                "document_name": str(document.get("name") or ""),
                "word_count": segment.get("word_count"),
                "hit_count": segment.get("hit_count"),
            },
        })
    return unified


def _raise_for_status(resp: httpx.Response) -> None:
    """根据 Dify 响应状态码映射为 DifyAdapterError。"""
    try:
        body = resp.json()
    except ValueError:
        body = None

    error_msg = ""
    if isinstance(body, dict):
        error_msg = str(body.get("message") or body.get("error_msg") or body.get("detail") or "")

    if not error_msg:
        error_msg = resp.text[:200] if resp.text else f"HTTP {resp.status_code}"

    if resp.status_code in (401, 403):
        raise DifyAdapterError(
            f"Dify 鉴权失败: {error_msg}",
            "errors.knowledge.external_auth_failed",
        )
    if resp.status_code == 404:
        raise DifyAdapterError(
            f"Dify 知识库不存在: {error_msg}",
            "errors.knowledge.external_kb_not_found_upstream",
        )
    raise DifyAdapterError(
        f"Dify 知识库请求失败 (HTTP {resp.status_code}): {error_msg}",
    )
