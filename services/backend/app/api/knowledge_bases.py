"""Knowledge base REST API — visibility-aware CRUD + search.

All routes mounted at `/api/v1/knowledge-bases`. Access裁决在 service 层完成：
list / get / search 走 read 权限，create / update / delete / upload / 删文档
走 write 权限。
"""

from __future__ import annotations

import asyncio
import logging
from urllib.parse import quote

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import Response, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import hooks
from app.core.deps import _get_current_user_or_agent_dep, get_db
from app.schemas.knowledge import (
    CHUNK_SIZE_DEFAULT,
    DocumentParseConfig,
    KnowledgeBaseCreate,
    KnowledgeBaseUpdate,
    KnowledgeChunkCreate,
    KnowledgeChunkUpdate,
    RetrievalConfig,
)
from app.services import project_service
from app.services.k8s.event_bus import event_bus
from app.services.knowledge import document_service, external_retrieval, kb_service

SSE_HEARTBEAT_INTERVAL = 25.0


logger = logging.getLogger(__name__)
router = APIRouter()


def _ok(data=None, message: str = "success"):
    return {"code": 0, "message": message, "data": data}


def _error(status_code: int, error_code: int, message_key: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"error_code": error_code, "message_key": message_key, "message": message},
    )


# ── KnowledgeBase CRUD ───────────────────────────────

@router.post("")
async def create_knowledge_base(
    data: KnowledgeBaseCreate,
    x_project_id: str | None = Header(None, alias="X-Project-Id"),
    user=Depends(_get_current_user_or_agent_dep()),
    db: AsyncSession = Depends(get_db),
):
    project_id = await project_service.resolve_project_id(
        db, user, x_project_id,
    )
    kb = await kb_service.create_kb(db, user, data, project_id=project_id)
    await hooks.emit(
        "operation_audit", action="knowledge_base.created",
        target_type="knowledge_base", target_id=kb.id,
        actor_id=user.id,
    )
    return _ok(kb.model_dump(mode="json"))


@router.get("")
async def list_knowledge_bases(
    x_project_id: str | None = Header(None, alias="X-Project-Id"),
    user=Depends(_get_current_user_or_agent_dep()),
    db: AsyncSession = Depends(get_db),
):
    project = await project_service.resolve_scope_project(
        db, user, x_project_id,
    )
    items = await kb_service.list_kbs(db, user, project=project)
    return _ok([i.model_dump(mode="json") for i in items])


@router.get("/{kb_id}")
async def get_knowledge_base(
    kb_id: str,
    user=Depends(_get_current_user_or_agent_dep()),
    db: AsyncSession = Depends(get_db),
):
    kb = await kb_service.get_kb(db, kb_id, user)
    return _ok(kb.model_dump(mode="json"))


@router.patch("/{kb_id}")
async def update_knowledge_base(
    kb_id: str,
    data: KnowledgeBaseUpdate,
    user=Depends(_get_current_user_or_agent_dep()),
    db: AsyncSession = Depends(get_db),
):
    kb = await kb_service.update_kb(db, kb_id, user, data)
    await hooks.emit(
        "operation_audit", action="knowledge_base.updated",
        target_type="knowledge_base", target_id=kb_id,
        actor_id=user.id,
    )
    return _ok(kb.model_dump(mode="json"))


@router.delete("/{kb_id}")
async def delete_knowledge_base(
    kb_id: str,
    user=Depends(_get_current_user_or_agent_dep()),
    db: AsyncSession = Depends(get_db),
):
    await kb_service.delete_kb(db, kb_id, user)
    await hooks.emit(
        "operation_audit", action="knowledge_base.deleted",
        target_type="knowledge_base", target_id=kb_id,
        actor_id=user.id,
    )
    return _ok(None)


# ── KnowledgeDocument CRUD ───────────────────────────

@router.post("/{kb_id}/documents")
async def upload_document(
    kb_id: str,
    file: UploadFile = File(...),
    # 上传向导第 2 步的文档级分段配置；三者同时提供时生效，否则用 KB 默认
    parse_type: str | None = Form(None),
    chunk_size: int | None = Form(None),
    chunk_overlap: int | None = Form(None),
    user=Depends(_get_current_user_or_agent_dep()),
    db: AsyncSession = Depends(get_db),
):
    kb = await kb_service.require_kb_for_write(db, kb_id, user)
    if kb.provider == "external":
        raise _error(
            400, 40000,
            "errors.knowledge.external_kb_no_documents",
            "外部知识库不支持文档管理",
        )
    parse_config = (
        DocumentParseConfig(
            parse_type=parse_type,  # type: ignore[arg-type]
            chunk_size=chunk_size if chunk_size is not None else CHUNK_SIZE_DEFAULT,
            chunk_overlap=chunk_overlap if chunk_overlap is not None else 0,
        )
        if parse_type is not None
        else None
    )
    content = await file.read()
    doc = await document_service.upload_document(
        db, kb_id, user.id,
        filename=file.filename or "untitled",
        mime_type=file.content_type,
        content=content,
        parse_config=parse_config,
    )
    await hooks.emit(
        "operation_audit", action="knowledge_document.uploaded",
        target_type="knowledge_document", target_id=doc.id,
        actor_id=user.id,
    )
    return _ok(doc.model_dump(mode="json"))


@router.post("/{kb_id}/chunk-preview")
async def preview_upload_chunks(
    kb_id: str,
    file: UploadFile = File(...),
    parse_type: str = Form("general"),
    chunk_size: int = Form(CHUNK_SIZE_DEFAULT),
    chunk_overlap: int = Form(0),
    user=Depends(_get_current_user_or_agent_dep()),
    db: AsyncSession = Depends(get_db),
):
    """上传向导分段预览：对尚未入库的文件按配置试切片，不落库。"""
    kb = await kb_service.require_kb_for_read(db, kb_id, user)
    if kb.provider == "external":
        raise _error(
            400, 40000,
            "errors.knowledge.external_kb_no_documents",
            "外部知识库不支持文档管理",
        )
    config = DocumentParseConfig(
        parse_type=parse_type,  # type: ignore[arg-type]
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
    )
    content = await file.read()
    result = document_service.preview_chunks_from_content(
        file.filename or "untitled", file.content_type, content, config,
    )
    return _ok(result.model_dump(mode="json"))


@router.get("/{kb_id}/documents")
async def list_documents(
    kb_id: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    user=Depends(_get_current_user_or_agent_dep()),
    db: AsyncSession = Depends(get_db),
):
    await kb_service.require_kb_for_read(db, kb_id, user)
    items, total = await document_service.list_documents(db, kb_id, page, page_size)
    return {
        "code": 0,
        "message": "success",
        "data": [i.model_dump(mode="json") for i in items],
        "pagination": {"page": page, "page_size": page_size, "total": total},
    }


@router.get("/{kb_id}/documents/{document_id}")
async def get_document(
    kb_id: str,
    document_id: str,
    user=Depends(_get_current_user_or_agent_dep()),
    db: AsyncSession = Depends(get_db),
):
    await kb_service.require_kb_for_read(db, kb_id, user)
    doc = await document_service.get_document(db, document_id)
    if doc.kb_id != kb_id:
        raise _error(404, 40400, "errors.knowledge.document_not_found", "文档不存在")
    return _ok(doc.model_dump(mode="json"))


@router.get("/{kb_id}/documents/{document_id}/chunks")
async def list_document_chunks(
    kb_id: str,
    document_id: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    user=Depends(_get_current_user_or_agent_dep()),
    db: AsyncSession = Depends(get_db),
):
    await kb_service.require_kb_for_read(db, kb_id, user)
    doc = await document_service.get_document(db, document_id)
    if doc.kb_id != kb_id:
        raise _error(404, 40400, "errors.knowledge.document_not_found", "文档不存在")
    result = await document_service.list_document_chunks(
        db, document_id, page, page_size,
    )
    return _ok(result.model_dump(mode="json"))


@router.post("/{kb_id}/documents/{document_id}/chunks")
async def create_chunk(
    kb_id: str,
    document_id: str,
    data: KnowledgeChunkCreate,
    user=Depends(_get_current_user_or_agent_dep()),
    db: AsyncSession = Depends(get_db),
):
    kb = await kb_service.require_kb_for_write(db, kb_id, user)
    doc = await document_service.get_document(db, document_id)
    if doc.kb_id != kb_id:
        raise _error(404, 40400, "errors.knowledge.document_not_found", "文档不存在")
    info = await document_service.create_chunk(db, kb, document_id, data)
    await hooks.emit(
        "operation_audit", action="knowledge_chunk.created",
        target_type="knowledge_chunk", target_id=info.id,
        actor_id=user.id,
    )
    return _ok(info.model_dump(mode="json"))


@router.patch("/{kb_id}/documents/{document_id}/chunks/{chunk_id}")
async def update_chunk(
    kb_id: str,
    document_id: str,
    chunk_id: str,
    data: KnowledgeChunkUpdate,
    user=Depends(_get_current_user_or_agent_dep()),
    db: AsyncSession = Depends(get_db),
):
    kb = await kb_service.require_kb_for_write(db, kb_id, user)
    doc = await document_service.get_document(db, document_id)
    if doc.kb_id != kb_id:
        raise _error(404, 40400, "errors.knowledge.document_not_found", "文档不存在")
    info = await document_service.update_chunk(db, kb, document_id, chunk_id, data)
    await hooks.emit(
        "operation_audit", action="knowledge_chunk.updated",
        target_type="knowledge_chunk", target_id=chunk_id,
        actor_id=user.id,
    )
    return _ok(info.model_dump(mode="json"))


@router.delete("/{kb_id}/documents/{document_id}/chunks/{chunk_id}")
async def delete_chunk(
    kb_id: str,
    document_id: str,
    chunk_id: str,
    user=Depends(_get_current_user_or_agent_dep()),
    db: AsyncSession = Depends(get_db),
):
    await kb_service.require_kb_for_write(db, kb_id, user)
    doc = await document_service.get_document(db, document_id)
    if doc.kb_id != kb_id:
        raise _error(404, 40400, "errors.knowledge.document_not_found", "文档不存在")
    await document_service.delete_chunk(db, document_id, chunk_id)
    await hooks.emit(
        "operation_audit", action="knowledge_chunk.deleted",
        target_type="knowledge_chunk", target_id=chunk_id,
        actor_id=user.id,
    )
    return _ok(None)


@router.delete("/{kb_id}/documents/{document_id}")
async def delete_document(
    kb_id: str,
    document_id: str,
    user=Depends(_get_current_user_or_agent_dep()),
    db: AsyncSession = Depends(get_db),
):
    await kb_service.require_kb_for_write(db, kb_id, user)
    doc = await document_service.get_document(db, document_id)
    if doc.kb_id != kb_id:
        raise _error(404, 40400, "errors.knowledge.document_not_found", "文档不存在")
    await document_service.delete_document(db, document_id)
    await hooks.emit(
        "operation_audit", action="knowledge_document.deleted",
        target_type="knowledge_document", target_id=document_id,
        actor_id=user.id,
    )
    return _ok(None)


@router.get("/{kb_id}/documents/{document_id}/download")
async def download_document(
    kb_id: str,
    document_id: str,
    user=Depends(_get_current_user_or_agent_dep()),
    db: AsyncSession = Depends(get_db),
):
    await kb_service.require_kb_for_read(db, kb_id, user)
    doc = await document_service.get_document(db, document_id)
    if doc.kb_id != kb_id:
        raise _error(404, 40400, "errors.knowledge.document_not_found", "文档不存在")
    content, filename, mime_type = await document_service.read_document_file(
        db, document_id,
    )
    encoded = quote(filename)
    return Response(
        content=content,
        media_type=mime_type or "application/octet-stream",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{encoded}",
        },
    )


# ── Document retry / events ──────────────────────────

@router.post("/{kb_id}/documents/{document_id}/retry")
async def retry_document(
    kb_id: str,
    document_id: str,
    user=Depends(_get_current_user_or_agent_dep()),
    db: AsyncSession = Depends(get_db),
):
    await kb_service.require_kb_for_write(db, kb_id, user)
    doc = await document_service.get_document(db, document_id)
    if doc.kb_id != kb_id:
        raise _error(404, 40400, "errors.knowledge.document_not_found", "文档不存在")
    info = await document_service.retry_failed_document(db, document_id)
    await hooks.emit(
        "operation_audit", action="knowledge_document.retried",
        target_type="knowledge_document", target_id=document_id,
        actor_id=user.id,
    )
    return _ok(info.model_dump(mode="json"))


# ── Document chunk preview / re-chunk ────────────────

@router.post("/{kb_id}/documents/{document_id}/chunk-preview")
async def preview_document_chunks(
    kb_id: str,
    document_id: str,
    config: DocumentParseConfig,
    user=Depends(_get_current_user_or_agent_dep()),
    db: AsyncSession = Depends(get_db),
):
    await kb_service.require_kb_for_read(db, kb_id, user)
    doc = await document_service.get_document(db, document_id)
    if doc.kb_id != kb_id:
        raise _error(404, 40400, "errors.knowledge.document_not_found", "文档不存在")
    result = await document_service.preview_document_chunks(db, document_id, config)
    return _ok(result.model_dump(mode="json"))


@router.post("/{kb_id}/documents/{document_id}/rechunk")
async def rechunk_document(
    kb_id: str,
    document_id: str,
    config: DocumentParseConfig,
    user=Depends(_get_current_user_or_agent_dep()),
    db: AsyncSession = Depends(get_db),
):
    await kb_service.require_kb_for_write(db, kb_id, user)
    doc = await document_service.get_document(db, document_id)
    if doc.kb_id != kb_id:
        raise _error(404, 40400, "errors.knowledge.document_not_found", "文档不存在")
    info = await document_service.rechunk_document(db, document_id, config)
    await hooks.emit(
        "operation_audit", action="knowledge_document.rechunked",
        target_type="knowledge_document", target_id=document_id,
        actor_id=user.id,
    )
    return _ok(info.model_dump(mode="json"))


@router.get("/{kb_id}/events")
async def kb_events_stream(
    kb_id: str,
    request: Request,
    user=Depends(_get_current_user_or_agent_dep()),
    db: AsyncSession = Depends(get_db),
):
    """SSE stream of kb_document_progress events filtered by kb_id.

    Frontend uses fetchEventSource to watch document status transitions
    (processing → ready/failed) without polling.
    """
    await kb_service.require_kb_for_read(db, kb_id, user)

    async def generate():
        yield ": connected\n\n"
        sub = event_bus.subscribe("kb_document_progress")
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(
                        sub.__anext__(), timeout=SSE_HEARTBEAT_INTERVAL,
                    )
                except asyncio.TimeoutError:
                    yield ": heartbeat\n\n"
                    continue
                except StopAsyncIteration:
                    break
                if event.data.get("kb_id") != kb_id:
                    continue
                yield event.format()
        finally:
            try:
                await sub.aclose()  # type: ignore[union-attr]
            except Exception:
                pass

    return StreamingResponse(generate(), media_type="text/event-stream")


@router.get("/{kb_id}/external-documents")
async def list_external_documents(
    kb_id: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    user=Depends(_get_current_user_or_agent_dep()),
    db: AsyncSession = Depends(get_db),
):
    """外部知识库文档列表（只读）— 从 Dify 拉取文档列表。

    仅 provider='external' 且 adapter_type='dify' 的知识库支持此端点。
    """
    kb = await kb_service.require_kb_for_read(db, kb_id, user)
    if kb.provider != "external":
        raise _error(
            400, 40000,
            "errors.knowledge.external_kb_only",
            "该端点仅支持外部知识库",
        )
    if not kb.external_api_id or not kb.external_knowledge_id:
        raise _error(
            404, 40400,
            "errors.knowledge.external_api_not_found",
            "外部知识库 API 连接不存在",
        )
    from sqlalchemy import select

    from app.models.base import not_deleted
    from app.models.knowledge import ExternalKnowledgeApi

    result = await db.execute(
        select(ExternalKnowledgeApi).where(
            ExternalKnowledgeApi.id == kb.external_api_id,
            not_deleted(ExternalKnowledgeApi),
        )
    )
    api = result.scalar_one_or_none()
    if api is None:
        raise _error(
            404, 40400,
            "errors.knowledge.external_api_not_found",
            "外部知识库 API 连接不存在",
        )
    if api.adapter_type != "dify":
        raise _error(
            400, 40000,
            "errors.knowledge.not_dify_adapter",
            "该连接不是 Dify 类型，不支持获取文档列表",
        )
    from app.core.exceptions import AppException
    from app.services.knowledge import dify_adapter

    try:
        docs, total = await dify_adapter.list_documents(
            api, kb.external_knowledge_id,
            page=page, limit=page_size,
        )
    except dify_adapter.DifyAdapterError as exc:
        raise AppException(
            code=50230, message=str(exc), status_code=502,
            message_key=exc.message_key,
        ) from exc
    return {
        "code": 0,
        "message": "success",
        "data": [d.model_dump(mode="json") for d in docs],
        "pagination": {"page": page, "page_size": page_size, "total": total},
    }


# ── Search ───────────────────────────────────────────

@router.get("/{kb_id}/search")
async def search_knowledge_base(
    kb_id: str,
    q: str = Query(..., min_length=1, max_length=512),
    x_project_id: str | None = Header(None, alias="X-Project-Id"),
    # 未显式传参时回退到知识库已保存的检索设置
    limit: int | None = Query(None, ge=1, le=100),
    similarity_threshold: float | None = Query(None, ge=0.0, le=1.0),
    vector_weight: float | None = Query(None, ge=0.0, le=1.0),
    rerank_model: str | None = Query(None, max_length=128),
    search_method: str | None = Query(None),
    user=Depends(_get_current_user_or_agent_dep()),
    db: AsyncSession = Depends(get_db),
):
    project = await project_service.resolve_scope_project(
        db, user, x_project_id,
    )
    if project is not None and not await kb_service.kb_in_project_scope(
        db, kb_id, project,
    ):
        raise _error(404, 40460, "errors.knowledge.kb_not_found", "知识库不存在")
    kb = await kb_service.require_kb_for_read(db, kb_id, user)
    cfg = RetrievalConfig.from_settings(kb.settings)
    eff_threshold = (
        similarity_threshold if similarity_threshold is not None
        else (cfg.score_threshold if cfg.score_threshold_enabled else 0.0)
    )
    # 外部知识库：调用外部 /retrieval，仅 top_k / score_threshold 生效，
    # vector_weight / rerank_model / search_method 静默忽略
    if kb.provider == "external":
        result = await external_retrieval.search(
            db, kb, q,
            top_k=limit if limit is not None else cfg.top_k,
            score_threshold=eff_threshold,
        )
        return _ok(result.model_dump(mode="json"))
    eff_rerank = (
        rerank_model if rerank_model is not None
        else (cfg.rerank_model if cfg.rerank_enabled else None)
    )
    result = await document_service.search(
        db, kb_id, q,
        limit if limit is not None else cfg.top_k,
        similarity_threshold=eff_threshold,
        vector_weight=vector_weight if vector_weight is not None else cfg.vector_weight,
        rerank_model=eff_rerank,
        search_method=search_method or cfg.search_method,
    )
    return _ok(result.model_dump(mode="json"))
