"""TaskCase API routes — 任务归档与案例库。

调度任务完成后可将结果归档为可复用案例，供后续类似任务参考。
"""

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import _get_current_user_dep, get_db, get_project_scope
from app.core.exceptions import NotFoundError
from app.models.task_case import TaskCase
from app.schemas.common import ApiResponse, PaginatedResponse, Pagination
from app.services import project_service
from app.services.project_scope import case_scope_clause

router = APIRouter()


class TaskCaseCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=256)
    objective: str
    summary: str = ""
    lessons: str = ""
    tags: list[str] = []
    dispatch_run_id: str | None = None
    steps: list | None = None


class TaskCaseUpdate(BaseModel):
    title: str | None = None
    summary: str | None = None
    lessons: str | None = None
    tags: list[str] | None = None
    status: str | None = Field(None, pattern="^(draft|published|deprecated)$")


class TaskCaseArchiveFromRun(BaseModel):
    """从 dispatch_run 归档案例。"""
    title: str = Field(..., min_length=1, max_length=256)
    lessons: str = ""
    tags: list[str] = []


@router.get("", response_model=PaginatedResponse)
async def list_cases(
    keyword: str | None = Query(None),
    tag: str | None = Query(None),
    status: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    scope=Depends(get_project_scope),
):
    """列出当前项目作用域内的案例库。"""
    query = select(TaskCase).where(
        TaskCase.deleted_at.is_(None),
    )
    if scope.project is not None:
        query = query.where(case_scope_clause(scope.project))
    if status:
        query = query.where(TaskCase.status == status)
    else:
        query = query.where(TaskCase.status == "published")
    if keyword:
        query = query.where(
            (TaskCase.title.ilike(f"%{keyword}%")) |
            (TaskCase.objective.ilike(f"%{keyword}%"))
        )
    query = query.order_by(TaskCase.created_at.desc())

    count_query = select(func.count()).select_from(query.subquery())
    total = await db.scalar(count_query) or 0

    items_query = query.offset((page - 1) * page_size).limit(page_size)
    result = await db.execute(items_query)
    cases = result.scalars().all()

    data = [
        {
            "id": c.id,
            "title": c.title,
            "objective": c.objective,
            "summary": c.summary[:200] if c.summary else "",
            "tags": c.tags or [],
            "status": c.status,
            "reference_count": c.reference_count,
            "project_id": c.project_id,
            "created_at": c.created_at.isoformat() if c.created_at else None,
        }
        for c in cases
    ]
    return PaginatedResponse(
        data=data,
        pagination=Pagination(page=page, page_size=page_size, total=total),
    )


@router.get("/{case_id}", response_model=ApiResponse)
async def get_case(
    case_id: str,
    db: AsyncSession = Depends(get_db),
    _user=Depends(_get_current_user_dep()),
):
    """获取案例详情。"""
    result = await db.execute(
        select(TaskCase).where(
            TaskCase.id == case_id,
            TaskCase.deleted_at.is_(None),
        )
    )
    case = result.scalar_one_or_none()
    if case is None:
        raise NotFoundError("案例不存在", "errors.task_case.not_found")
    return ApiResponse(data={
        "id": case.id,
        "title": case.title,
        "objective": case.objective,
        "summary": case.summary,
        "steps": case.steps,
        "lessons": case.lessons,
        "tags": case.tags or [],
        "status": case.status,
        "reference_count": case.reference_count,
        "dispatch_run_id": case.dispatch_run_id,
        "project_id": case.project_id,
        "archived_by": case.archived_by,
        "created_at": case.created_at.isoformat() if case.created_at else None,
    })


@router.post("", response_model=ApiResponse)
async def create_case(
    body: TaskCaseCreate,
    db: AsyncSession = Depends(get_db),
    scope=Depends(get_project_scope),
):
    """在当前项目作用域下创建案例。"""
    user = scope.user
    project_id = await project_service.resolve_project_id(
        db, user, scope.project_id,
    )
    case = TaskCase(
        title=body.title,
        objective=body.objective,
        summary=body.summary,
        steps=body.steps,
        lessons=body.lessons,
        tags=body.tags,
        dispatch_run_id=body.dispatch_run_id,
        project_id=project_id,
        archived_by=user.id,
        status="published",
    )
    db.add(case)
    await db.commit()
    return ApiResponse(data={"id": case.id})


@router.post("/from-run/{run_id}", response_model=ApiResponse)
async def archive_from_run(
    run_id: str,
    body: TaskCaseArchiveFromRun,
    db: AsyncSession = Depends(get_db),
    scope=Depends(get_project_scope),
):
    """从调度任务归档案例。

    自动从 dispatch_run 提取 objective、summary、steps。案例归属跟随 run 所属
    会话的项目，未归属时回落当前作用域。
    """
    from app.models.dispatch_run import DispatchRun
    from app.models.workbench_session import WorkbenchSession

    user = scope.user
    result = await db.execute(
        select(DispatchRun).where(
            DispatchRun.id == run_id,
            DispatchRun.deleted_at.is_(None),
        )
    )
    run = result.scalar_one_or_none()
    if run is None:
        raise NotFoundError("调度任务不存在", "errors.dispatch.run_not_found")

    run_project_id = await db.scalar(
        select(WorkbenchSession.project_id).where(
            WorkbenchSession.id == run.session_id,
            WorkbenchSession.deleted_at.is_(None),
        )
    )
    effective_project_id = await project_service.resolve_project_id(
        db, user, run_project_id or scope.project_id,
    )

    case = TaskCase(
        title=body.title,
        objective=run.objective,
        summary=run.summary,
        steps=run.actions,
        lessons=body.lessons,
        tags=body.tags,
        dispatch_run_id=run.id,
        project_id=effective_project_id,
        archived_by=user.id,
        status="published",
    )
    db.add(case)
    await db.commit()
    return ApiResponse(data={"id": case.id})


@router.patch("/{case_id}", response_model=ApiResponse)
async def update_case(
    case_id: str,
    body: TaskCaseUpdate,
    db: AsyncSession = Depends(get_db),
    _user=Depends(_get_current_user_dep()),
):
    """更新案例。"""
    result = await db.execute(
        select(TaskCase).where(
            TaskCase.id == case_id,
            TaskCase.deleted_at.is_(None),
        )
    )
    case = result.scalar_one_or_none()
    if case is None:
        raise NotFoundError("案例不存在", "errors.task_case.not_found")

    updates = body.model_dump(exclude_unset=True)
    for key, value in updates.items():
        setattr(case, key, value)
    await db.commit()
    return ApiResponse(data={"id": case.id})


@router.delete("/{case_id}", response_model=ApiResponse)
async def delete_case(
    case_id: str,
    db: AsyncSession = Depends(get_db),
    _user=Depends(_get_current_user_dep()),
):
    """删除案例（软删除）。"""
    result = await db.execute(
        select(TaskCase).where(
            TaskCase.id == case_id,
            TaskCase.deleted_at.is_(None),
        )
    )
    case = result.scalar_one_or_none()
    if case is None:
        raise NotFoundError("案例不存在", "errors.task_case.not_found")
    case.soft_delete()
    await db.commit()
    return ApiResponse(message="案例已删除")
