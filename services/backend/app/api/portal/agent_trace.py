"""细粒度日志审计 API — 会话 → 轮次 → span → 原文的逐层钻取。

与 ``sessions_admin`` 的分工：那边看的是「聊了什么」（消息），这边看的是
「怎么跑出来的」（模型调用、工具、shell、审批）。两边都以会话为入口，
但没有共用端点 —— 会话管理页不该为了审计的需要背上大原文的响应体。

全部端点走 require_admin：请求原文里有提示词与业务数据，不是会话参与者
就能看的东西。
"""

import logging
from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_db
from app.core.exceptions import NotFoundError
from app.models.workbench_session import WorkbenchSession
from app.schemas.common import ApiResponse
from app.services import agent_trace_service

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/admin/traces", response_model=ApiResponse[dict])
async def list_traces(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    keyword: str | None = Query(None, description="按会话标题或 ID 搜索"),
    user_id: str | None = Query(None),
    instance_id: str | None = Query(None),
    failed_only: bool = Query(False, description="只看含失败调用的会话"),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """会话级 trace 列表。"""
    data = await agent_trace_service.list_trace_sessions(
        db,
        page=page,
        page_size=page_size,
        keyword=keyword,
        user_id=user_id,
        instance_id=instance_id,
        failed_only=failed_only,
        start_at=start_at,
        end_at=end_at,
    )
    return ApiResponse(data=data)


@router.get("/admin/traces/stats", response_model=ApiResponse[dict])
async def get_trace_stats(db: AsyncSession = Depends(get_db)):
    """顶部汇总。放在 /{session_id} 之前，否则 stats 会被当成会话 ID。"""
    return ApiResponse(data=await agent_trace_service.get_trace_stats(db))


@router.get("/admin/traces/llm-calls/{call_id}", response_model=ApiResponse[dict])
async def get_llm_call(call_id: str, db: AsyncSession = Depends(get_db)):
    """单次模型调用详情，含脱敏截断后的请求与响应原文。"""
    detail = await agent_trace_service.get_llm_call_detail(db, call_id)
    if detail is None:
        raise NotFoundError("模型调用记录不存在", "errors.audit.llm_call_not_found")
    return ApiResponse(data=detail)


@router.get("/admin/traces/runs/{run_id}/spans/{span_id}", response_model=ApiResponse[dict])
async def get_span(run_id: str, span_id: str, db: AsyncSession = Depends(get_db)):
    """事件与工具 span 的原始负载。"""
    detail = await agent_trace_service.get_span_detail(db, run_id, span_id)
    if detail is None:
        raise NotFoundError("Span 不存在", "errors.audit.span_not_found")
    return ApiResponse(data=detail)


@router.get("/admin/traces/{session_id}", response_model=ApiResponse[dict])
async def get_session_trace(session_id: str, db: AsyncSession = Depends(get_db)):
    """一个会话的轮次与 span 树。"""
    session = (await db.execute(
        select(WorkbenchSession).where(
            WorkbenchSession.id == session_id,
            WorkbenchSession.deleted_at.is_(None),
        )
    )).scalar_one_or_none()
    if session is None:
        raise NotFoundError("会话不存在", "errors.workbench.session_not_found")
    return ApiResponse(data=await agent_trace_service.build_session_trace(db, session))
