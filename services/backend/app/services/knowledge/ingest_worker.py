"""Async ingest worker for knowledge documents.

After upload_document writes the raw file to storage and creates a document row
with status=processing, this worker:
  1. Downloads the bytes from storage
  2. Extracts text (text_extractor)
  3. Chunks (chunker)
  4. Computes embeddings (embedding service, best-effort)
  5. Inserts chunk rows
  6. Marks document ready/failed
  7. Publishes a kb_document_progress event for SSE subscribers

Uses asyncio.create_task + a module-level set to prevent GC. Backend restart
mid-ingest leaves doc as status=processing → recover_stale_ingests() called at
startup re-schedules them.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Coroutine

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BadRequestError
from app.models.base import not_deleted
from app.models.knowledge import (
    KbDocumentStatus,
    KbIngestPhase,
    KnowledgeBase,
    KnowledgeChunk,
    KnowledgeDocument,
)
from app.services import storage_service
from app.services.k8s.event_bus import event_bus
from app.services.knowledge import chunker, embedding, text_extractor
from app.services.knowledge.embedding import EmbeddingError

logger = logging.getLogger(__name__)


# Prevent created_task() futures from being GC'd before completion
_background_tasks: set[asyncio.Task] = set()

# Documents stuck in 'processing' older than this (and not currently in
# _background_tasks) are considered orphaned by a previous restart.
STALE_PROCESSING_THRESHOLD = timedelta(minutes=5)

# 每处理这么多分块发布一次进度（兼顾事件频率与展示粒度）
INGEST_PROGRESS_BATCH = 32


def schedule_ingest(coro: Coroutine) -> asyncio.Task:
    """Schedule an ingest coroutine, holding a strong ref so it isn't GC'd."""
    task = asyncio.create_task(coro)
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return task


async def ingest_document(document_id: str) -> None:
    """Process one document. Caller is responsible for the document already
    existing in DB with status='processing'.

    Opens its own AsyncSession to avoid sharing with the HTTP request.
    """
    from app.core.deps import async_session_factory

    async with async_session_factory() as db:
        doc = (await db.execute(
            select(KnowledgeDocument).where(
                KnowledgeDocument.id == document_id,
                not_deleted(KnowledgeDocument),
            )
        )).scalar_one_or_none()
        if doc is None:
            logger.warning("ingest_document: doc %s missing or deleted", document_id)
            return

        kb = (await db.execute(
            select(KnowledgeBase).where(
                KnowledgeBase.id == doc.kb_id,
                not_deleted(KnowledgeBase),
            )
        )).scalar_one_or_none()
        if kb is None:
            doc.status = KbDocumentStatus.failed.value
            doc.ingest_phase = KbIngestPhase.failed.value
            doc.error_message = "owner knowledge_base missing"
            await db.commit()
            _publish_progress(doc)
            return

        # 重跑时（restart 恢复 / 重新嵌入）先清空已有 chunk，保证幂等
        await db.execute(
            KnowledgeChunk.__table__.delete().where(
                KnowledgeChunk.document_id == doc.id,
            )
        )
        doc.processed_chunks = 0
        doc.total_chunks = 0
        doc.ingest_phase = KbIngestPhase.extracting.value
        await db.commit()
        _publish_progress(doc)

        try:
            content = await storage_service.download_raw(doc.source_uri)
        except Exception as exc:  # noqa: BLE001
            logger.exception("ingest_document: download failed doc=%s", document_id)
            doc.status = KbDocumentStatus.failed.value
            doc.ingest_phase = KbIngestPhase.failed.value
            doc.error_message = f"download failed: {exc}"[:512]
            await db.commit()
            _publish_progress(doc)
            return

        try:
            plain_text = text_extractor.extract(doc.mime_type, doc.title, content)
            doc.ingest_phase = KbIngestPhase.chunking.value
            await db.commit()
            _publish_progress(doc)

            # 文档级分段配置优先；未设置时回退 KB 级默认配置
            parse_cfg = chunker.parse_settings(doc.settings or kb.settings)
            chunk_specs = chunker.chunk(
                plain_text,
                parse_cfg["chunk_size"],
                parse_type=parse_cfg["parse_type"],
                chunk_overlap=parse_cfg["chunk_overlap"],
            )
            doc.total_chunks = len(chunk_specs)
            doc.ingest_phase = KbIngestPhase.embedding.value
            await db.commit()
            _publish_progress(doc)

            embed_err_msg: str | None = None
            embedded_count = 0
            for start in range(0, len(chunk_specs), INGEST_PROGRESS_BATCH):
                batch = chunk_specs[start:start + INGEST_PROGRESS_BATCH]
                embeddings: list[list[float] | None] = [None] * len(batch)
                # 一旦某批 embedding 失败则后续批次直接以 NULL 入库（统一 fallback）
                if embed_err_msg is None:
                    try:
                        vecs = await embedding.embed_batch(
                            db, [txt for (_o, txt, _c) in batch],
                            model=kb.embedding_model, dimensions=kb.embedding_dim,
                            # 同上：一批失败就整篇 NULL，必须真去调一次
                            respect_cooldown=False,
                        )
                        if len(vecs) == len(batch):
                            embeddings = vecs  # type: ignore[assignment]
                            # 回填实际维度（未显式配置时按首条向量长度记录）
                            if kb.embedding_dim is None and vecs and vecs[0]:
                                kb.embedding_dim = len(vecs[0])
                    except EmbeddingError as emb_err:
                        logger.warning(
                            "ingest_document: embedding failed (fallback to ILIKE) "
                            "doc=%s err=%s", document_id, emb_err,
                        )
                        embed_err_msg = f"embedding failed: {emb_err}"[:512]

                db.add_all([
                    KnowledgeChunk(
                        document_id=doc.id, ordinal=ord_, text=txt, char_count=cnt,
                        embedding=embeddings[i],
                    )
                    for i, (ord_, txt, cnt) in enumerate(batch)
                ])
                embedded_count += sum(1 for e in embeddings if e is not None)
                doc.processed_chunks = start + len(batch)
                await db.commit()
                _publish_progress(doc, embedded_chunks=embedded_count)

            doc.status = KbDocumentStatus.ready.value
            doc.ingest_phase = KbIngestPhase.done.value
            doc.error_message = embed_err_msg  # embedding 失败时保留提示，否则清空
            await db.commit()
            await db.refresh(doc)
            _publish_progress(doc, embedded_chunks=embedded_count)
        except BadRequestError as br_err:
            # 不支持的 MIME 等
            await _mark_failed(db, document_id, str(br_err.message)[:512])
        except Exception as exc:  # noqa: BLE001
            logger.exception("ingest_document: extract/chunk failed doc=%s", document_id)
            await _mark_failed(
                db, document_id, f"{type(exc).__name__}: {exc}"[:512],
            )


async def _mark_failed(db: AsyncSession, document_id: str, message: str) -> None:
    """把文档标记为 failed。

    入库过程中的异常（尤其是 commit 时报错）会让 Session 进入 needs-rollback
    状态，必须先 rollback 才能继续用同一 Session 写库，否则后续操作会抛
    PendingRollbackError 掩盖真实错误。
    """
    await db.rollback()
    doc = (await db.execute(
        select(KnowledgeDocument).where(
            KnowledgeDocument.id == document_id,
            not_deleted(KnowledgeDocument),
        )
    )).scalar_one_or_none()
    if doc is None:
        return
    # 失败文档不保留半成品 chunk
    await db.execute(
        KnowledgeChunk.__table__.delete().where(
            KnowledgeChunk.document_id == document_id,
        )
    )
    doc.status = KbDocumentStatus.failed.value
    doc.ingest_phase = KbIngestPhase.failed.value
    doc.processed_chunks = 0
    doc.error_message = message
    await db.commit()
    _publish_progress(doc)


def _publish_progress(
    doc: KnowledgeDocument, embedded_chunks: int | None = None,
) -> None:
    """Broadcast a kb_document_progress event for SSE subscribers."""
    event_bus.publish(
        "kb_document_progress",
        {
            "document_id": doc.id,
            "kb_id": doc.kb_id,
            "status": doc.status,
            "ingest_phase": doc.ingest_phase,
            "processed_chunks": doc.processed_chunks,
            "total_chunks": doc.total_chunks,
            "chunk_count": doc.processed_chunks,
            "embedded_chunks": (
                embedded_chunks if embedded_chunks is not None
                else doc.processed_chunks
            ),
            "error_message": doc.error_message,
        },
    )


async def recover_stale_ingests() -> None:
    """At backend startup: find docs stuck in 'processing' and re-schedule them.

    Only documents older than STALE_PROCESSING_THRESHOLD are considered, so an
    in-flight task isn't double-scheduled.
    """
    from app.core.deps import async_session_factory

    cutoff = datetime.now(timezone.utc) - STALE_PROCESSING_THRESHOLD
    async with async_session_factory() as db:
        result = await db.execute(
            select(KnowledgeDocument.id).where(
                KnowledgeDocument.status == KbDocumentStatus.processing.value,
                KnowledgeDocument.updated_at < cutoff,
                not_deleted(KnowledgeDocument),
            )
        )
        ids = [row[0] for row in result.all()]

    for doc_id in ids:
        logger.info("recover_stale_ingests: re-scheduling doc=%s", doc_id)
        schedule_ingest(ingest_document(doc_id))
