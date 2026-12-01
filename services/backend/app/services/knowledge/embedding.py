"""Embedding 调用服务 — 通过系统配置的 OpenAI 兼容端点生成向量。

模型解析优先级（按知识库的 embedding_model 名称）：
1. embedding_model 是某个内置模型名（``local_embedding``：bge-small-zh 或哈希袋）
   → 走进程内推理，不联网；
2. embedding_model 命中 system_embedding_models 的某条 active 配置 → 用其端点；
3. embedding_model 已填但未命中配置（如用户手动输入）→ 回退到任意 active
   SystemLlmKey；
4. embedding_model 为空 → 当前可用的最好的那一档内置模型
   （``local_embedding.default_model()``）；
5. 都解析不到 → 抛 EmbeddingError，调用方降级到 ILIKE。

第 4 档过去是「回退到任意 active SystemLlmKey，模型名留空」，那是错的：SystemLlmKey
存的是对话端点，拿它的 base_url 拼 ``/v1/embeddings`` 只会 404 —— 平台装完、一个
embedding 模型都还没配的时候，每次分诊都要为这个 404 等一遍超时。而
``agent_capability_profile`` 的设计一直写着「用平台内置本地模型（维度稳定、零配置）」，
现在实现才对上：平台内部检索走内置模型，与组织配了什么远端模型无关。

失败语义：抛 EmbeddingError；调用方决定 fallback 还是 fail。

上游连着失败时按「端点 + 模型」进入短冷却（``upstream_cooldown``）：冷却期内
``embed_query`` / ``embed_batch`` 直接抛 EmbeddingError 而不再发请求。检索、分诊
这类用户在等的链路因此不必为一个已经确定不通的端点反复付出整个超时；入库链路
（``respect_cooldown=False``）不受拦截 —— 用户刚传的文档该真去试一次，失败了整篇
就只能留 NULL 向量。
"""

from __future__ import annotations

import logging

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import not_deleted
from app.models.org_embedding_model import SystemEmbeddingModel
from app.models.org_llm_key import SystemLlmKey
from app.services.knowledge import local_embedding
from app.services.upstream_cooldown import Cooldown

logger = logging.getLogger(__name__)


EMBEDDING_BATCH_SIZE = 32
EMBEDDING_TIMEOUT_S = 30.0

# 按「端点 + 模型」分别冷却：一个模型配错了不该牵连别的知识库。
_cooldown = Cooldown("embedding")


def reset_cooldown() -> None:
    """清掉全部 embedding 冷却。配置刚改完的入口调它，免得还要等一个冷却期。"""
    _cooldown.reset()


class EmbeddingError(Exception):
    """Embedding 失败的统一异常。"""


def _endpoint_url(base_url: str, path: str) -> str:
    """拼接 OpenAI 兼容端点。base_url 已含 /v1 时不重复追加。

    path 形如 "/embeddings"。用户常把 base_url 配成 ".../v1"，需兼容。
    """
    base = (base_url or "").rstrip("/")
    if base.endswith("/v1"):
        return f"{base}{path}"
    return f"{base}/v1{path}"


class _ResolvedEmbedding:
    """embedding 调用所需的全部参数解析结果。

    ``is_builtin`` 为真时其余字段都不用看：向量在进程内算，不发请求、不会失败，
    因此也不参与冷却。
    """
    __slots__ = (
        "api_key", "base_url", "skip_ssl_verify", "model", "dimensions",
        "is_builtin",
    )

    def __init__(
        self,
        api_key: str = "",
        base_url: str = "",
        skip_ssl_verify: bool = False,
        model: str = "",
        dimensions: int | None = None,
        is_builtin: bool = False,
    ):
        self.api_key = api_key
        self.base_url = base_url
        self.skip_ssl_verify = skip_ssl_verify
        self.model = model
        self.dimensions = dimensions
        self.is_builtin = is_builtin


async def _find_embedding_model(
    db: AsyncSession, model: str,
) -> SystemEmbeddingModel | None:
    """按模型名查 active 的 embedding 模型配置。"""
    result = await db.execute(
        select(SystemEmbeddingModel).where(
            SystemEmbeddingModel.model == model,
            SystemEmbeddingModel.is_active.is_(True),
            not_deleted(SystemEmbeddingModel),
        ).limit(1)
    )
    return result.scalar_one_or_none()


async def _fallback_provider(db: AsyncSession) -> SystemLlmKey | None:
    """回退：找一个能用的 OpenAI 兼容 provider（优先 provider == 'openai'）。"""
    result = await db.execute(
        select(SystemLlmKey).where(
            SystemLlmKey.provider == "openai",
            SystemLlmKey.is_active.is_(True),
            not_deleted(SystemLlmKey),
        ).limit(1)
    )
    key = result.scalar_one_or_none()
    if key is None:
        result = await db.execute(
            select(SystemLlmKey).where(
                SystemLlmKey.is_active.is_(True),
                not_deleted(SystemLlmKey),
            ).limit(1)
        )
        key = result.scalar_one_or_none()
    return key


async def _resolve(
    db: AsyncSession,
    model: str | None,
    dimensions: int | None,
) -> _ResolvedEmbedding | None:
    """解析 embedding 调用参数；解析不到返回 None。"""
    # 0. 内置模型：显式选某一档，或者平台内部检索（model 为空）走当前最好的那档。
    #    后者不去翻组织配置 —— 能力画像的向量只在平台内部比对，不必与知识库共用模型。
    builtin = (
        local_embedding.get(model) if model else local_embedding.default_model()
    )
    if builtin is not None:
        # 认得这个名字，但这一档现在跑不了（bge 权重没拉到，而某个 KB 存的正是它）。
        # 抛 EmbeddingError 而不是返回它 —— 让调用方走既有的降级分支退回 ILIKE /
        # 关键词。硬换成另一档更糟：那个库里存的是 512 维向量，用 256 维的 query 去
        # 比对只会得到一堆错的距离。
        if not builtin.available():
            raise EmbeddingError(
                f"内置模型 {builtin.name} 当前不可用（权重缺失），检索降级"
            )
        return _ResolvedEmbedding(
            model=builtin.name,
            dimensions=builtin.dim,
            is_builtin=True,
        )

    # 1. 命中系统 embedding 模型配置
    if model:
        cfg = await _find_embedding_model(db, model)
        if cfg is not None:
            base_url = (cfg.base_url or "https://api.openai.com").rstrip("/")
            return _ResolvedEmbedding(
                api_key=cfg.api_key,
                base_url=base_url,
                skip_ssl_verify=bool(cfg.skip_ssl_verify),
                model=cfg.model,
                dimensions=dimensions or cfg.dimension,
            )

    # 2. 回退到 SystemLlmKey（model 填了但没命中任何配置，多半是手输的模型名）
    key = await _fallback_provider(db)
    if key is None:
        return None
    base_url = (key.base_url or "https://api.openai.com").rstrip("/")
    return _ResolvedEmbedding(
        api_key=key.api_key,
        base_url=base_url,
        skip_ssl_verify=bool(key.skip_ssl_verify),
        model=model or "",
        dimensions=dimensions,
    )


def _cooldown_key(resolved: _ResolvedEmbedding) -> str:
    return f"{resolved.base_url}|{resolved.model or '(default)'}"


def _check_cooldown(resolved: _ResolvedEmbedding) -> None:
    """还在冷却期内就直接抛，省掉一整个超时。"""
    reason = _cooldown.blocked(_cooldown_key(resolved))
    if reason:
        raise EmbeddingError(f"embedding 上游冷却中，本次跳过：{reason}")


async def _embed_remote(
    resolved: _ResolvedEmbedding, texts: list[str],
) -> list[list[float]]:
    """调用远端 OpenAI 兼容 /v1/embeddings 端点。

    成败一律记进冷却器：管理端点一次「测试连接」成功就能立刻解除冷却，不用干等
    它自然到期。
    """
    key = _cooldown_key(resolved)
    try:
        out = await _embed_remote_inner(resolved, texts)
    except EmbeddingError as exc:
        _cooldown.fail(key, str(exc))
        raise
    _cooldown.ok(key)
    return out


async def _embed_remote_inner(
    resolved: _ResolvedEmbedding, texts: list[str],
) -> list[list[float]]:
    out: list[list[float]] = []
    # trust_env=False：模型推理端点（多为内网自托管）直连，不经环境 HTTP(S)_PROXY。
    # httpx/curl 的 NO_PROXY 不支持 10.0.* 这类 glob，经代理会被拦截。
    async with httpx.AsyncClient(
        timeout=EMBEDDING_TIMEOUT_S,
        verify=not resolved.skip_ssl_verify,
        trust_env=False,
    ) as client:
        url = _endpoint_url(resolved.base_url, "/embeddings")
        for start in range(0, len(texts), EMBEDDING_BATCH_SIZE):
            batch = texts[start:start + EMBEDDING_BATCH_SIZE]
            # 不下发 dimensions：仅 OpenAI text-embedding-3 支持该参数，
            # bge-m3 等本地推理服务（Xinference 等）会因未知参数报错。
            # embedding_dim 仅作记录，实际维度由返回向量长度决定。
            payload: dict = {"model": resolved.model, "input": batch}
            headers = {"Content-Type": "application/json"}
            if resolved.api_key:
                headers["Authorization"] = f"Bearer {resolved.api_key}"
            try:
                resp = await client.post(url, headers=headers, json=payload)
            except httpx.RequestError as exc:
                raise EmbeddingError(f"embedding 请求失败: {exc}") from exc
            if resp.status_code >= 400:
                raise EmbeddingError(
                    f"embedding 上游返回 {resp.status_code}: {resp.text[:200]}"
                )
            try:
                data = resp.json()
            except ValueError as exc:
                raise EmbeddingError(f"embedding 响应非 JSON: {resp.text[:200]}") from exc
            items = data.get("data") or []
            if len(items) != len(batch):
                raise EmbeddingError(
                    f"embedding 返回数量不匹配: 期望 {len(batch)} 实际 {len(items)}"
                )
            # OpenAI 规范：data 按 index 顺序返回
            items.sort(key=lambda it: int(it.get("index", 0)))
            out.extend(it["embedding"] for it in items)
    return out


async def embed_batch(
    db: AsyncSession,
    texts: list[str],
    model: str | None = None,
    dimensions: int | None = None,
    *,
    respect_cooldown: bool = True,
) -> list[list[float]]:
    """批量生成文档 embedding。

    ``respect_cooldown=False`` 供入库链路使用：那里一次失败就整篇留 NULL 向量、
    没有重试，所以必须真去调一次，不能被别人踩出来的冷却拦下。
    """
    if not texts:
        return []
    resolved = await _resolve(db, model, dimensions)
    if resolved is None:
        raise EmbeddingError("系统未配置任何 embedding 模型或 LLM key，无法生成 embedding")
    if resolved.is_builtin:
        return local_embedding.embed_many(texts, resolved.model)
    if respect_cooldown:
        _check_cooldown(resolved)
    return await _embed_remote(resolved, texts)


async def embed_query(
    db: AsyncSession,
    query: str,
    model: str | None = None,
    dimensions: int | None = None,
) -> list[float]:
    """生成检索 query 的 embedding。

    始终受冷却约束：query 侧全在用户等待路径上（知识库检索、分诊召回），失败的
    结果都是退回 ILIKE / 关键词，早降级和晚降级拿到的东西一样。
    """
    resolved = await _resolve(db, model, dimensions)
    if resolved is None:
        raise EmbeddingError("系统未配置任何 embedding 模型或 LLM key，无法生成 embedding")
    if resolved.is_builtin:
        return local_embedding.embed(query, resolved.model)
    _check_cooldown(resolved)
    result = await _embed_remote(resolved, [query])
    return result[0] if result else []


async def has_remote_model(db: AsyncSession) -> bool:
    """是否配了**远端** embedding 模型（内置的不算）。

    取代原先的 ``is_available``：有了内置兜底，「嵌入能力可不可用」已经恒为真，
    真正还值得问的是「配没配一个像样的模型」—— 内置的只做词面匹配，不该让人以为
    语义检索已经就位。
    """
    result = await db.execute(
        select(SystemEmbeddingModel.id).where(
            SystemEmbeddingModel.is_active.is_(True),
            not_deleted(SystemEmbeddingModel),
        ).limit(1)
    )
    return result.scalar_one_or_none() is not None


async def test_connection(
    base_url: str | None,
    api_key: str,
    model: str,
    skip_ssl_verify: bool = False,
) -> dict:
    """测试 embedding 模型端点连通性，返回 {ok, message, dimension}。"""
    resolved = _ResolvedEmbedding(
        api_key=api_key,
        base_url=(base_url or "https://api.openai.com").rstrip("/"),
        skip_ssl_verify=skip_ssl_verify,
        model=model,
    )
    try:
        vecs = await _embed_remote(resolved, ["connectivity test"])
    except EmbeddingError as exc:
        return {"ok": False, "message": str(exc), "dimension": None}
    dim = len(vecs[0]) if vecs and vecs[0] else 0
    return {"ok": True, "message": "连接成功", "dimension": dim}
