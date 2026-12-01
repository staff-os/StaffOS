"""客居实例 → 宿主容器的解析。

共享宿主模式下，一个 qwenpaw 容器同时承载多个实例：宿主实例独占容器，客居
实例（``host_instance_id`` 非空）只是容器里的一个 agent，自己没有容器、没有
端口、没有 PVC。

于是「实例」这个词在代码里分裂成了两层含义：

* **业务身份**——名字、人设、技能、隧道令牌、成员、配额，一律读客居实例本行；
* **承载位置**——slug / namespace / compute_provider / 容器端点，必须读宿主。

本模块只负责第二层：给定任意实例，返回真正承载它的那个容器实例（自己或宿主）。
路径层的隔离由 P1 的 ``agent_key`` 负责——两者配合，客居实例的文件读写落在
宿主容器的 ``.qwenpaw/workspaces/<agent_key>`` 里。

凡是要定位容器的地方（``remote_fs``、终端、重启、控制台 URL、健康探测、备份）
都得先过 :func:`resolve_carrier`；直接用客居实例的 slug 会指向一个不存在的容器。
"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError, NotFoundError
from app.models.base import not_deleted
from app.models.instance import Instance, InstanceStatus

logger = logging.getLogger(__name__)

# 允许客居的引擎。共享宿主靠的是 QwenPaw 的 MultiAgentManager，其它引擎一个
# 容器只跑一个 agent，挂客居进去没有隔离可言。
SHARED_HOST_RUNTIMES = frozenset({"qwenpaw"})


def is_guest(instance: Instance) -> bool:
    """该实例是否客居在别人的容器里（没有自己的容器）。"""
    return bool(getattr(instance, "host_instance_id", None))


async def resolve_carrier(instance: Instance, db: AsyncSession) -> Instance:
    """返回真正承载该实例进程的容器实例。

    独占容器的实例返回自身；客居实例返回它的宿主。宿主找不到（被硬删、或
    ``host_instance_id`` 指向了一行脏数据）时抛 :class:`NotFoundError`——
    这种情况下静默回落到客居自己的 slug 只会去 exec 一个不存在的容器，报出
    的错离病根十万八千里。
    """
    host_id = getattr(instance, "host_instance_id", None)
    if not host_id:
        return instance

    result = await db.execute(
        select(Instance).where(Instance.id == host_id, not_deleted(Instance))
    )
    host = result.scalar_one_or_none()
    if host is None:
        raise NotFoundError(
            message=f"实例 {instance.name} 所在的宿主容器已不存在",
            message_key="errors.instance.host_missing",
        )
    if is_guest(host):
        # 宿主自己也客居 = 链式寄生。建实例时就挡住了（见 assert_can_host），
        # 这里兜住脏数据，避免递归解析。
        raise ConflictError(
            message=f"实例 {instance.name} 的宿主 {host.name} 本身也是客居实例",
            message_key="errors.instance.host_is_guest",
        )
    return host


async def list_guests(host_instance_id: str, db: AsyncSession) -> list[Instance]:
    """列出仍活着的客居实例。宿主的删除 / 重建前置检查用它。"""
    result = await db.execute(
        select(Instance).where(
            Instance.host_instance_id == host_instance_id,
            not_deleted(Instance),
        )
    )
    return list(result.scalars().all())


async def assert_can_host(host: Instance, db: AsyncSession) -> None:
    """校验 *host* 能否接收新的客居实例，不行就抛。"""
    if is_guest(host):
        raise ConflictError(
            message=f"{host.name} 本身是客居实例，不能再作为宿主",
            message_key="errors.instance.host_is_guest",
        )
    if host.runtime not in SHARED_HOST_RUNTIMES:
        raise ConflictError(
            message=f"{host.runtime} 引擎不支持多智能体共享容器",
            message_key="errors.instance.runtime_not_shareable",
        )
    if host.status not in (InstanceStatus.running, InstanceStatus.learning):
        raise ConflictError(
            message=f"宿主 {host.name} 当前状态为 {host.status}，无法挂载新智能体",
            message_key="errors.instance.host_not_running",
        )


async def assert_agent_key_free(
    host_instance_id: str, agent_key: str, db: AsyncSession,
) -> None:
    """同一宿主里 agent_key 必须唯一——重名会直接覆盖别人的工作区。"""
    if await _agent_key_taken(host_instance_id, agent_key, db):
        raise ConflictError(
            message=f"宿主中已存在同名智能体 {agent_key}",
            message_key="errors.instance.agent_key_taken",
        )


async def _agent_key_taken(
    host_instance_id: str, agent_key: str, db: AsyncSession,
) -> bool:
    result = await db.execute(
        select(Instance.id).where(
            Instance.host_instance_id == host_instance_id,
            Instance.agent_key == agent_key,
            not_deleted(Instance),
        )
    )
    return result.first() is not None


async def allocate_agent_key(
    host_instance_id: str, preferred: str, db: AsyncSession,
) -> str:
    """给自动推导出来的 agent_key 找一个宿主里没被占的写法。

    与 :func:`assert_agent_key_free` 的分工是「谁定的名字」：调用方**显式指定**
    的 key 冲突就该报错——静默改名等于把它请求的那个 agent 换成了另一个；而由
    slug 推导出来的 key 只是个默认值，撞了就往后排。

    这条路在自建实例默认 attach 之后才成为常态：以前用户建实例走独占容器，
    agent_key 全是容器内的 ``default``，永远撞不上；现在全平台的实例挤在同一个
    宿主里，用户建一个 slug 恰好等于某内置模板 slug 的实例就会撞。
    """
    if not await _agent_key_taken(host_instance_id, preferred, db):
        return preferred

    # 留出后缀位置。QwenPaw 的上限是 64 字符（validate_agent_id）
    stem = preferred[:58].rstrip("-_") or "agent"
    for n in range(2, 100):
        candidate = f"{stem}-{n}"
        if not await _agent_key_taken(host_instance_id, candidate, db):
            return candidate

    raise ConflictError(
        message=f"宿主中以 {preferred} 开头的智能体标识已用尽",
        message_key="errors.instance.agent_key_taken",
    )


# ── 宿主的查找与挑选 ────────────────────────────────
# 这两个函数原先长在 builtin_agents 里，因为宿主当时只承载内置智能体。自建实例
# 默认 attach 之后，「挑一个宿主」是部署链路的通用一步，再让 deploy_service 反过来
# 依赖 builtin_agents 就说不通了——搬到这里，语义与本模块一致：都是在回答
# 「这个实例的容器在哪」。


async def list_shared_hosts(db: AsyncSession) -> list[Instance]:
    """全部共享宿主，按创建顺序。

    ``is_builtin_host`` 这个列名留着是历史包袱（迁移 ``c6a4e2f81d35`` 建的），
    语义已经泛化为「共享宿主」——内置与自建的智能体都挂在它上面。
    """
    result = await db.execute(
        select(Instance).where(
            Instance.is_builtin_host.is_(True),
            not_deleted(Instance),
        ).order_by(Instance.created_at.asc())
    )
    return list(result.scalars().all())


async def pick_shared_host(db: AsyncSession) -> Instance | None:
    """挑一个能接客的宿主：已 running，客居最少的优先。

    只看 ``status``，不看 ``health_status``——容器刚起来那会儿健康探测还没跑过，
    卡在这里会让「秒级创建」退回分钟级。宿主真垮了的情况由 autoheal 的
    ``rebuild_broken_hosts`` 管，不该在建实例这条路上重复判断。
    """
    ready = [
        h for h in await list_shared_hosts(db)
        if h.status in (InstanceStatus.running, InstanceStatus.learning)
    ]
    if not ready:
        return None
    counted = [(len(await list_guests(h.id, db)), h) for h in ready]
    counted.sort(key=lambda pair: pair[0])
    return counted[0][1]
