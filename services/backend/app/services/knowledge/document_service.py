"""Document upload, listing, deletion and search."""

from __future__ import annotations

import hashlib
import logging
import uuid

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BadRequestError, NotFoundError
from app.models.base import not_deleted
from app.models.knowledge import (
    KbDocumentStatus,
    KbIngestPhase,
    KnowledgeBase,
    KnowledgeChunk,
    KnowledgeDocument,
)
from app.schemas.knowledge import (
    ChunkPreviewItem,
    ChunkPreviewResult,
    DocumentParseConfig,
    KnowledgeChunkCreate,
    KnowledgeChunkInfo,
    KnowledgeChunkListResult,
    KnowledgeChunkUpdate,
    KnowledgeDocumentInfo,
    KnowledgeDocumentListItem,
    KnowledgeSearchHit,
    KnowledgeSearchResult,
)
from app.services import storage_service, text_match
from app.services.knowledge import (
    chunker,
    embedding,
    ingest_worker,
    rerank,
    text_extractor,
)
from app.services.knowledge.embedding import EmbeddingError
from app.services.knowledge.rerank import RerankError

logger = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 200 * 1024 * 1024  # 200 MB（M2 异步入库后允许更大）
SNIPPET_HALF_WINDOW = 80


async def _chunk_count(db: AsyncSession, document_id: str) -> int:
    total, _embedded = await _chunk_counts(db, document_id)
    return total


async def _chunk_counts(db: AsyncSession, document_id: str) -> tuple[int, int]:
    """返回 (分块总数, 已嵌入分块数)。embedded < total 表示嵌入未完成。"""
    result = await db.execute(
        select(
            func.count(KnowledgeChunk.id),
            func.count(KnowledgeChunk.embedding),
        ).where(KnowledgeChunk.document_id == document_id)
    )
    row = result.one()
    return int(row[0] or 0), int(row[1] or 0)


def _to_info(
    doc: KnowledgeDocument,
    chunk_count: int,
    embedded_chunks: int = 0,
    kb_settings: dict | None = None,
) -> KnowledgeDocumentInfo:
    # 文档级分段配置优先；未设置时回退知识库默认
    parse_cfg = chunker.parse_settings(doc.settings or kb_settings)
    return KnowledgeDocumentInfo(
        id=doc.id,
        kb_id=doc.kb_id,
        title=doc.title,
        mime_type=doc.mime_type,
        size_bytes=doc.size_bytes,
        status=doc.status,  # type: ignore[arg-type]
        ingest_phase=doc.ingest_phase,  # type: ignore[arg-type]
        processed_chunks=doc.processed_chunks,
        total_chunks=doc.total_chunks,
        error_message=doc.error_message,
        chunk_count=chunk_count,
        embedded_chunks=embedded_chunks,
        parse_type=parse_cfg["parse_type"],
        chunk_size=parse_cfg["chunk_size"],
        chunk_overlap=parse_cfg["chunk_overlap"],
        parse_config_overridden=doc.settings is not None,
        created_by=doc.created_by,
        created_at=doc.created_at,
        updated_at=doc.updated_at,
    )


def _to_list_item(
    doc: KnowledgeDocument,
    chunk_count: int,
    embedded_chunks: int = 0,
    kb_settings: dict | None = None,
) -> KnowledgeDocumentListItem:
    parse_cfg = chunker.parse_settings(doc.settings or kb_settings)
    return KnowledgeDocumentListItem(
        id=doc.id,
        kb_id=doc.kb_id,
        title=doc.title,
        mime_type=doc.mime_type,
        size_bytes=doc.size_bytes,
        status=doc.status,  # type: ignore[arg-type]
        ingest_phase=doc.ingest_phase,  # type: ignore[arg-type]
        processed_chunks=doc.processed_chunks,
        total_chunks=doc.total_chunks,
        chunk_count=chunk_count,
        embedded_chunks=embedded_chunks,
        error_message=doc.error_message,
        parse_type=parse_cfg["parse_type"],
        chunk_size=parse_cfg["chunk_size"],
        chunk_overlap=parse_cfg["chunk_overlap"],
        parse_config_overridden=doc.settings is not None,
        created_at=doc.created_at,
    )


async def _ensure_kb(db: AsyncSession, kb_id: str) -> KnowledgeBase:
    result = await db.execute(
        select(KnowledgeBase).where(
            KnowledgeBase.id == kb_id, not_deleted(KnowledgeBase),
        )
    )
    kb = result.scalar_one_or_none()
    if kb is None:
        raise NotFoundError("知识库不存在", "errors.knowledge.kb_not_found")
    return kb


async def upload_document(
    db: AsyncSession,
    kb_id: str,
    user_id: str,
    filename: str,
    mime_type: str | None,
    content: bytes,
    parse_config: DocumentParseConfig | None = None,
) -> KnowledgeDocumentInfo:
    """同步部分：校验 + 落存储 + 创建 document(status=processing)。
    异步部分：调度 ingest_worker.ingest_document 在后台抽文本 / 切片 / 嵌入 / 插 chunk。

    HTTP 调用立即返回 DocumentInfo (status=processing)；前端通过 SSE
    /knowledge-bases/{kb_id}/events 或定时刷新观察 status → ready/failed。
    """
    kb = await _ensure_kb(db, kb_id)

    if not content:
        raise BadRequestError("上传文件为空", "errors.knowledge.empty_file")
    if len(content) > MAX_UPLOAD_BYTES:
        raise BadRequestError(
            f"文件超过上限 {MAX_UPLOAD_BYTES // (1024 * 1024)}MB",
            "errors.knowledge.file_too_large",
        )

    canonical_mime = text_extractor.normalize_mime(mime_type, filename)
    content_hash = hashlib.sha256(content).hexdigest()

    # 重复内容直接返回已有文档（idempotent upload）
    existing = (await db.execute(
        select(KnowledgeDocument).where(
            KnowledgeDocument.kb_id == kb_id,
            KnowledgeDocument.content_hash == content_hash,
            not_deleted(KnowledgeDocument),
        )
    )).scalar_one_or_none()
    if existing is not None:
        total, embedded = await _chunk_counts(db, existing.id)
        return _to_info(existing, total, embedded, kb_settings=kb.settings)

    storage_key = f"knowledge/{kb_id}/{uuid.uuid4().hex}/{filename}"
    await storage_service.upload_raw(storage_key, content)

    doc = KnowledgeDocument(
        kb_id=kb_id,
        title=filename,
        source_uri=storage_key,
        content_hash=content_hash,
        mime_type=canonical_mime,
        size_bytes=len(content),
        status=KbDocumentStatus.processing.value,
        # 上传向导第 2 步设定的文档级分段配置；为空则入库时回退 KB 默认
        settings=parse_config.model_dump() if parse_config else None,
        created_by=user_id,
    )
    db.add(doc)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        # 罕见竞争：另一请求已写入；返回 409 让客户端重查
        raise BadRequestError(
            "文档已存在或写入失败", "errors.knowledge.write_conflict",
        ) from exc

    await db.commit()
    await db.refresh(doc)

    # 异步入库（HTTP 请求立即返回；后台 worker 抽文本 / 切片 / 嵌入 / 写 chunk）
    ingest_worker.schedule_ingest(ingest_worker.ingest_document(doc.id))

    return _to_info(doc, 0, kb_settings=kb.settings)


async def retry_failed_document(
    db: AsyncSession, document_id: str,
) -> KnowledgeDocumentInfo:
    """手动重新嵌入文档：清空 chunks、重置 status 为 processing 并重新调度入库。

    适用于失败重试、长期卡 processing 的恢复，以及对已就绪文档的主动重嵌
    （如更换模型后单篇重做），因此不限制原始 status。
    """
    doc = (await db.execute(
        select(KnowledgeDocument).where(
            KnowledgeDocument.id == document_id,
            not_deleted(KnowledgeDocument),
        )
    )).scalar_one_or_none()
    if doc is None:
        raise NotFoundError("文档不存在", "errors.knowledge.document_not_found")
    kb = await _ensure_kb(db, doc.kb_id)
    # 清理已生成的 chunks（如有）以保证幂等
    await db.execute(
        KnowledgeChunk.__table__.delete().where(
            KnowledgeChunk.document_id == document_id,
        )
    )
    doc.status = KbDocumentStatus.processing.value
    doc.ingest_phase = KbIngestPhase.pending.value
    doc.processed_chunks = 0
    doc.total_chunks = 0
    doc.error_message = None
    await db.commit()
    await db.refresh(doc)
    ingest_worker.schedule_ingest(ingest_worker.ingest_document(doc.id))
    return _to_info(doc, 0, kb_settings=kb.settings)


async def reembed_kb_documents(db: AsyncSession, kb_id: str) -> int:
    """重新嵌入知识库下全部文档：清空 chunks、重置为 processing 并逐篇调度入库。

    用于知识库切换 embedding 模型后，让旧向量按新模型/维度全量重算。
    返回触发的文档数。
    """
    doc_ids = [
        row[0] for row in (await db.execute(
            select(KnowledgeDocument.id).where(
                KnowledgeDocument.kb_id == kb_id,
                not_deleted(KnowledgeDocument),
            )
        )).all()
    ]
    if not doc_ids:
        return 0
    await db.execute(
        KnowledgeChunk.__table__.delete().where(
            KnowledgeChunk.document_id.in_(doc_ids),
        )
    )
    await db.execute(
        KnowledgeDocument.__table__.update()
        .where(KnowledgeDocument.id.in_(doc_ids))
        .values(
            status=KbDocumentStatus.processing.value,
            ingest_phase=KbIngestPhase.pending.value,
            processed_chunks=0,
            total_chunks=0,
            error_message=None,
        )
    )
    await db.commit()
    for doc_id in doc_ids:
        ingest_worker.schedule_ingest(ingest_worker.ingest_document(doc_id))
    return len(doc_ids)


async def list_documents(
    db: AsyncSession, kb_id: str, page: int = 1, page_size: int = 50,
) -> tuple[list[KnowledgeDocumentListItem], int]:
    kb = await _ensure_kb(db, kb_id)
    page = max(1, page)
    page_size = min(max(1, page_size), 200)

    total_row = await db.execute(
        select(func.count(KnowledgeDocument.id)).where(
            KnowledgeDocument.kb_id == kb_id, not_deleted(KnowledgeDocument),
        )
    )
    total = int(total_row.scalar_one() or 0)

    result = await db.execute(
        select(KnowledgeDocument)
        .where(KnowledgeDocument.kb_id == kb_id, not_deleted(KnowledgeDocument))
        .order_by(KnowledgeDocument.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    items: list[KnowledgeDocumentListItem] = []
    for doc in result.scalars().all():
        c_total, c_embedded = await _chunk_counts(db, doc.id)
        items.append(_to_list_item(doc, c_total, c_embedded, kb_settings=kb.settings))
    return items, total


async def get_document(db: AsyncSession, doc_id: str) -> KnowledgeDocumentInfo:
    result = await db.execute(
        select(KnowledgeDocument).where(
            KnowledgeDocument.id == doc_id, not_deleted(KnowledgeDocument),
        )
    )
    doc = result.scalar_one_or_none()
    if doc is None:
        raise NotFoundError("文档不存在", "errors.knowledge.document_not_found")
    kb = await _ensure_kb(db, doc.kb_id)
    total, embedded = await _chunk_counts(db, doc.id)
    return _to_info(doc, total, embedded, kb_settings=kb.settings)


async def _require_document(
    db: AsyncSession, document_id: str,
) -> KnowledgeDocument:
    doc = (await db.execute(
        select(KnowledgeDocument).where(
            KnowledgeDocument.id == document_id,
            not_deleted(KnowledgeDocument),
        )
    )).scalar_one_or_none()
    if doc is None:
        raise NotFoundError("文档不存在", "errors.knowledge.document_not_found")
    return doc


# 分段预览最多返回的分块数；超出仅展示前 N 块，避免大文档刷屏
CHUNK_PREVIEW_LIMIT = 50


def _build_chunk_preview(
    plain_text: str, config: DocumentParseConfig,
) -> ChunkPreviewResult:
    specs = chunker.chunk(
        plain_text,
        config.chunk_size,
        parse_type=config.parse_type,
        chunk_overlap=config.chunk_overlap,
    )
    items = [
        ChunkPreviewItem(ordinal=ordinal, text=text, char_count=char_count)
        for ordinal, text, char_count in specs[:CHUNK_PREVIEW_LIMIT]
    ]
    return ChunkPreviewResult(
        items=items,
        total=len(specs),
        truncated=len(specs) > CHUNK_PREVIEW_LIMIT,
    )


async def preview_document_chunks(
    db: AsyncSession, document_id: str, config: DocumentParseConfig,
) -> ChunkPreviewResult:
    """按给定分段配置对已上传文档的原文件试切片，仅预览不落库。"""
    doc = await _require_document(db, document_id)
    try:
        content = await storage_service.download_raw(doc.source_uri)
        plain_text = text_extractor.extract(doc.mime_type, doc.title, content)
    except Exception as exc:  # noqa: BLE001
        logger.warning("chunk preview extract failed doc=%s err=%s", document_id, exc)
        raise BadRequestError(
            "文档内容抽取失败，无法预览分段",
            "errors.knowledge.preview_extract_failed",
        ) from exc
    return _build_chunk_preview(plain_text, config)


def preview_chunks_from_content(
    filename: str, mime_type: str | None, content: bytes,
    config: DocumentParseConfig,
) -> ChunkPreviewResult:
    """对尚未入库的上传文件按分段配置试切片，供上传向导预览使用。"""
    canonical_mime = text_extractor.normalize_mime(mime_type, filename)
    try:
        plain_text = text_extractor.extract(canonical_mime, filename, content)
    except Exception as exc:  # noqa: BLE001
        logger.warning("chunk preview extract failed file=%s err=%s", filename, exc)
        raise BadRequestError(
            "文档内容抽取失败，无法预览分段",
            "errors.knowledge.preview_extract_failed",
        ) from exc
    return _build_chunk_preview(plain_text, config)


async def rechunk_document(
    db: AsyncSession, document_id: str, config: DocumentParseConfig,
) -> KnowledgeDocumentInfo:
    """保存文档级分段配置并清空 chunk、重新调度入库（重新切分 + 嵌入）。"""
    doc = await _require_document(db, document_id)
    kb = await _ensure_kb(db, doc.kb_id)
    doc.settings = config.model_dump()
    await db.execute(
        KnowledgeChunk.__table__.delete().where(
            KnowledgeChunk.document_id == document_id,
        )
    )
    doc.status = KbDocumentStatus.processing.value
    doc.ingest_phase = KbIngestPhase.pending.value
    doc.processed_chunks = 0
    doc.total_chunks = 0
    doc.error_message = None
    await db.commit()
    await db.refresh(doc)
    ingest_worker.schedule_ingest(ingest_worker.ingest_document(doc.id))
    return _to_info(doc, 0, kb_settings=kb.settings)


async def list_document_chunks(
    db: AsyncSession, doc_id: str, page: int = 1, page_size: int = 50,
) -> KnowledgeChunkListResult:
    """分页返回文档的分段（chunk）详情，按 ordinal 升序。"""
    doc = (await db.execute(
        select(KnowledgeDocument).where(
            KnowledgeDocument.id == doc_id, not_deleted(KnowledgeDocument),
        )
    )).scalar_one_or_none()
    if doc is None:
        raise NotFoundError("文档不存在", "errors.knowledge.document_not_found")

    page = max(1, page)
    page_size = min(max(1, page_size), 200)
    total = await _chunk_count(db, doc_id)

    rows = (await db.execute(
        select(KnowledgeChunk)
        .where(KnowledgeChunk.document_id == doc_id)
        .order_by(KnowledgeChunk.ordinal)
        .offset((page - 1) * page_size)
        .limit(page_size)
    )).scalars().all()

    items = [
        KnowledgeChunkInfo(
            id=c.id,
            ordinal=c.ordinal,
            text=c.text,
            char_count=c.char_count,
            has_embedding=c.embedding is not None,
            enabled=c.enabled,
        )
        for c in rows
    ]
    return KnowledgeChunkListResult(
        document_id=doc_id, items=items, total=total,
        page=page, page_size=page_size,
    )


def _chunk_to_info(c: KnowledgeChunk) -> KnowledgeChunkInfo:
    return KnowledgeChunkInfo(
        id=c.id,
        ordinal=c.ordinal,
        text=c.text,
        char_count=c.char_count,
        has_embedding=c.embedding is not None,
        enabled=c.enabled,
    )


async def _get_chunk_in_document(
    db: AsyncSession, document_id: str, chunk_id: str,
) -> KnowledgeChunk:
    chunk = (await db.execute(
        select(KnowledgeChunk).where(
            KnowledgeChunk.id == chunk_id,
            KnowledgeChunk.document_id == document_id,
        )
    )).scalar_one_or_none()
    if chunk is None:
        raise NotFoundError("分段不存在", "errors.knowledge.chunk_not_found")
    return chunk


async def _embed_chunk_text(
    db: AsyncSession, kb: KnowledgeBase, text: str,
) -> list[float] | None:
    """为单个 chunk 文本生成 embedding；失败返回 None（检索可降级 ILIKE）。"""
    try:
        vecs = await embedding.embed_batch(
            db, [text],
            model=kb.embedding_model, dimensions=kb.embedding_dim,
            # 入库只此一次，失败即永久 NULL 向量：不能被检索链路踩出来的冷却拦下
            respect_cooldown=False,
        )
    except EmbeddingError as exc:
        logger.info("knowledge: chunk embed failed kb=%s err=%s", kb.id, exc)
        return None
    if vecs and vecs[0]:
        if kb.embedding_dim is None:
            kb.embedding_dim = len(vecs[0])
        return vecs[0]
    return None


async def create_chunk(
    db: AsyncSession, kb: KnowledgeBase, document_id: str, data: KnowledgeChunkCreate,
) -> KnowledgeChunkInfo:
    """手动新增分段，追加到文档末尾并即时嵌入。"""
    doc = await get_document(db, document_id)
    if doc.kb_id != kb.id:
        raise NotFoundError("文档不存在", "errors.knowledge.document_not_found")
    text = data.text.strip()
    if not text:
        raise BadRequestError("分段内容为空", "errors.knowledge.empty_chunk")
    max_ord = (await db.execute(
        select(func.max(KnowledgeChunk.ordinal)).where(
            KnowledgeChunk.document_id == document_id,
        )
    )).scalar_one_or_none()
    chunk = KnowledgeChunk(
        document_id=document_id,
        ordinal=(max_ord + 1) if max_ord is not None else 0,
        text=text,
        char_count=len(text),
        embedding=await _embed_chunk_text(db, kb, text),
    )
    db.add(chunk)
    await db.commit()
    await db.refresh(chunk)
    return _chunk_to_info(chunk)


async def update_chunk(
    db: AsyncSession,
    kb: KnowledgeBase,
    document_id: str,
    chunk_id: str,
    data: KnowledgeChunkUpdate,
) -> KnowledgeChunkInfo:
    """编辑分段文本（触发重新嵌入）或启停状态。"""
    chunk = await _get_chunk_in_document(db, document_id, chunk_id)
    if data.text is not None:
        text = data.text.strip()
        if not text:
            raise BadRequestError("分段内容为空", "errors.knowledge.empty_chunk")
        if text != chunk.text:
            chunk.text = text
            chunk.char_count = len(text)
            chunk.embedding = await _embed_chunk_text(db, kb, text)
    if data.enabled is not None:
        chunk.enabled = data.enabled
    await db.commit()
    await db.refresh(chunk)
    return _chunk_to_info(chunk)


async def delete_chunk(
    db: AsyncSession, document_id: str, chunk_id: str,
) -> None:
    chunk = await _get_chunk_in_document(db, document_id, chunk_id)
    await db.execute(
        KnowledgeChunk.__table__.delete().where(KnowledgeChunk.id == chunk.id)
    )
    await db.commit()


async def read_document_file(
    db: AsyncSession, doc_id: str,
) -> tuple[bytes, str, str]:
    """读取文档原始文件，返回 (内容字节, 文件名, MIME)。供下载接口使用。"""
    result = await db.execute(
        select(KnowledgeDocument).where(
            KnowledgeDocument.id == doc_id, not_deleted(KnowledgeDocument),
        )
    )
    doc = result.scalar_one_or_none()
    if doc is None:
        raise NotFoundError("文档不存在", "errors.knowledge.document_not_found")
    content = await storage_service.download_raw(doc.source_uri)
    return content, doc.title, doc.mime_type


async def delete_document(db: AsyncSession, doc_id: str) -> None:
    result = await db.execute(
        select(KnowledgeDocument).where(
            KnowledgeDocument.id == doc_id, not_deleted(KnowledgeDocument),
        )
    )
    doc = result.scalar_one_or_none()
    if doc is None:
        raise NotFoundError("文档不存在", "errors.knowledge.document_not_found")
    doc.soft_delete()
    await db.commit()


# CJK 近似分词与覆盖率打分与智能体分诊、消息路由同源，统一在 text_match 维护。
_tokenize_query = text_match.tokenize
_keyword_score = text_match.coverage_score


def _make_snippet(chunk_text: str, terms: list[str]) -> str:
    """截取以首个命中词为中心的高亮片段；无命中时回退到分块开头。"""
    lowered = chunk_text.lower()
    idx = -1
    hit_len = 0
    for t in terms:
        j = lowered.find(t)
        if j >= 0 and (idx < 0 or j < idx):
            idx = j
            hit_len = len(t)
    if idx < 0:
        return chunk_text[: SNIPPET_HALF_WINDOW * 2]
    start = max(0, idx - SNIPPET_HALF_WINDOW)
    end = min(len(chunk_text), idx + hit_len + SNIPPET_HALF_WINDOW)
    snippet = chunk_text[start:end]
    if start > 0:
        snippet = "…" + snippet
    if end < len(chunk_text):
        snippet = snippet + "…"
    return snippet


async def _ilike_search(
    db: AsyncSession, kb_id: str, query: str, limit: int,
) -> list[KnowledgeSearchHit]:
    """关键词召回（分词后任一词 OR 匹配），保留为 fallback。"""
    terms = _tokenize_query(query)
    if not terms:
        return []
    stmt = (
        select(
            KnowledgeChunk.id,
            KnowledgeChunk.ordinal,
            KnowledgeChunk.text,
            KnowledgeDocument.id,
            KnowledgeDocument.title,
        )
        .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id)
        .where(
            KnowledgeDocument.kb_id == kb_id,
            not_deleted(KnowledgeDocument),
            KnowledgeDocument.status == KbDocumentStatus.ready.value,
            KnowledgeChunk.enabled.is_(True),
            or_(*[KnowledgeChunk.text.ilike(f"%{t}%") for t in terms]),
        )
        .order_by(KnowledgeChunk.ordinal)
        .limit(max(limit * 5, 50))
    )
    rows = (await db.execute(stmt)).all()
    hits: list[KnowledgeSearchHit] = []
    for chunk_id, ordinal, chunk_text, doc_id, doc_title in rows:
        score = _keyword_score(chunk_text, terms)
        if score == 0.0:
            continue
        hits.append(KnowledgeSearchHit(
            document_id=doc_id,
            document_title=doc_title,
            chunk_id=chunk_id,
            chunk_ordinal=ordinal,
            snippet=_make_snippet(chunk_text, terms),
            content=chunk_text,
            score=score,
            keyword_score=score,
            keyword_hit=True,
        ))
    hits.sort(key=lambda h: (-h.score, h.chunk_ordinal))
    return hits[:limit]


async def _vector_search(
    db: AsyncSession,
    kb_id: str,
    query: str,
    query_vec: list[float],
    candidate_k: int,
    vector_weight: float,
) -> list[KnowledgeSearchHit]:
    """向量召回 + 关键词加权。

    Strategy:
    - 取 candidate_k 个 cosine 候选
    - 综合 score = vector_weight*cosine + (1-vector_weight)*keyword_score
    """
    # cosine_distance: 0=完全相同；cosine_sim = 1 - cosine_distance
    distance_expr = KnowledgeChunk.embedding.cosine_distance(query_vec)  # type: ignore[union-attr]
    stmt = (
        select(
            KnowledgeChunk.id,
            KnowledgeChunk.ordinal,
            KnowledgeChunk.text,
            KnowledgeDocument.id,
            KnowledgeDocument.title,
            distance_expr.label("distance"),
        )
        .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id)
        .where(
            KnowledgeDocument.kb_id == kb_id,
            not_deleted(KnowledgeDocument),
            KnowledgeDocument.status == KbDocumentStatus.ready.value,
            KnowledgeChunk.enabled.is_(True),
            KnowledgeChunk.embedding.is_not(None),
            # 只比同维度的。KB 换过 embedding 模型之后表里会同时存着两代向量，而
            # pgvector 对维度不同的两个向量算距离直接报错 —— 不过滤的话整个检索
            # 500，而不是优雅地退回 ILIKE。全被滤掉时 vector_hits 为空，调用方
            # 已经会走 ILIKE 分支。
            func.vector_dims(KnowledgeChunk.embedding) == len(query_vec),
        )
        .order_by(distance_expr)
        .limit(candidate_k)
    )
    rows = (await db.execute(stmt)).all()

    terms = _tokenize_query(query)
    keyword_weight = 1.0 - vector_weight
    hits: list[KnowledgeSearchHit] = []
    for chunk_id, ordinal, chunk_text, doc_id, doc_title, distance in rows:
        cosine_sim = max(0.0, min(1.0, 1.0 - float(distance)))
        keyword_score = _keyword_score(chunk_text, terms)
        keyword_hit = keyword_score > 0.0
        score = round(
            vector_weight * cosine_sim + keyword_weight * keyword_score, 4,
        )
        hits.append(KnowledgeSearchHit(
            document_id=doc_id,
            document_title=doc_title,
            chunk_id=chunk_id,
            chunk_ordinal=ordinal,
            snippet=_make_snippet(chunk_text, terms),
            content=chunk_text,
            score=score,
            cosine_sim=round(cosine_sim, 4),
            keyword_score=round(keyword_score, 4),
            keyword_hit=keyword_hit,
        ))
    hits.sort(key=lambda h: (-h.score, h.chunk_ordinal))
    return hits


def _effective_score(hit: KnowledgeSearchHit) -> float:
    """rerank 启用时以 rerank_score 为准，否则用混合分。"""
    return hit.rerank_score if hit.rerank_score is not None else hit.score


def _apply_threshold(
    hits: list[KnowledgeSearchHit], threshold: float,
) -> list[KnowledgeSearchHit]:
    if threshold <= 0.0:
        return hits
    return [h for h in hits if _effective_score(h) >= threshold]


async def _rerank_hits(
    db: AsyncSession,
    rerank_model: str,
    query: str,
    hits: list[KnowledgeSearchHit],
) -> tuple[list[KnowledgeSearchHit], bool]:
    """对候选 hits 调 rerank 模型二次打分并按新分排序。

    返回 (hits, applied)。rerank 失败时 applied=False 且 hits 保持原序。
    """
    if not hits:
        return hits, False
    # rerank 需完整 chunk 文本，按 chunk_id 回查（snippet 已被截断）
    chunk_ids = [h.chunk_id for h in hits]
    rows = (await db.execute(
        select(KnowledgeChunk.id, KnowledgeChunk.text).where(
            KnowledgeChunk.id.in_(chunk_ids),
        )
    )).all()
    text_map = {cid: txt for cid, txt in rows}
    documents = [text_map.get(h.chunk_id, h.snippet) for h in hits]
    try:
        scores = await rerank.rerank(db, rerank_model, query, documents)
    except RerankError as exc:
        logger.info("knowledge: rerank unavailable, keep原排序 err=%s", exc)
        return hits, False
    for hit, score in zip(hits, scores):
        hit.rerank_score = round(float(score), 4)
    hits.sort(key=lambda h: (-(h.rerank_score or 0.0), h.chunk_ordinal))
    return hits, True


async def search(
    db: AsyncSession,
    kb_id: str,
    query: str,
    limit: int = 20,
    *,
    similarity_threshold: float = 0.0,
    vector_weight: float = 0.7,
    rerank_model: str | None = None,
    search_method: str = "hybrid",
) -> KnowledgeSearchResult:
    """按检索方式召回；默认混合（向量 + 关键词加权），不可用时回退纯 ILIKE。

    可调参数：
    - search_method: vector / full_text / hybrid
      · full_text → 强制走纯 ILIKE 关键词检索
      · vector    → 纯向量（vector_weight 收敛为 1.0）
      · hybrid    → 向量 + 关键词加权
    - similarity_threshold: 综合分低于此值的结果被过滤
    - vector_weight: 向量分量权重 [0,1]，关键词权重为 1-vector_weight（仅 hybrid）
    - rerank_model: 非空时对候选做二次重排，过滤/排序以 rerank 分为准

    fallback 路径（vector/hybrid 适用）：
    - 系统没配 LLM key → 纯 ILIKE
    - embedding 调用失败 → 纯 ILIKE
    - KB 内所有 chunk 的 embedding 都为 NULL（旧 KB 未回填）→ 纯 ILIKE
    """
    kb = await _ensure_kb(db, kb_id)
    query = (query or "").strip()
    if search_method not in ("vector", "full_text", "hybrid"):
        search_method = "hybrid"
    similarity_threshold = min(max(0.0, similarity_threshold), 1.0)
    vector_weight = 1.0 if search_method == "vector" else min(max(0.0, vector_weight), 1.0)
    rerank_model = (rerank_model or "").strip() or None
    if not query:
        return KnowledgeSearchResult(
            query=query, hits=[], mode="ilike",
            similarity_threshold=similarity_threshold,
            vector_weight=vector_weight,
        )
    limit = min(max(1, limit), 100)

    async def _result(
        hits: list[KnowledgeSearchHit], mode: str,
    ) -> KnowledgeSearchResult:
        applied_rerank: str | None = None
        if rerank_model and hits:
            hits, ok = await _rerank_hits(db, rerank_model, query, hits)
            if ok:
                applied_rerank = rerank_model
        return KnowledgeSearchResult(
            query=query,
            hits=_apply_threshold(hits, similarity_threshold)[:limit],
            mode=mode,
            similarity_threshold=similarity_threshold,
            vector_weight=vector_weight,
            rerank_model=applied_rerank,
        )

    # full_text：跳过向量路径，直接走关键词检索
    if search_method == "full_text":
        return await _result(await _ilike_search(db, kb_id, query, limit), "ilike")

    # 尝试向量路径（须与入库时同一模型/维度，否则向量不可比）
    try:
        query_vec = await embedding.embed_query(
            db, query,
            model=kb.embedding_model, dimensions=kb.embedding_dim,
        )
    except EmbeddingError as exc:
        logger.info(
            "knowledge: embedding unavailable, fallback to ILIKE kb=%s err=%s",
            kb_id, exc,
        )
        return await _result(await _ilike_search(db, kb_id, query, limit), "ilike")

    if not query_vec:
        return await _result(await _ilike_search(db, kb_id, query, limit), "ilike")

    vector_hits = await _vector_search(
        db, kb_id, query, query_vec, limit * 3, vector_weight,
    )
    if not vector_hits:
        # KB 全部 chunk 没 embedding（老数据）→ 退回 ILIKE
        return await _result(await _ilike_search(db, kb_id, query, limit), "ilike")

    return await _result(vector_hits, "hybrid")
