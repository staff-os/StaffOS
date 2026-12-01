"""技能管理 API。"""

import logging
import re

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.deps import _get_current_user_dep, _get_current_user_or_agent_dep, get_db
from app.core.exceptions import BadRequestError, NotFoundError
from app.core.security import get_auth_actor, get_current_user
from app.models.instance_member import InstanceRole
from app.models.user import User
from app.schemas.common import ApiResponse, PaginatedResponse, Pagination
from app.schemas.skill import (
    CreateSkillRequest,
    InstallSkillRequest,
    LearningCallbackPayload,
    ManualSkillCreate,
    ReviewRequest,
    SkillCreateRequest,
    UninstallSkillRequest,
    UpdateInstanceSkillsRequest,
    UpdateSkillRequest,
)
from app.services import skill_service

logger = logging.getLogger(__name__)
router = APIRouter()


async def _ensure_instance_role(
    instance_id: str,
    user: User | None,
    min_role: InstanceRole,
    db: AsyncSession,
) -> None:
    """实例级资源的成员鉴权。

    AI 员工自身（actor_type='agent'）已由 ``_ensure_agent_instance_access`` 限定
    只能访问自己的实例，不再走成员校验。真人调用一律要求 ``min_role``——读取用
    guest（组织内共享的智能体对非成员也放行只读），写入用 editor。
    """
    from app.services import instance_member_service

    actor = get_auth_actor()
    if actor and actor.actor_type == "agent":
        return
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "error_code": 40320,
                "message_key": "errors.instance.no_access",
                "message": "您没有该实例的访问权限",
            },
        )
    await instance_member_service.check_instance_access(instance_id, user, min_role, db)


def _ensure_agent_instance_access(instance_id: str) -> None:
    actor = get_auth_actor()
    if actor and actor.actor_type == "agent" and actor.actor_id != instance_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "error_code": 40320,
                "message_key": "errors.instance.agent_access_forbidden",
                "message": "AI 员工只能访问自己的实例资源",
            },
        )


def _validate_skill_callback_auth(
    payload: LearningCallbackPayload,
    mode: str,
    sig: str | None,
    instance_id: str | None,
) -> None:
    if sig or instance_id:
        if not sig or not instance_id:
            raise BadRequestError("回调签名参数不完整")
        if payload.instance_id != instance_id:
            raise BadRequestError("回调实例与签名参数不匹配")
        if not skill_service.verify_skill_callback_signature(payload, mode, sig):
            raise BadRequestError("回调签名无效")
        return

    if not settings.ALLOW_LEGACY_SKILL_CALLBACKS:
        raise BadRequestError("缺少回调签名参数")

    logger.warning(
        "Allowing legacy unsigned skill callback mode=%s task_id=%s instance_id=%s",
        mode,
        payload.task_id,
        payload.instance_id,
    )


# ═══════════════════════════════════════════════════
#  Skill Market
# ═══════════════════════════════════════════════════


@router.get("/skills")
async def list_skills(
    keyword: str | None = None,
    tag: str | None = None,
    category: str | None = None,
    source: str | None = None,
    visibility: str | None = None,
    sort: str = "popularity",
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_or_agent_dep()),
):
    skills, total = await skill_service.list_skills(
        db, keyword=keyword, tag=tag, category=category, source=source,
        visibility=visibility,
        sort=sort, page=page, page_size=page_size,
    )
    return PaginatedResponse(
        data=skills,
        pagination=Pagination(page=page, page_size=page_size, total=total),
    )


@router.get("/skills/tags")
async def skill_tags_endpoint(
    db: AsyncSession = Depends(get_db),
    _current_user=Depends(_get_current_user_or_agent_dep()),
):
    tags = await skill_service.get_skill_tags(db)
    return ApiResponse(data=[t.model_dump() for t in tags])


@router.get("/skills/featured")
async def featured_skills(
    limit: int = Query(10, ge=1, le=50),
    db: AsyncSession = Depends(get_db),
    _current_user=Depends(_get_current_user_or_agent_dep()),
):
    skills = await skill_service.get_featured_skills(db, limit=limit)
    return ApiResponse(data=skills)


@router.get("/skills/{skill_slug}")
async def get_skill(
    skill_slug: str,
    db: AsyncSession = Depends(get_db),
    _current_user=Depends(_get_current_user_or_agent_dep()),
):
    skill = await skill_service.get_skill(db, skill_slug)
    return ApiResponse(data=skill)


@router.get("/skills/{skill_slug}/variants")
async def skill_variants_endpoint(
    skill_slug: str,
    db: AsyncSession = Depends(get_db),
    _current_user=Depends(_get_current_user_or_agent_dep()),
):
    variants = await skill_service.get_skill_variants(db, skill_slug)
    return ApiResponse(data=variants)


@router.get("/skills/{skill_slug}/synergies")
async def skill_synergies_endpoint(
    skill_slug: str,
    db: AsyncSession = Depends(get_db),
    _current_user=Depends(_get_current_user_or_agent_dep()),
):
    synergies = await skill_service.get_skill_synergies(db, skill_slug)
    return ApiResponse(data=synergies)


@router.get("/skills/{skill_slug}/installed-instances")
async def skill_installed_instances(
    skill_slug: str,
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(get_current_user),
):
    ids = await skill_service.get_skill_installed_instance_ids(db, skill_slug)
    return ApiResponse(data=ids)


@router.put("/skills/{skill_id}")
async def update_skill(
    skill_id: str,
    req: UpdateSkillRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Update skill metadata and manifest. Only skill creator or admin can update."""
    result = await skill_service.update_skill(db, skill_id, req)
    return ApiResponse(data=result)


@router.post("/skills/{skill_id}/republish")
async def republish_skill(
    skill_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Republish skill to market with new version. Increments version and resets review status."""
    result = await skill_service.republish_skill(db, skill_id, user_id=current_user.id)
    return ApiResponse(data=result)


# ═══════════════════════════════════════════════════
#  Instance Skill Management
# ═══════════════════════════════════════════════════


@router.get("/instances/{instance_id}/skill-records")
async def instance_skill_records(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_or_agent_dep()),
):
    _ensure_agent_instance_access(instance_id)
    await _ensure_instance_role(instance_id, current_user, InstanceRole.guest, db)
    skills = await skill_service.get_instance_skill_records(db, instance_id)
    return ApiResponse(data=skills)


@router.get("/instances/{instance_id}/skills")
async def instance_skills(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_or_agent_dep()),
):
    _ensure_agent_instance_access(instance_id)
    await _ensure_instance_role(instance_id, current_user, InstanceRole.guest, db)
    skills = await skill_service.get_instance_skills(db, instance_id)
    return ApiResponse(data=skills)


@router.get("/instances/{instance_id}/commands")
async def instance_slash_commands(
    instance_id: str,
    session_id: str = "",
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_or_agent_dep()),
):
    """引擎自报的斜杠命令，供工作台输入框的 ``/`` 面板填充。

    ``native`` 分三态里的两态：``True`` 是「这个引擎自己解析斜杠命令」，工作台把
    命令原样透传；``False`` 是「没有这条通路」，工作台退回平台侧的兜底展开。
    ``commands`` 为空但 ``native`` 为真，意思是引擎支持、此刻恰好一条都没有，
    与不支持不是一回事。

    **任何失败都回 native=false，不抛 5xx。** 命令面板是锦上添花，引擎不通时聊天
    本身还得能用；一个 500 会把输入框的补全整个打挂。与 ``get_instance_skills``
    在 SkillScanError 上「降级而不清空」是同一个调子。
    """
    _ensure_agent_instance_access(instance_id)
    await _ensure_instance_role(instance_id, current_user, InstanceRole.guest, db)

    from app.services.instance_service import get_instance
    instance = await get_instance(instance_id, db)

    from app.services.runtime.config_adapter import get_config_adapter
    try:
        adapter = get_config_adapter(instance.runtime, instance.agent_key)
    except ValueError:
        return ApiResponse(data={"native": False, "commands": []})

    try:
        from app.services.nfs_mount import remote_fs
        async with remote_fs(instance, db) as fs:
            commands = await adapter.list_slash_commands(
                fs,
                workspace_id=instance.workspace_id or "",
                session_id=session_id or "",
            )
    except Exception:
        logger.warning(
            "list_slash_commands 失败，实例 %s 退回平台兜底", instance_id, exc_info=True,
        )
        return ApiResponse(data={"native": False, "commands": []})

    if commands is None:
        return ApiResponse(data={"native": False, "commands": []})
    return ApiResponse(data={"native": True, "commands": commands})


_SAFE_SKILL_NAME = re.compile(r"^[a-zA-Z0-9_-]+$")


class _SkillContentUpdate(BaseModel):
    content: str


@router.get("/instances/{instance_id}/skills/{skill_name}/content")
async def get_skill_content(
    instance_id: str,
    skill_name: str,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_dep()),
):
    if not _SAFE_SKILL_NAME.match(skill_name):
        raise BadRequestError(message="skill_name 包含非法字符")

    await _ensure_instance_role(instance_id, current_user, InstanceRole.guest, db)
    from app.services.instance_service import get_instance
    instance = await get_instance(instance_id, db)

    from app.services.runtime.registries.runtime_registry import skills_dir_rel_for
    skills_dir = skills_dir_rel_for(instance.runtime, instance.agent_key)

    from app.services.nfs_mount import remote_fs
    async with remote_fs(instance, db) as fs:
        content = await fs.read_text(f"{skills_dir}/{skill_name}/SKILL.md")

    if content is None:
        raise NotFoundError(message=f"Skill '{skill_name}' 不存在")

    return ApiResponse(data={"skill_name": skill_name, "content": content})


@router.put("/instances/{instance_id}/skills/{skill_name}/content")
async def update_skill_content(
    instance_id: str,
    skill_name: str,
    body: _SkillContentUpdate,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_dep()),
):
    if not _SAFE_SKILL_NAME.match(skill_name):
        raise BadRequestError(message="skill_name 包含非法字符")

    await _ensure_instance_role(instance_id, current_user, InstanceRole.editor, db)
    from app.services.instance_service import get_instance
    instance = await get_instance(instance_id, db)

    from app.services.runtime.registries.runtime_registry import skills_dir_rel_for
    skills_dir = skills_dir_rel_for(instance.runtime, instance.agent_key)

    from app.services.nfs_mount import remote_fs
    async with remote_fs(instance, db) as fs:
        existing = await fs.read_text(f"{skills_dir}/{skill_name}/SKILL.md")
        if existing is None:
            raise NotFoundError(message=f"Skill '{skill_name}' 不存在")
        await fs.write_text(f"{skills_dir}/{skill_name}/SKILL.md", body.content)

    return ApiResponse(data={"skill_name": skill_name, "updated": True})


class _ToolsConfigUpdate(BaseModel):
    deny: list[str]


@router.get("/instances/{instance_id}/tools-config")
async def get_tools_config(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_dep()),
):
    """读取实例的工具清单与被禁用的工具名列表。

    ``tools`` 为 null 表示该引擎在实例侧没有可读的工具清单（openclaw 的内置工具
    编译在引擎里），此时前端按内置分组渲染；否则按 ``tools`` 逐项渲染开关。
    """
    from app.services.instance_service import get_instance
    from app.services.nfs_mount import remote_fs
    from app.services.runtime.tool_state_adapter import tool_state_adapter_for

    await _ensure_instance_role(instance_id, current_user, InstanceRole.guest, db)
    instance = await get_instance(instance_id, db)
    adapter = tool_state_adapter_for(instance.runtime, instance.agent_key)

    async with remote_fs(instance, db) as fs:
        try:
            state = await adapter.read(fs)
        except ValueError:
            raise BadRequestError(message="实例配置文件解析失败")

    return ApiResponse(data={
        "engine": instance.runtime,
        "deny": state.deny,
        "tools": None if state.tools is None else [
            {"name": t.name, "description": t.description, "enabled": t.enabled}
            for t in state.tools
        ],
    })


@router.put("/instances/{instance_id}/tools-config")
async def update_tools_config(
    instance_id: str,
    body: _ToolsConfigUpdate,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_dep()),
):
    """把 deny 作为完整禁用集写回（不在其中的工具一律恢复启用）。

    落盘位置随引擎而异（openclaw 写 openclaw.json 的 tools.deny，qwenpaw 写
    agent.json 的 tools.builtin_tools），其余配置原样保留；仅当引擎的配置文件已
    存在时写入，避免生成不完整配置覆盖默认值。
    """
    from app.services.instance_service import get_instance
    from app.services.nfs_mount import remote_fs
    from app.services.runtime.tool_state_adapter import tool_state_adapter_for

    await _ensure_instance_role(instance_id, current_user, InstanceRole.editor, db)
    instance = await get_instance(instance_id, db)
    adapter = tool_state_adapter_for(instance.runtime, instance.agent_key)

    deny = sorted({d for d in body.deny if isinstance(d, str) and d.strip()})

    async with remote_fs(instance, db) as fs:
        try:
            written = await adapter.write(fs, deny)
        except ValueError:
            raise BadRequestError(message="实例配置文件解析失败")
    if not written:
        raise NotFoundError(message="实例配置文件不存在，无法保存工具配置")

    return ApiResponse(data={"deny": deny})


class _SkillsConfigUpdate(BaseModel):
    disabled: list[str]


@router.get("/instances/{instance_id}/skills-config")
async def get_skills_config(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_dep()),
):
    """读取实例被禁用的技能 key 列表；key 为技能目录名。

    禁用仅停止加载，技能文件保留。启停状态存放位置随引擎而异（openclaw 在
    openclaw.json 的 skills.entries，qwenpaw 在工作区 skill.json），由各引擎的
    SkillInstallAdapter 负责解读。"""
    from app.services.instance_service import get_instance
    from app.services.nfs_mount import remote_fs
    from app.services.runtime.skill_install_adapter import skill_state_adapter_for

    await _ensure_instance_role(instance_id, current_user, InstanceRole.guest, db)
    instance = await get_instance(instance_id, db)
    adapter = skill_state_adapter_for(instance.runtime, instance.agent_key)

    async with remote_fs(instance, db) as fs:
        try:
            disabled = await adapter.read_disabled_skills(fs)
        except ValueError:
            disabled = []

    return ApiResponse(data={"disabled": sorted(disabled)})


@router.put("/instances/{instance_id}/skills-config")
async def update_skills_config(
    instance_id: str,
    body: _SkillsConfigUpdate,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_dep()),
):
    """更新被禁用的技能集合（全量覆盖）：不在 disabled 中的技能一律恢复启用。

    落盘格式由各引擎的 SkillInstallAdapter 决定，技能文件本身不受影响；
    仅当引擎的技能清单文件已存在时写入。"""
    from app.services.instance_service import get_instance
    from app.services.nfs_mount import remote_fs
    from app.services.runtime.skill_install_adapter import skill_state_adapter_for

    await _ensure_instance_role(instance_id, current_user, InstanceRole.editor, db)
    instance = await get_instance(instance_id, db)
    adapter = skill_state_adapter_for(instance.runtime, instance.agent_key)

    disabled = {d for d in body.disabled if isinstance(d, str) and d.strip()}

    async with remote_fs(instance, db) as fs:
        try:
            written = await adapter.set_disabled_skills(fs, sorted(disabled))
        except ValueError:
            raise BadRequestError(message="实例配置文件解析失败")
    if not written:
        raise NotFoundError(message="实例配置文件不存在，无法保存技能配置")

    return ApiResponse(data={"disabled": sorted(disabled)})


async def _check_config_version(
    db: AsyncSession, instance_id: str, expected: int | None,
) -> None:
    """技能装卸的乐观锁。比的是快照内容而不是版本号 —— 技能这条路径的版本行是
    惰性 materialize 的，按版本号比会漏掉真实冲突。详见 agent_config_version。
    """
    if expected is None:
        return
    from app.models.instance import Instance
    from app.services import agent_config_version as config_version_service

    inst = await db.get(Instance, instance_id)
    if inst is not None:
        await config_version_service.ensure_version_match(db, inst, expected)


@router.post("/instances/{instance_id}/skills/install")
async def install_skill(
    instance_id: str,
    req: InstallSkillRequest,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_or_agent_dep()),
):
    _ensure_agent_instance_access(instance_id)
    await _ensure_instance_role(instance_id, current_user, InstanceRole.editor, db)
    await _check_config_version(db, instance_id, req.expected_config_version)
    result = await skill_service.install_skill(db, instance_id, req.skill_slug)
    return ApiResponse(data=result)


@router.post("/instances/{instance_id}/skills/uninstall")
async def uninstall_skill(
    instance_id: str,
    req: UninstallSkillRequest,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_or_agent_dep()),
):
    _ensure_agent_instance_access(instance_id)
    await _ensure_instance_role(instance_id, current_user, InstanceRole.editor, db)
    await _check_config_version(db, instance_id, req.expected_config_version)
    result = await skill_service.uninstall_skill(db, instance_id, req.skill_id)
    return ApiResponse(data=result)


@router.get("/instances/{instance_id}/skill-updates")
async def instance_skill_updates(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_or_agent_dep()),
):
    """后台异步检查实例已安装技能在来源 registry（如 SkillHub）上是否有新版本。"""
    _ensure_agent_instance_access(instance_id)
    await _ensure_instance_role(instance_id, current_user, InstanceRole.guest, db)
    updates = await skill_service.check_instance_skill_updates(db, instance_id)
    return ApiResponse(data=updates)


@router.post("/instances/{instance_id}/skills/update-all")
async def update_instance_skills(
    instance_id: str,
    req: UpdateInstanceSkillsRequest,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_or_agent_dep()),
):
    """一键更新：把实例上有新版本的已安装技能轻量刷新到 registry 最新版本。"""
    _ensure_agent_instance_access(instance_id)
    await _ensure_instance_role(instance_id, current_user, InstanceRole.editor, db)
    result = await skill_service.update_instance_skills(
        db, instance_id, skill_ids=req.skill_ids,
    )
    return ApiResponse(data=result)


@router.post("/instances/{instance_id}/skills/create")
async def create_skill_from_agent(
    instance_id: str,
    req: CreateSkillRequest,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_dep()),
):
    await _ensure_instance_role(instance_id, current_user, InstanceRole.editor, db)
    result = await skill_service.trigger_skill_creation(db, instance_id, req.creation_prompt)
    return ApiResponse(data=result)


# ═══════════════════════════════════════════════════
#  Learning Plugin Callbacks (no auth - internal)
# ═══════════════════════════════════════════════════


@router.post("/skills/learning-callback")
async def learning_callback(
    payload: LearningCallbackPayload,
    sig: str | None = Query(None),
    instance_id: str | None = Query(None),
    db: AsyncSession = Depends(get_db),
):
    _validate_skill_callback_auth(payload, "learn", sig, instance_id)
    result = await skill_service.handle_learning_callback(db, payload)
    return ApiResponse(data=result)


@router.post("/skills/creation-callback")
async def creation_callback(
    payload: LearningCallbackPayload,
    sig: str | None = Query(None),
    instance_id: str | None = Query(None),
    db: AsyncSession = Depends(get_db),
):
    _validate_skill_callback_auth(payload, "create", sig, instance_id)
    result = await skill_service.handle_creation_callback(db, payload)
    return ApiResponse(data=result)


@router.post("/skills/forgetting-callback")
async def forgetting_callback(
    payload: LearningCallbackPayload,
    sig: str | None = Query(None),
    instance_id: str | None = Query(None),
    db: AsyncSession = Depends(get_db),
):
    _validate_skill_callback_auth(payload, "forget", sig, instance_id)
    result = await skill_service.handle_forgetting_callback(db, payload)
    return ApiResponse(data=result)


# ═══════════════════════════════════════════════════
#  Admin
# ═══════════════════════════════════════════════════


@router.get("/admin/skills/stats")
async def admin_skill_stats(
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(get_current_user),
):
    stats = await skill_service.get_skill_stats(db)
    return ApiResponse(data=stats.model_dump())


@router.get("/admin/skills/pending-review")
async def admin_pending_review_skills(
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(get_current_user),
):
    skills = await skill_service.get_pending_review_skills(db)
    return ApiResponse(data=skills)


@router.get("/admin/skills/activity")
async def admin_skill_activity(
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(get_current_user),
):
    activity = await skill_service.get_skill_activity(db, limit=limit)
    return ApiResponse(data=activity)


@router.get("/admin/skills/matrix")
async def admin_skill_matrix(
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(get_current_user),
):
    matrix = await skill_service.get_skill_matrix(db)
    return ApiResponse(data=matrix)


@router.get("/admin/skills/co-install")
async def admin_co_install(
    min_count: int = Query(2, ge=1),
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(get_current_user),
):
    pairs = await skill_service.get_co_install_analysis(db, min_count=min_count)
    return ApiResponse(data=[p.model_dump() for p in pairs])


@router.get("/admin/skills")
async def admin_list_skills(
    keyword: str | None = None,
    category: str | None = None,
    is_published: bool | None = None,
    sort: str = "newest",
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(get_current_user),
):
    skills, total = await skill_service.admin_list_skills(
        db, keyword=keyword, category=category, is_published=is_published,
        sort=sort, page=page, page_size=page_size,
    )
    return PaginatedResponse(
        data=skills,
        pagination=Pagination(page=page, page_size=page_size, total=total),
    )


@router.post("/admin/skills")
async def admin_create_skill(
    req: SkillCreateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    skill = await skill_service.create_skill(db, req, user_id=current_user.id)
    return ApiResponse(data=skill)


@router.put("/admin/skills/{skill_id}")
async def admin_update_skill(
    skill_id: str,
    req: UpdateSkillRequest,
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(get_current_user),
):
    result = await skill_service.update_skill(db, skill_id, req)
    return ApiResponse(data=result)


@router.post("/admin/skills/{skill_id}/unpublish")
async def admin_unpublish_skill(
    skill_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Unpublish a skill from the market. Only admin can unpublish."""
    result = await skill_service.unpublish_skill(db, skill_id, user_id=current_user.id)
    return ApiResponse(data=result)


@router.delete("/admin/skills/{skill_id}")
async def admin_delete_skill(
    skill_id: str,
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(get_current_user),
):
    result = await skill_service.soft_delete_skill(db, skill_id)
    return ApiResponse(data=result)


@router.put("/admin/skills/{skill_id}/review")
async def admin_review_skill(
    skill_id: str,
    req: ReviewRequest,
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(get_current_user),
):
    result = await skill_service.review_skill(db, skill_id, req.action, req.reason)
    return ApiResponse(data=result)


# ═══════════════════════════════════════════════════
#  Manual Skill Creation & Publishing
# ═══════════════════════════════════════════════════


@router.post("/skills/manual")
async def create_manual_skill(
    req: ManualSkillCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    # New format: skill_files; backward compat: skill_content
    if req.skill_files:
        skill_data = {"name": req.slug, "files": [f.model_dump() for f in req.skill_files]}
    elif req.skill_content:
        skill_data = {"name": req.slug, "content": req.skill_content}
    else:
        raise BadRequestError("必须提供 skill_files 或 skill_content")

    gene_req = SkillCreateRequest(
        name=req.name,
        slug=req.slug,
        description=req.description or f"Manual skill skill: {req.name}",
        short_description=req.short_description,
        category=req.category,
        source="manual",
        version=req.version,
        is_published=False,
        manifest={"skill": skill_data},
    )
    gene_data = await skill_service.create_skill(
        db, gene_req, user_id=current_user.id,
    )
    if req.instance_id:
        await skill_service.install_skill_prerestart(req.instance_id, req.slug)
    return ApiResponse(data=gene_data)


def _validate_skill_package_upload(file: UploadFile) -> None:
    filename = (file.filename or "").lower()
    if not filename.endswith(skill_service.SKILL_PACKAGE_EXTENSIONS):
        raise BadRequestError(
            "只支持 .zip / .skill / .tar / .tar.gz 格式技能包",
            message_key="errors.skill_package.unsupported_extension",
        )


@router.post("/skills/parse-skill-package")
async def parse_skill_package_endpoint(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
):
    """Parse a skill package and return its metadata without persisting anything."""
    _validate_skill_package_upload(file)
    content = await file.read()
    parsed = skill_service.parse_skill_package(content)
    return ApiResponse(data={
        "name": parsed["name"],
        "description": parsed["description"],
        "slug_suggestion": parsed["slug_suggestion"],
        "file_count": len(parsed["skill_files"]),
    })


@router.post("/skills/manual-from-zip")
async def create_manual_skill_from_zip(
    file: UploadFile = File(...),
    name: str = Form(None),
    slug: str = Form(None),
    description: str = Form(None),
    version: str = Form("1.0.0"),
    category: str = Form(None),
    instance_id: str = Form(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Create a skill from a .zip / .skill package upload."""
    _validate_skill_package_upload(file)
    content = await file.read()
    parsed = skill_service.parse_skill_package(content)

    final_name = (name or "").strip() or parsed["name"]
    final_slug = (slug or "").strip() or parsed["slug_suggestion"]
    final_description = (description or "").strip() or parsed["description"]

    gene_req = SkillCreateRequest(
        name=final_name,
        slug=final_slug,
        description=final_description,
        category=category,
        source="manual",
        version=version,
        is_published=not bool(instance_id),
        manifest={"skill": {"name": final_slug, "files": parsed["skill_files"]}},
        tags=["uploaded"],
    )
    gene_data = await skill_service.create_skill(
        db, gene_req, user_id=current_user.id,
    )
    if instance_id:
        await skill_service.install_skill_prerestart(instance_id, final_slug)
    else:
        from sqlalchemy import select as sa_select

        from app.models.skill import Skill, SkillReviewStatus
        result = await db.execute(
            sa_select(Skill).where(Skill.id == gene_data["id"])
        )
        gene_obj = result.scalar_one()
        gene_obj.review_status = SkillReviewStatus.pending_admin
        await db.commit()
        gene_data["review_status"] = SkillReviewStatus.pending_admin
    return ApiResponse(data=gene_data)


@router.post("/skills/{skill_id}/publish-to-market")
async def publish_skill_to_market(
    skill_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await skill_service.publish_skill_to_market(
        db, skill_id, user_id=current_user.id,
    )
    return ApiResponse(data=result)


# ═══════════════════════════════════════════════════
#  Agent Migration Bundle Export
# ═══════════════════════════════════════════════════


@router.get("/instances/{instance_id}/export")
async def export_instance_bundle_endpoint(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_dep()),
):
    """导出智能体迁移包(.dca)：人设 + 技能文件 + 白名单记忆文件。要求实例 running。"""
    from urllib.parse import quote

    from fastapi.responses import Response

    from app.core.exceptions import AppException
    from app.models.instance import InstanceStatus
    from app.services import agent_bundle_service
    from app.services.instance_service import get_instance

    instance = await get_instance(instance_id, db)
    if instance.status != InstanceStatus.running:
        raise AppException(
            code=50300,
            message="实例未运行，无法导出",
            message_key="errors.enterprise_files.instance_not_running",
            status_code=503,
        )
    skills = await skill_service.get_instance_skill_records(db, instance_id)
    data = await agent_bundle_service.export_instance_bundle(
        instance, db, skills=skills, edition="ee",
    )
    base = instance.slug or instance.agent_display_name or "agent"
    filename = quote(f"{base}.dca", safe="")
    return Response(
        content=data,
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )


# ═══════════════════════════════════════════════════
#  Agent Migration Bundle Import
# ═══════════════════════════════════════════════════

BUNDLE_UPLOAD_EXTENSIONS = (".dca", ".zip")


def _validate_bundle_upload(file: UploadFile) -> None:
    filename = (file.filename or "").lower()
    if not filename.endswith(BUNDLE_UPLOAD_EXTENSIONS):
        raise BadRequestError(
            "只支持 .dca / .zip 迁移包",
            message_key="errors.agent_bundle.unsupported_extension",
        )


@router.post("/agent-bundles/parse")
async def parse_agent_bundle_endpoint(
    file: UploadFile = File(...),
    _current_user: User = Depends(get_current_user),
):
    """解析迁移包并返回摘要（人设 + 技能清单 + 记忆清单），不落库。"""
    from app.services import agent_bundle_service

    _validate_bundle_upload(file)
    content = await file.read()
    parsed = agent_bundle_service.parse_bundle(content)
    return ApiResponse(data=agent_bundle_service.bundle_summary(parsed["manifest"]))


@router.post("/instances/{instance_id}/import-bundle")
async def import_agent_bundle_endpoint(
    instance_id: str,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current_user=Depends(_get_current_user_dep()),
):
    """把迁移包应用到一个已部署(running)的全新智能体：人设 + 技能 + 记忆。"""
    from app.core.exceptions import AppException
    from app.models.instance import InstanceStatus
    from app.services import agent_bundle_service
    from app.services.instance_service import get_instance

    _validate_bundle_upload(file)
    instance = await get_instance(instance_id, db)
    if instance.status != InstanceStatus.running:
        raise AppException(
            code=50300,
            message="实例未运行，无法导入",
            message_key="errors.enterprise_files.instance_not_running",
            status_code=503,
        )
    content = await file.read()
    report = await agent_bundle_service.apply_bundle_to_instance(
        instance, db, content, user_id=current_user.id,
    )
    return ApiResponse(data=report)
