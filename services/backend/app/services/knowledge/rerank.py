"""Rerank 调用服务 — 系统配置的 Jina/Cohere 兼容 /v1/rerank 端点。

对混合召回的候选片段做二次相关性打分。模型按知识库/检索参数传入的
rerank_model 名称解析到 system_rerank_models 的某条 active 配置。

失败语义：抛 RerankError；调用方决定 fallback（保持原排序）还是 fail。
"""

from __future__ import annotations

import logging

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import not_deleted
from app.models.org_rerank_model import SystemRerankModel

logger = logging.getLogger(__name__)

RERANK_TIMEOUT_S = 30.0


class RerankError(Exception):
    """Rerank 失败的统一异常。"""


async def _find_rerank_model(
    db: AsyncSession, name: str,
) -> SystemRerankModel | None:
    """按配置名查 active 的 rerank 模型配置。"""
    result = await db.execute(
        select(SystemRerankModel).where(
            SystemRerankModel.name == name,
            SystemRerankModel.is_active.is_(True),
            not_deleted(SystemRerankModel),
        ).limit(1)
    )
    return result.scalar_one_or_none()


def _endpoint_url(base_url: str, path: str) -> str:
    """拼接 rerank 端点。base_url 已含 /v1 时不重复追加。"""
    base = (base_url or "").rstrip("/")
    if base.endswith("/v1"):
        return f"{base}{path}"
    return f"{base}/v1{path}"


async def _call_rerank(
    base_url: str | None,
    api_key: str,
    model: str,
    skip_ssl_verify: bool,
    query: str,
    documents: list[str],
) -> list[float]:
    """调用 Jina/Cohere 兼容 /v1/rerank 端点，返回与 documents 对应的分数。"""
    url = _endpoint_url(base_url or "https://api.jina.ai", "/rerank")
    payload = {
        "model": model,
        "query": query,
        "documents": documents,
        "top_n": len(documents),
    }
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    try:
        # trust_env=False：rerank 端点（多为内网自托管）直连，不经环境代理。
        async with httpx.AsyncClient(
            timeout=RERANK_TIMEOUT_S,
            verify=not skip_ssl_verify,
            trust_env=False,
        ) as client:
            resp = await client.post(url, headers=headers, json=payload)
    except httpx.RequestError as exc:
        raise RerankError(f"rerank 请求失败: {exc}") from exc
    if resp.status_code >= 400:
        raise RerankError(f"rerank 上游返回 {resp.status_code}: {resp.text[:200]}")
    try:
        data = resp.json()
    except ValueError as exc:
        raise RerankError(f"rerank 响应非 JSON: {resp.text[:200]}") from exc

    results = data.get("results")
    if not isinstance(results, list):
        raise RerankError("rerank 响应缺少 results 字段")

    # Jina/Cohere 规范：results 项含 index + relevance_score，顺序不保证
    scores = [0.0] * len(documents)
    for item in results:
        idx = item.get("index")
        score = item.get("relevance_score")
        if isinstance(idx, int) and 0 <= idx < len(documents) and score is not None:
            scores[idx] = float(score)
    return scores


async def rerank(
    db: AsyncSession,
    model_name: str,
    query: str,
    documents: list[str],
) -> list[float]:
    """对 documents 逐条返回相关性分数（与入参顺序一一对应）。

    分数范围依上游模型而定，通常 [0,1]。解析不到模型配置或调用失败抛
    RerankError。
    """
    if not documents:
        return []
    cfg = await _find_rerank_model(db, model_name)
    if cfg is None:
        raise RerankError(f"未找到可用的 rerank 模型配置: {model_name}")
    return await _call_rerank(
        cfg.base_url, cfg.api_key, cfg.model, bool(cfg.skip_ssl_verify),
        query, documents,
    )


async def test_connection(
    base_url: str | None,
    api_key: str,
    model: str,
    skip_ssl_verify: bool = False,
) -> dict:
    """测试 rerank 模型端点连通性，返回 {ok, message}。"""
    try:
        await _call_rerank(
            base_url, api_key, model, skip_ssl_verify,
            "connectivity test", ["document a", "document b"],
        )
    except RerankError as exc:
        return {"ok": False, "message": str(exc)}
    return {"ok": True, "message": "连接成功"}
