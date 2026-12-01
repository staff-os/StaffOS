"""Workbench service — orchestrates workbench workspace, agent, sessions, and chat."""

import asyncio
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BadRequestError, NotFoundError
from app.models.conversation import Conversation
from app.models.instance import Instance
from app.models.user import User
from app.models.workbench_session import SessionKind, WorkbenchSession
from app.models.workspace import Workspace
from app.models.workspace_agent import WorkspaceAgent

logger = logging.getLogger(__name__)

WORKBENCH_SESSION_PAGE_SIZE = 50


async def persist_agent_reply(
    *,
    workspace_id: str,
    conversation_id: str | None,
    instance_id: str,
    content: str,
    run_id: str,
    session_id: str,
    allow_empty: bool = False,
    sender_name: str = "AI助手",
) -> None:
    """Persist an agent reply (full, or partial-on-abort) and bump session stats.

    Called both on normal completion and when a run is aborted/cancelled, so an
    interrupted turn's already-generated output is retained in the conversation
    (and replayed on reload) instead of being lost. No-op for NO_REPLY content.
    Uses its own DB session so it is safe to call from the abort path.

    ``allow_empty`` 用于 run 的收尾点。历史回放靠 message.run_id 反查
    AgentRunEvent：正文为空就不落库，这个 run 的工具调用、思考过程在刷新后
    全部消失——纯工具执行、审批超时、中途中断都会命中。此时仍写一条空正文的
    消息把 run_id 挂上，但不动会话的 last_message_* / message_count，
    侧栏预览不会被空串污染。

    ``instance_id`` 落在 ``sender_id`` 上，不做外键校验：全局调度的回合出自平台
    调度器而非某个实例，由它传入一个固定的合成发送者 id 与 ``sender_name``。
    """
    from app.core.deps import async_session_factory
    from app.services import workspace_message_service as msg_service

    if not content:
        if not allow_empty:
            return
    elif msg_service.is_no_reply(content):
        return
    async with async_session_factory() as save_db:
        await msg_service.record_message(
            save_db,
            workspace_id=workspace_id,
            sender_type="agent",
            sender_id=instance_id,
            sender_name=sender_name,
            content=content,
            conversation_id=conversation_id,
            run_id=run_id,
        )
        if content:
            await bump_session_preview(save_db, session_id, content)
        await save_db.commit()


#: 侧栏预览的截断长度。
_PREVIEW_MAX = 200


async def bump_session_preview(
    db: AsyncSession, session_id: str, content: str,
) -> None:
    """把一条消息记进会话的「最后活动」三件套，**不 commit**。

    ``last_message_at`` 同时是会话列表的排序键（见 list_workbench_sessions），
    所以用户消息和 agent 回复都得走这里 —— 只认 agent 回复的话，一条还没等到
    回复的会话在侧栏是「暂无消息」，排序还得靠 created_at 兜底。
    """
    await db.execute(
        update(WorkbenchSession)
        .where(WorkbenchSession.id == session_id)
        .values(
            last_message_at=func.now(),
            last_message_preview=content[:_PREVIEW_MAX],
            message_count=WorkbenchSession.message_count + 1,
        )
    )


#: 取消收尾的时间上限。收尾只有两次写库，正常是毫秒级；给足余量，又短到进程
#: 关闭时不会把整个 shutdown 拖住。
_CANCEL_SETTLE_TIMEOUT_S = 5.0

#: 收尾 task 的强引用。外层 await 被取消后它还要接着跑完，不留一份会被 GC 掉。
_CANCEL_SETTLE_TASKS: set[asyncio.Task] = set()


async def settle_cancelled_run(
    *,
    emitter,
    workspace_id: str,
    conversation_id: str | None,
    instance_id: str,
    content: str,
    session_id: str,
    sender_name: str = "AI助手",
) -> None:
    """一轮被取消时收尾：落下已有的部分回复，把 run 标成 aborted。

    调用点在 ``except asyncio.CancelledError`` 里——**当前 task 已经处于取消
    态**，直接 await 会在第一个真正的挂起点（建 DB 连接）就被打断，run 于是
    永远停在 ``running``。所以收尾放进独立 task 并用 ``shield`` 罩住：外层等
    待被打断也无所谓，里面那个照样跑完。

    失败只告警：这条路上再抛异常只会盖掉原本要传播的 CancelledError。真收不掉
    的（进程被 kill）由 ``app.startup.run_reconcile`` 下次启动时兜。

    工作台单聊与外部 API 共用这一份：两条路的取消语义完全相同，各写一份必然
    在下一次修补时漂移。
    """
    async def _do() -> None:
        await persist_agent_reply(
            workspace_id=workspace_id,
            conversation_id=conversation_id,
            instance_id=instance_id,
            content=content,
            run_id=emitter.run_id,
            session_id=session_id,
            allow_empty=True,
            sender_name=sender_name,
        )
        await emitter.run_aborted()

    task = asyncio.ensure_future(_do())
    _CANCEL_SETTLE_TASKS.add(task)
    task.add_done_callback(_CANCEL_SETTLE_TASKS.discard)
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout=_CANCEL_SETTLE_TIMEOUT_S)
    except (asyncio.CancelledError, asyncio.TimeoutError):
        # 外层被取消或等超了。task 是 shield 出去的独立 future，两种情况下都
        # 不受影响，继续跑完。
        logger.info("run %s 取消收尾转入后台完成", emitter.run_id)
    except Exception:  # noqa: BLE001
        logger.warning("run %s 取消收尾失败", emitter.run_id, exc_info=True)


async def ensure_workbench(db: AsyncSession, user: User) -> dict[str, Any]:
    """Get existing workbench workspace or create a new one.

    Returns dict with workspace_id, status.
    Agent instance creation is deferred to the deploy pipeline.
    """
    # Check existing workbench workspace
    result = await db.execute(
        select(Workspace).where(
            Workspace.created_by == user.id,
            Workspace.is_workbench.is_(True),
            Workspace.deleted_at.is_(None),
        )
    )
    ws = result.scalar_one_or_none()

    if ws is None:
        # Create workbench workspace
        from app.models.cluster import Cluster

        cluster_result = await db.execute(
            select(Cluster).where(
                Cluster.deleted_at.is_(None),
            ).limit(1)
        )
        cluster = cluster_result.scalar_one_or_none()
        if cluster is None:
            raise BadRequestError(
                "还没有可用的集群，请先创建集群和AI员工后再使用智能工作台",
                "errors.workbench.no_cluster",
            )
        cluster_id = cluster.id

        from app.schemas.workspace import WorkspaceCreate

        ws_data = WorkspaceCreate(
            name=f"{user.name}的工作台",
            description="个人 AI 智能工作台",
            cluster_id=cluster_id,
        )

        from app.services.workspace_service import create_workspace

        ws_info = await create_workspace(db, user.id, ws_data)
        ws_result = await db.execute(
            select(Workspace).where(Workspace.id == ws_info.id)
        )
        ws = ws_result.scalar_one_or_none()

        # Mark as workbench (not visible in regular workspace list)
        ws.is_workbench = True
        await db.commit()
        await db.refresh(ws)

        return {
            "workspace_id": ws.id,
            "instance_id": None,
            "status": "provisioned",
        }

    # Find linked agent instances
    wa_result = await db.execute(
        select(WorkspaceAgent).where(
            WorkspaceAgent.workspace_id == ws.id,
            WorkspaceAgent.deleted_at.is_(None),
        ).limit(1)
    )
    wa = wa_result.scalar_one_or_none()
    instance_id = wa.instance_id if wa else None

    # Check tunnel connection if instance exists
    tunnel_connected = False
    if instance_id:
        from app.services.tunnel import tunnel_adapter
        tunnel_connected = instance_id in tunnel_adapter.connected_instances

    return {
        "workspace_id": ws.id,
        "instance_id": instance_id,
        "status": "ready" if (instance_id and tunnel_connected) else "no_agent",
    }


async def get_workbench_status(db: AsyncSession, user: User) -> dict[str, Any]:
    """Get current workbench status without provisioning."""
    result = await db.execute(
        select(Workspace).where(
            Workspace.created_by == user.id,
            Workspace.is_workbench.is_(True),
            Workspace.deleted_at.is_(None),
        )
    )
    ws = result.scalar_one_or_none()

    if ws is None:
        return {"status": "unprovisioned", "workspace_id": None, "instance_id": None}

    wa_result = await db.execute(
        select(WorkspaceAgent).where(
            WorkspaceAgent.workspace_id == ws.id,
            WorkspaceAgent.deleted_at.is_(None),
        ).limit(1)
    )
    wa = wa_result.scalar_one_or_none()

    instance_id = wa.instance_id if wa else None
    tunnel_connected = False
    instance_status = "unknown"

    if instance_id:
        inst_result = await db.execute(
            select(Instance).where(Instance.id == instance_id, Instance.deleted_at.is_(None))
        )
        inst = inst_result.scalar_one_or_none()
        if inst:
            instance_status = inst.status
            from app.services.tunnel import tunnel_adapter
            tunnel_connected = instance_id in tunnel_adapter.connected_instances

    return {
        "workspace_id": ws.id,
        "instance_id": instance_id,
        "status": instance_status,
        "tunnel_connected": tunnel_connected,
    }


async def _get_instance_installed_config(
    db: AsyncSession, instance_id: str,
) -> tuple[list[str], list[str]]:
    """Read the skill slugs and knowledge base ids currently on an instance."""
    from app.models.base import not_deleted
    from app.models.knowledge import KnowledgeBaseAgent
    from app.models.skill import InstanceSkill, Skill

    skill_result = await db.execute(
        select(Skill.slug)
        .join(InstanceSkill, InstanceSkill.skill_id == Skill.id)
        .where(
            InstanceSkill.instance_id == instance_id,
            not_deleted(InstanceSkill),
            Skill.deleted_at.is_(None),
        )
    )
    skill_slugs = [s for s in skill_result.scalars().all() if s]

    kb_result = await db.execute(
        select(KnowledgeBaseAgent.kb_id).where(
            KnowledgeBaseAgent.instance_id == instance_id,
            KnowledgeBaseAgent.deleted_at.is_(None),
        )
    )
    kb_ids = [k for k in kb_result.scalars().all() if k]

    return skill_slugs, kb_ids


async def get_instance_default_provider_model(
    db: AsyncSession, instance_id: str,
) -> tuple[str, str] | None:
    """Return the AI employee's default ``(provider, model)``.

    Callers that need to address the LLM Proxy require the provider too: its
    route is ``/{provider}/v1/...``, so a bare model id is not enough.

    **口径：组织级为准**，与 ``llm_config_service._resolve_effective_llm_configs``
    同源 —— 智能体级模型配置入口已下线，实际下发给引擎的就是组织默认供应商的
    默认模型。这里若还按实例配置算，新会话的 ``model_override`` 会和引擎真正在
    用的模型对不上（工具栏显示 A、实际回答用 B）。

    只有 ``key_source='personal'``（codex 哨兵）的存量实例配置仍参与回落：那类
    实例的凭据不在组织侧，组织清单里找不到它的模型。
    """
    from types import SimpleNamespace

    from app.models.base import not_deleted
    from app.models.instance_provider_config import InstanceProviderConfig
    from app.models.org_llm_key import OrgModelProvider
    from app.services.llm_config_service import _org_allowed_models_as_selected

    org_rows = await db.execute(
        select(OrgModelProvider).where(
            OrgModelProvider.is_active.is_(True),
            not_deleted(OrgModelProvider),
        ).order_by(
            OrgModelProvider.is_default.desc(),
            OrgModelProvider.created_at.asc(),
        )
    )
    org_keys = {op.provider: op for op in org_rows.scalars().all()}
    for provider in sorted(
        org_keys, key=lambda p: 0 if org_keys[p].is_default else 1,
    ):
        selected = _org_allowed_models_as_selected(
            SimpleNamespace(provider=provider), org_keys,
        )
        if selected:
            return provider, str(selected[0]["id"])

    result = await db.execute(
        select(InstanceProviderConfig).where(
            InstanceProviderConfig.instance_id == instance_id,
            InstanceProviderConfig.key_source == "personal",
            not_deleted(InstanceProviderConfig),
        ).order_by(
            InstanceProviderConfig.is_default.desc(),
            InstanceProviderConfig.created_at.asc(),
        )
    )
    for ipc in result.scalars().all():
        for m in ipc.selected_models or []:
            if isinstance(m, dict):
                model_id = m.get("id") or m.get("name")
                if model_id:
                    return ipc.provider, str(model_id)
            elif isinstance(m, str) and m.strip():
                return ipc.provider, m.strip()
    return None


async def _get_instance_default_model(
    db: AsyncSession, instance_id: str,
) -> str | None:
    """Return the AI employee's default model id (provider dropped)."""
    pair = await get_instance_default_provider_model(db, instance_id)
    return pair[1] if pair else None


async def get_instance_config(
    db: AsyncSession, instance_id: str,
) -> dict[str, Any]:
    """Read an AI-employee instance's currently-installed skills, linked
    knowledge bases and default model.

    Used by the workbench toolbar to preview a pending (not-yet-persisted)
    session's resources before its session row is created. Read-only — does
    not modify the instance.
    """
    skill_config, kb_config = await _get_instance_installed_config(db, instance_id)
    model = await _get_instance_default_model(db, instance_id)
    return {
        "model": model,
        "skill_config": skill_config,
        "kb_config": kb_config,
    }


async def _ensure_workspace_agent_link(
    db: AsyncSession, workspace_id: str, instance_id: str,
) -> bool:
    """Ensure a (workspace, instance) WorkspaceAgent link exists — additive.

    Returns True if a new link was created (caller should then deploy channel
    plugin so the instance's tunnel connects to this workspace).
    """
    existing = await db.execute(
        select(WorkspaceAgent).where(
            WorkspaceAgent.workspace_id == workspace_id,
            WorkspaceAgent.instance_id == instance_id,
            WorkspaceAgent.deleted_at.is_(None),
        )
    )
    if existing.scalar_one_or_none() is None:
        db.add(WorkspaceAgent(
            workspace_id=workspace_id, instance_id=instance_id,
        ))
        return True
    return False


async def _deploy_channel_for_workbench_link(
    instance_id: str, workspace_id: str,
) -> None:
    """Background: push channel plugin config and restart instance.

    For openclaw instances: deploys the staffos channel plugin via NFS and
    restarts the instance so the tunnel client connects to the backend.

    For qwenpaw/hermes instances: the channel plugin is already installed by
    the docker-entrypoint, but we still restart the instance to trigger tunnel
    reconnection — without this, a qwenpaw instance whose tunnel client failed
    to connect during initial deployment has no mechanism to reconnect from
    the workbench flow.
    """
    from app.core.deps import async_session_factory
    from app.services.instance_service import restart_instance
    from app.services.tunnel import tunnel_adapter

    async with async_session_factory() as db:
        inst_result = await db.execute(
            select(Instance).where(
                Instance.id == instance_id, Instance.deleted_at.is_(None),
            )
        )
        inst = inst_result.scalar_one_or_none()
        if inst is None:
            return

        from app.services.runtime.registries.runtime_registry import spec_of
        if spec_of(inst.runtime).supports_channel_plugins:
            from app.services.llm_config_service import deploy_staffos_channel_plugin
            try:
                await deploy_staffos_channel_plugin(inst, db, workspace_id)
            except Exception:
                logger.warning(
                    "workbench channel plugin deploy failed: instance=%s", inst.name,
                    exc_info=True,
                )
                return
        else:
            logger.info(
                "workbench link: skipping channel plugin deploy for runtime=%s, "
                "will restart to trigger tunnel reconnection: instance=%s",
                inst.runtime, inst.name,
            )

        if instance_id in tunnel_adapter.connected_instances:
            logger.info(
                "workbench link: tunnel already connected, skip restart: instance=%s",
                inst.name,
            )
            return

        try:
            await restart_instance(inst.id, db)
            logger.info(
                "已为工作台重启实例以触发 tunnel 连接: instance=%s runtime=%s",
                inst.name, inst.runtime,
            )
        except Exception:
            logger.warning(
                "workbench instance restart failed: instance=%s", inst.name,
                exc_info=True,
            )


async def create_workbench_session(
    db: AsyncSession,
    workspace_id: str,
    user_id: str,
    title: str = "",
    instance_id: str | None = None,
    kind: str = SessionKind.agent,
    project_id: str | None = None,
    schedule_id: str | None = None,
    budget_tokens: int | None = None,
) -> WorkbenchSession:
    """Create a new workbench session bound to a chosen AI employee instance.

    The session inherits that instance's currently-installed skills, linked
    knowledge bases and default model, so the toolbar reflects its real state.

    ``kind == dispatch`` 时会话不绑实例：对话对象是平台调度器，每轮由 DispatchRun
    决定委派给谁，因此不继承任何实例配置（工具栏对任务会话无意义）。

    ``budget_tokens`` 是会话的 token 硬上限，**只能在创建时挂**（事后不能给没挂
    过的会话补一个，见 ``update_session_budget``）。``schedule_id`` 标记这条会话
    是哪个定时任务触发出来的，用于累计该任务历次触发的用量。
    """
    if not title:
        title = "新任务"

    if kind == SessionKind.dispatch:
        # 传了 instance_id 说明调用方把两种会话搞混了，静默忽略会造成难查的错绑
        if instance_id:
            raise BadRequestError("任务会话不绑定 AI 员工", "errors.workbench.dispatch_no_instance")

    skill_config: list[str] = []
    kb_config: list[str] = []
    model_override: str | None = None
    config_version: int | None = None
    environment_id: str | None = None
    newly_linked = False
    if instance_id:
        newly_linked = await _ensure_workspace_agent_link(db, workspace_id, instance_id)
        skill_config, kb_config = await _get_instance_installed_config(db, instance_id)
        model_override = await _get_instance_default_model(db, instance_id)
        # 钉住这一刻的配置版本。这是版本唯一有意义的时刻 —— 之后拿它做归因，
        # 以及判断「配置在会话开始后变过没有」。不影响运行，见 services/
        # agent_config_version.py 的「可归因，不可重放」。
        from app.services import agent_config_version as config_version_service

        inst = await get_instance_by_id(db, instance_id)
        if inst is not None:
            row = await config_version_service.ensure_current_version(db, inst)
            config_version = row.version
            # 同款语义记下当时绑的托管环境：沙箱规格与网络策略烘在 Pod 里，
            # 钉住的是记录不是行为。用于回答「这次任务跑在什么环境上」。
            environment_id = inst.environment_id

    # 会话继承的知识库需落在项目作用域内（项目私有 + 组织公开），否则跨项目泄漏
    if project_id and kb_config:
        from app.models.knowledge import KnowledgeBase
        from app.models.project import Project
        from app.services.project_scope import kb_scope_clause

        project = await db.get(Project, project_id)
        if project is not None:
            rows = await db.execute(
                select(KnowledgeBase.id).where(
                    KnowledgeBase.id.in_(kb_config),
                    KnowledgeBase.deleted_at.is_(None),
                    kb_scope_clause(project),
                )
            )
            kb_config = list(rows.scalars().all())

    # Each session owns its own conversation; member_hash must be unique per
    # workspace (uq_conversation_member_hash), so use a random value rather than
    # a deterministic user-derived one.
    conv = Conversation(
        workspace_id=workspace_id,
        name=title,
        is_blackboard_group=False,
        member_node_ids=[],
        member_hash=uuid.uuid4().hex[:16],
    )
    db.add(conv)
    await db.flush()

    session = WorkbenchSession(
        workspace_id=workspace_id,
        user_id=user_id,
        title=title,
        status="active",
        kind=kind,
        conversation_id=conv.id,
        instance_id=instance_id,
        skill_config=skill_config,
        kb_config=kb_config,
        model_override=model_override,
        project_id=project_id,
        schedule_id=schedule_id,
        budget_tokens=budget_tokens,
        agent_config_version=config_version,
        environment_id=environment_id,
    )
    db.add(session)
    await db.flush()
    await db.commit()
    await db.refresh(session)

    # First time this workbench talks to this instance: deploy channel plugin
    # + restart the pod in the background so the tunnel comes online.
    if instance_id and newly_linked:
        import asyncio
        asyncio.create_task(
            _deploy_channel_for_workbench_link(instance_id, workspace_id),
        )

    return session


async def list_workbench_sessions(
    db: AsyncSession,
    user_id: str,
    project=None,
    page: int = 1,
    page_size: int = WORKBENCH_SESSION_PAGE_SIZE,
) -> tuple[list[WorkbenchSession], int]:
    """列出当前项目作用域内可见的工作台会话。

    ``project`` 为 None（请求未带 X-Project-Id）时只返回自己的会话；带作用域时
    按 ``project_scope.session_scope_clause`` 判定 —— 默认项目仅创建者可见，
    显式项目对成员可见（成员资格已在 deps 层校验）。
    """
    from app.services.project_scope import session_scope_clause

    base_q = select(WorkbenchSession).where(
        WorkbenchSession.deleted_at.is_(None),
    )
    if project is None:
        base_q = base_q.where(WorkbenchSession.user_id == user_id)
    else:
        base_q = base_q.where(session_scope_clause(project, user_id))

    count_q = select(func.count()).select_from(base_q.subquery())
    count_result = await db.execute(count_q)
    total = count_result.scalar() or 0

    offset = (page - 1) * page_size
    result = await db.execute(
        # 按「最后活动时间」倒序：没有消息的新会话用 created_at 顶上。只认
        # last_message_at（NULLS LAST）会把刚建好、第一句话还没落库的会话排到全部
        # 历史之后 —— 会话数超过一页时它直接掉出第一页，前端刷新列表就找不着了。
        base_q.order_by(
            func.coalesce(
                WorkbenchSession.last_message_at, WorkbenchSession.created_at,
            ).desc(),
            WorkbenchSession.created_at.desc(),
        )
        .offset(offset).limit(page_size)
    )
    sessions = list(result.scalars().all())
    return sessions, total


async def get_workbench_session(
    db: AsyncSession,
    session_id: str,
    user_id: str,
) -> WorkbenchSession | None:
    """Get a single workbench session, scoped to user (owner-only，兼容旧调用方)。"""
    result = await db.execute(
        select(WorkbenchSession).where(
            WorkbenchSession.id == session_id,
            WorkbenchSession.user_id == user_id,
            WorkbenchSession.deleted_at.is_(None),
        )
    )
    return result.scalar_one_or_none()


async def get_workbench_session_unscoped(
    db: AsyncSession, session_id: str,
) -> WorkbenchSession | None:
    """按 ID 获取会话（不含属主过滤）；访问控制在路由层 ensure_session_accessible。"""
    result = await db.execute(
        select(WorkbenchSession).where(
            WorkbenchSession.id == session_id,
            WorkbenchSession.deleted_at.is_(None),
        )
    )
    return result.scalar_one_or_none()


async def ensure_session_accessible(
    db: AsyncSession, user: User, session: WorkbenchSession,
) -> None:
    """会话访问控制：创建者始终可见；显式项目内的会话对项目成员可见。

    默认项目是全组织的落脚点，其中的会话只对创建者可见 —— 与
    ``project_scope.session_scope_clause`` 保持同一口径。
    """
    from app.models.project import Project
    from app.services import project_service

    if user.is_super_admin or session.user_id == user.id:
        return

    project = None
    if session.project_id:
        project = await db.scalar(
            select(Project).where(
                Project.id == session.project_id,
                Project.deleted_at.is_(None),
            )
        )
    if (
        project is None
        or project.is_default
        or not await project_service.is_project_accessible(db, project, user)
    ):
        raise NotFoundError("会话不存在", "errors.workbench.session_not_found")


async def session_accessible(
    db: AsyncSession, user: User, session_id: str,
) -> bool:
    """返回用户能否访问该会话（无项目=创建者；有项目=成员/组织管理员/超管）。"""
    session = await get_workbench_session_unscoped(db, session_id)
    if session is None:
        return False
    try:
        await ensure_session_accessible(db, user, session)
        return True
    except NotFoundError:
        return False


async def update_workbench_session(
    db: AsyncSession,
    session_id: str,
    **updates: Any,
) -> WorkbenchSession:
    """Update session fields (title, status, etc.).

    属主/项目成员校验由路由层 ensure_session_accessible 完成。
    """
    session = await get_workbench_session_unscoped(db, session_id)
    if session is None:
        raise NotFoundError("会话不存在", "errors.workbench.session_not_found")

    for key, value in updates.items():
        if hasattr(session, key):
            setattr(session, key, value)
    await db.commit()
    await db.refresh(session)
    return session


async def update_session_budget(
    db: AsyncSession,
    session_id: str,
    budget_tokens: int | None,
) -> WorkbenchSession:
    """改 / 移除会话的 token 预算。三条约束都是为了让预算真的是个约束。

    - **没挂过预算的会话不能事后补**。预算的意义是「开工前定好花多少」，
      跑了一半才挂上去，前面已经花掉的部分不在任何人的预期里。
    - **新上限必须严格大于已用量**。等于或小于已用量的上限设完立刻又满，
      用户以为设好了，实际上下一句话就被拦住。
    - **移除是单向的**。否则「快超了就先摘掉预算」是一条绕过路径，预算等于没设。

    访问控制由路由层 ``ensure_session_accessible`` 完成。
    """
    from app.services import session_budget

    session = await get_workbench_session_unscoped(db, session_id)
    if session is None:
        raise NotFoundError("会话不存在", "errors.workbench.session_not_found")

    if session.budget_removed_at is not None:
        raise BadRequestError(
            "该会话的预算已被移除，不能再挂回来",
            "errors.workbench.budget_removed_is_final",
        )

    if budget_tokens is None:
        if session.budget_tokens is None:
            raise BadRequestError(
                "该会话没有预算，无需移除", "errors.workbench.budget_absent",
            )
        session.budget_tokens = None
        session.budget_removed_at = datetime.now(timezone.utc)
        await db.commit()
        await db.refresh(session)
        return session

    if session.budget_tokens is None:
        raise BadRequestError(
            "该会话创建时没有挂预算，不能事后补",
            "errors.workbench.budget_cannot_attach_later",
        )
    if budget_tokens <= 0:
        raise BadRequestError(
            "预算必须大于 0", "errors.workbench.budget_must_be_positive",
        )
    used = await session_budget.session_tokens_used(db, session_id)
    if budget_tokens <= used:
        raise BadRequestError(
            f"新上限必须大于已用量（{used}）",
            "errors.workbench.budget_below_used",
            message_params={"used": str(used)},
        )

    session.budget_tokens = budget_tokens
    await db.commit()
    await db.refresh(session)
    return session


async def delete_workbench_session(
    db: AsyncSession,
    session_id: str,
) -> None:
    """Soft delete a workbench session. 访问控制由路由层 ensure_session_accessible 完成。"""
    session = await get_workbench_session_unscoped(db, session_id)
    if session is None:
        raise NotFoundError("会话不存在", "errors.workbench.session_not_found")
    session.soft_delete()
    await db.commit()


# ── Skills / Knowledge Base sync ─────────────────────────
#
# 技能安装、KB 关联都是实例级。会话各自绑定一个实例，配置变更后按「同一实例
# 下是否仍有其它会话引用该项」决定是否真正卸载/解绑。


async def _config_used_by_other_session(
    db: AsyncSession,
    instance_id: str,
    exclude_session_id: str,
    column: Any,
    value: str,
) -> bool:
    """Check whether another active session on the same instance still uses `value`."""
    result = await db.execute(
        select(WorkbenchSession.id).where(
            WorkbenchSession.instance_id == instance_id,
            WorkbenchSession.id != exclude_session_id,
            WorkbenchSession.deleted_at.is_(None),
            column.contains([value]),
        ).limit(1)
    )
    return result.scalar_one_or_none() is not None


async def sync_workbench_skills(
    db: AsyncSession,
    instance_id: str | None,
    session_id: str,
    added: set[str],
    removed: set[str],
) -> None:
    """Install newly-added skills and uninstall orphaned ones on the session's instance.

    Best-effort: skips silently if the instance is missing or disconnected.
    """
    if not added and not removed:
        return
    if not instance_id:
        logger.info("sync_workbench_skills: 会话未绑定实例，跳过")
        return

    from app.services.tunnel import tunnel_adapter
    if instance_id not in tunnel_adapter.connected_instances:
        logger.info("sync_workbench_skills: 实例未连接，跳过推送 instance=%s", instance_id)
        return

    from app.services import skill_service

    for slug in added:
        try:
            if not await skill_service.has_skill_installed(db, instance_id, slug):
                await skill_service.install_skill(db, instance_id, slug)
        except Exception:
            logger.warning("sync_workbench_skills: 安装技能 %s 失败", slug, exc_info=True)

    for slug in removed:
        try:
            if await _config_used_by_other_session(
                db, instance_id, session_id, WorkbenchSession.skill_config, slug,
            ):
                continue
            if await skill_service.has_skill_installed(db, instance_id, slug):
                skill = await skill_service.get_skill_by_slug(db, slug)
                if skill:
                    await skill_service.uninstall_skill(db, instance_id, skill.id)
        except Exception:
            logger.warning("sync_workbench_skills: 卸载技能 %s 失败", slug, exc_info=True)


async def sync_workbench_kbs(
    db: AsyncSession,
    instance_id: str | None,
    session_id: str,
    added: set[str],
    removed: set[str],
) -> None:
    """Link newly-added knowledge bases to the session's instance, unlink orphaned ones."""
    if not added and not removed:
        return
    if not instance_id:
        logger.info("sync_workbench_kbs: 会话未绑定实例，跳过")
        return

    from app.models.knowledge import KnowledgeBaseAgent

    changed = False
    for kb_id in added:
        existing = await db.execute(
            select(KnowledgeBaseAgent).where(
                KnowledgeBaseAgent.kb_id == kb_id,
                KnowledgeBaseAgent.instance_id == instance_id,
                KnowledgeBaseAgent.deleted_at.is_(None),
            )
        )
        if existing.scalar_one_or_none() is None:
            db.add(KnowledgeBaseAgent(kb_id=kb_id, instance_id=instance_id))
            changed = True

    for kb_id in removed:
        if await _config_used_by_other_session(
            db, instance_id, session_id, WorkbenchSession.kb_config, kb_id,
        ):
            continue
        result = await db.execute(
            select(KnowledgeBaseAgent).where(
                KnowledgeBaseAgent.kb_id == kb_id,
                KnowledgeBaseAgent.instance_id == instance_id,
                KnowledgeBaseAgent.deleted_at.is_(None),
            )
        )
        link = result.scalar_one_or_none()
        if link is not None:
            link.soft_delete()
            changed = True

    if changed:
        await db.commit()


# ── Agent instances ──────────────────────────────────────


async def list_bindable_instances(
    db: AsyncSession, user_id: str,
    project=None,
) -> list[dict[str, Any]]:
    """List instances that a workbench session can converse with.

    可见性与 AI 员工列表一致（同用 instance_member_service.apply_accessible_filter）：
    管理员看全部实例，普通用户看自己是成员的实例，外加全局共享
    （agent_visibility='global'）的实例。平台执行器一律排除。

    传入 ``project`` 时再叠加项目作用域（项目私有 + 全局共享），项目成员资格
    已在 ``deps.get_project_scope`` 校验。
    """
    from app.models.base import not_deleted
    from app.services import instance_member_service

    query = select(Instance).where(not_deleted(Instance))
    query = instance_member_service.apply_accessible_filter(query, user_id, db)
    if project is not None:
        from app.services.project_scope import instance_scope_clause
        query = query.where(instance_scope_clause(project))
    result = await db.execute(query.order_by(Instance.created_at.desc()))
    instances = list(result.scalars().all())

    from app.services.tunnel import tunnel_adapter
    connected = tunnel_adapter.connected_instances

    # my_role 决定工作台里这张员工卡片是否可编辑：guest（全站共享而来）只读。
    from app.models.instance_member import InstanceMember, InstanceRole
    from app.models.user import User

    user_obj = (await db.execute(
        select(User).where(User.id == user_id, User.deleted_at.is_(None))
    )).scalar_one_or_none()
    is_org_admin = user_obj is not None and (user_obj.role == "admin" or user_obj.is_super_admin)

    member_roles: dict[str, str] = {}
    if not is_org_admin and instances:
        rows = await db.execute(
            select(InstanceMember.instance_id, InstanceMember.role).where(
                InstanceMember.user_id == user_id,
                InstanceMember.instance_id.in_([i.id for i in instances]),
                not_deleted(InstanceMember),
            )
        )
        member_roles = {inst_id: role for inst_id, role in rows.all()}

    def _role_of(inst: Instance) -> str | None:
        if is_org_admin:
            return InstanceRole.admin
        role = member_roles.get(inst.id)
        if role:
            return role
        return InstanceRole.guest if inst.agent_visibility == "global" else None

    # 通用助手在左栏是「我的助理」下的固定项，与其他员工不同构。判定收在后端：
    # 前端只问「这是不是助手」，slug 常量不外泄，改名换 slug 也只动一处。
    from app.services.builtin_agents import GENERAL_ASSISTANT_TEMPLATE_SLUG

    return [
        {
            "id": i.id,
            "name": i.name,
            "status": i.status,
            "runtime": i.runtime,
            "tunnel_connected": i.id in connected,
            "display_name": i.agent_display_name or i.name,
            "avatar_url": await _resolve_avatar_url(i.agent_avatar_url, i.runtime),
            "theme_color": i.agent_theme_color,
            "description": i.agent_label,
            "agent_description": i.agent_description,
            "style": i.agent_style,
            "my_role": _role_of(i),
            "shared": i.agent_visibility == "global",
            "auto_dispatch_enabled": i.auto_dispatch_enabled,
            "is_builtin": bool(i.is_builtin),
            "is_general_assistant": bool(i.is_builtin)
            and i.template_slug == GENERAL_ASSISTANT_TEMPLATE_SLUG,
        }
        for i in instances
    ]


def derive_connection_status(
    instance_status: str,
    health_status: str | None,
    tunnel_connected: bool,
) -> str:
    """AI 员工「能不能对话」的统一判定：ready / connecting / offline。

    - ``ready``      隧道已连上，或健康巡检说 pod/容器 healthy（发消息前还有 12s 的
      ``wait_until_connected`` 兜底，够容器内的隧道客户端重连）。
    - ``connecting`` 正在创建 / 部署 / 重启 / 装技能，或标了 running 但探针还没定论
      （``unknown``，含部署宽限期内的软化）。等一会就能用，不该按故障渲染。
    - ``offline``    发消息现在一定失败：实例 failed / 正在删除，或者标着 running
      但健康巡检明确判为 ``unhealthy``。对客居实例（内置智能体那批共享宿主的
      agent）而言，unhealthy 就等于「隧道断了」——它们没有自己的容器可探，
      :class:`InstanceHealthChecker` 直接拿隧道当健康信号。

    单个实例的 connection-status 接口、列表页的批量状态、以及未来任何要判断
    「这位员工现在能不能说话」的地方都走这里，免得两处口径慢慢长歪。
    """
    from app.models.instance import InstanceStatus

    if tunnel_connected:
        return "ready"
    if instance_status == InstanceStatus.running:
        if health_status == "healthy":
            return "ready"
        # 巡检明确说不健康 —— 这正是用户看到的「这个智能体点进去发不出消息」。
        # 把它和「还没探明白」混成同一个「启动中」，等于把唯一的故障信号抹掉。
        return "offline" if health_status == "unhealthy" else "connecting"
    if instance_status in {
        InstanceStatus.creating,
        InstanceStatus.pending,
        InstanceStatus.deploying,
        InstanceStatus.restarting,
        InstanceStatus.updating,
        InstanceStatus.rebuilding,
        InstanceStatus.restoring,
        # learning = 正在装技能，装完自己回 running（main.py 启动时也按卡死状态兜底修复）。
        InstanceStatus.learning,
    }:
        return "connecting"
    return "offline"


async def list_instance_connection_statuses(
    db: AsyncSession, user_id: str, project=None,
) -> list[dict[str, Any]]:
    """批量给出可见 AI 员工的对话可用性，供智能体列表 / 会话列表的状态点使用。

    可见性口径与 :func:`list_bindable_instances` 完全一致（同一套 accessible
    filter + 项目作用域），但只取判定所需的三列，也不解析头像签名 URL ——
    这个接口是被前端按秒级轮询的，不能让它顺带把对象存储也压一遍。
    """
    from app.models.base import not_deleted
    from app.services import instance_member_service

    query = select(
        Instance.id, Instance.status, Instance.health_status,
    ).where(not_deleted(Instance))
    query = instance_member_service.apply_accessible_filter(query, user_id, db)
    if project is not None:
        from app.services.project_scope import instance_scope_clause
        query = query.where(instance_scope_clause(project))
    rows = (await db.execute(query)).all()

    from app.services.tunnel import tunnel_adapter
    connected = tunnel_adapter.connected_instances

    return [
        {
            "instance_id": inst_id,
            "status": derive_connection_status(
                status, health_status, inst_id in connected,
            ),
            "instance_status": status,
            "tunnel_connected": inst_id in connected,
        }
        for inst_id, status, health_status in rows
    ]


async def _resolve_avatar_url(
    value: str | None, runtime: str | None = None,
) -> str | None:
    """头像可能是对象存储 key（上传所得）或外链 URL（手填）。key → 签名 URL；其余原样返回。

    没有头像时退到引擎自带的默认头像（``RuntimeSpec.default_avatar_url``），仍没有
    才返回 None ——前端拿到 None 会画名字首字母。
    """
    from app.services.runtime.registries.runtime_registry import default_avatar_of

    if not value:
        return default_avatar_of(runtime)
    if value.startswith(("http://", "https://", "/")):
        return value
    from app.services import storage_service
    try:
        return await storage_service.get_presigned_url(value)
    except Exception:
        return default_avatar_of(runtime)


async def get_instance_by_id(
    db: AsyncSession, instance_id: str,
) -> Instance | None:
    """Fetch a live instance by id, or None."""
    result = await db.execute(
        select(Instance).where(
            Instance.id == instance_id,
            Instance.deleted_at.is_(None),
        )
    )
    return result.scalar_one_or_none()


# ── Admin: global session management ──────────────────────


async def list_all_workbench_sessions(
    db: AsyncSession,
    *,
    page: int = 1,
    page_size: int = WORKBENCH_SESSION_PAGE_SIZE,
    kind: str | None = None,
    status: str | None = None,
    user_id: str | None = None,
    from_time: datetime | None = None,
    to_time: datetime | None = None,
    q: str | None = None,
) -> tuple[list[WorkbenchSession], int]:
    """List all workbench sessions globally (admin view, no user scoping)."""
    base_q = select(WorkbenchSession).where(
        WorkbenchSession.deleted_at.is_(None),
    )
    if kind:
        base_q = base_q.where(WorkbenchSession.kind == kind)
    if status:
        base_q = base_q.where(WorkbenchSession.status == status)
    if user_id:
        base_q = base_q.where(WorkbenchSession.user_id == user_id)
    if from_time:
        base_q = base_q.where(WorkbenchSession.created_at >= from_time)
    if to_time:
        base_q = base_q.where(WorkbenchSession.created_at <= to_time)
    if q:
        base_q = base_q.where(WorkbenchSession.title.ilike(f"%{q}%"))

    count_q = select(func.count()).select_from(base_q.subquery())
    count_result = await db.execute(count_q)
    total = count_result.scalar() or 0

    offset = (page - 1) * page_size
    result = await db.execute(
        base_q.order_by(
            WorkbenchSession.last_message_at.desc().nullslast(),
            WorkbenchSession.created_at.desc(),
        )
        .offset(offset).limit(page_size)
    )
    sessions = list(result.scalars().all())
    return sessions, total


async def get_session_stats(db: AsyncSession) -> dict[str, Any]:
    """Return aggregate stats for the admin session overview."""
    base = select(WorkbenchSession).where(
        WorkbenchSession.deleted_at.is_(None),
    )
    total_result = await db.execute(
        select(func.count()).select_from(base.subquery())
    )
    total = total_result.scalar() or 0

    active_result = await db.execute(
        select(func.count()).where(
            WorkbenchSession.deleted_at.is_(None),
            WorkbenchSession.status == "active",
        )
    )
    active = active_result.scalar() or 0

    today_start = datetime.now(timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0,
    )
    today_result = await db.execute(
        select(func.count()).where(
            WorkbenchSession.deleted_at.is_(None),
            WorkbenchSession.created_at >= today_start,
        )
    )
    today_new = today_result.scalar() or 0

    kind_result = await db.execute(
        select(
            WorkbenchSession.kind,
            func.count(),
        ).where(
            WorkbenchSession.deleted_at.is_(None),
        ).group_by(WorkbenchSession.kind)
    )
    by_kind: dict[str, int] = {}
    for k, c in kind_result.all():
        by_kind[k] = c

    return {
        "total": total,
        "active": active,
        "today_new": today_new,
        "by_kind": by_kind,
    }
