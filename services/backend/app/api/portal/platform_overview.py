"""全站运维概览 —— 管理端概览页的聚合数据。

多租户移除后「按组织聚合用量」这个口径没有了，概览换成全站维度：实例与集群的健康
分布、资源申请量合计、协作对象计数，外加最近 N 天的 LLM 用量摘要。

数据一律从库里聚合，**不碰 k8s**：无法连接集群时概览页仍要能打开，否则运维最需要它的
时候恰恰是打不开的时候。因此这里的 CPU/内存/存储是「实例的申请量」而非节点实测占用，
后者去集群管理页看单个集群的 overview。
"""

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query
from sqlalchemy import and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_db, require_admin
from app.models.base import not_deleted
from app.models.cluster import Cluster
from app.models.instance import Instance, InstanceStatus
from app.models.llm_usage_log import LlmUsageLog
from app.models.project import Project
from app.models.user import User
from app.models.workspace import Workspace
from app.schemas.common import ApiResponse

router = APIRouter()

# 资源合计只排掉正在拆的实例。failed 的照算 —— 它的 PVC 和 deployment 还在，
# 集群里实打实占着配额，运维恰恰需要看见这部分没回收的账。
_RELEASED_STATUSES = (InstanceStatus.deleting.value,)


def _sum_counts(rows) -> dict[str, int]:
    return {str(key): int(count) for key, count in rows}


@router.get("", response_model=ApiResponse[dict])
async def get_platform_overview(
    db: AsyncSession = Depends(get_db),
    days: int = Query(30, ge=1, le=365, description="LLM 用量的统计窗口（天）"),
    _admin=Depends(require_admin),
):
    inst_status_rows = (await db.execute(
        select(Instance.status, func.count(Instance.id))
        .where(not_deleted(Instance))
        .group_by(Instance.status)
    )).all()
    inst_runtime_rows = (await db.execute(
        select(Instance.runtime, func.count(Instance.id))
        .where(not_deleted(Instance))
        .group_by(Instance.runtime)
    )).all()
    # health_status 可空（从没体检过的集群），归到 unknown 而不是 "None"。
    cluster_health = func.coalesce(Cluster.health_status, "unknown")
    cluster_rows = (await db.execute(
        select(cluster_health, func.count(Cluster.id))
        .where(not_deleted(Cluster))
        .group_by(cluster_health)
    )).all()

    # 资源申请量：k8s quantity 字符串，在 Python 侧解析，量级只有实例数不值得下推 SQL。
    from app.services.k8s.k8s_client import _parse_cpu, _parse_memory

    res_rows = (await db.execute(
        select(Instance.cpu_request, Instance.mem_request, Instance.storage_size)
        .where(
            not_deleted(Instance),
            Instance.status.notin_(_RELEASED_STATUSES),
        )
    )).all()
    cpu_milli = sum(_parse_cpu(r[0] or "0") for r in res_rows)
    mem_mib = sum(_parse_memory(r[1] or "0") for r in res_rows)
    storage_mib = sum(_parse_memory(r[2] or "0") for r in res_rows)

    workspaces = int(await db.scalar(
        select(func.count(Workspace.id)).where(not_deleted(Workspace))
    ) or 0)
    projects = int(await db.scalar(
        select(func.count(Project.id)).where(not_deleted(Project))
    ) or 0)
    users_total = int(await db.scalar(
        select(func.count(User.id)).where(not_deleted(User))
    ) or 0)
    users_active = int(await db.scalar(
        select(func.count(User.id)).where(not_deleted(User), User.is_active.is_(True))
    ) or 0)

    now = datetime.now(timezone.utc)
    since = now - timedelta(days=days)
    success = and_(
        LlmUsageLog.status_code.isnot(None),
        LlmUsageLog.status_code >= 200,
        LlmUsageLog.status_code < 300,
    )
    llm = (await db.execute(
        select(
            func.coalesce(func.sum(LlmUsageLog.total_tokens), 0),
            func.count(LlmUsageLog.id),
            func.coalesce(func.sum(case((success, 1), else_=0)), 0),
        ).where(LlmUsageLog.created_at >= since)
    )).one()

    from app.services.tunnel import tunnel_adapter

    inst_by_status = _sum_counts(inst_status_rows)
    return ApiResponse(data={
        "instances": {
            "total": sum(inst_by_status.values()),
            "running": inst_by_status.get(InstanceStatus.running.value, 0),
            "failed": inst_by_status.get(InstanceStatus.failed.value, 0),
            "by_status": inst_by_status,
            "by_runtime": _sum_counts(inst_runtime_rows),
            "tunnel_connected": len(tunnel_adapter.connected_instances),
        },
        "clusters": {
            "total": sum(int(c) for _h, c in cluster_rows),
            "by_health": _sum_counts(cluster_rows),
        },
        "resources": {
            "cpu_cores": round(cpu_milli / 1000, 1),
            "mem_bytes": mem_mib * 1024 * 1024,
            "storage_bytes": storage_mib * 1024 * 1024,
        },
        "collaboration": {
            "workspaces": workspaces,
            "projects": projects,
            "users_total": users_total,
            "users_active": users_active,
        },
        "llm": {
            "window_days": days,
            "total_tokens": int(llm[0] or 0),
            "total_calls": int(llm[1] or 0),
            "success_calls": int(llm[2] or 0),
        },
    })
