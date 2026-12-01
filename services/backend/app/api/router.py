"""Central router that aggregates all API sub-routers."""

from fastapi import APIRouter, Depends

from app.api.audit import router as audit_router
from app.api.auth import router as auth_router
from app.api.blackboard import router as blackboard_router
from app.api.channel_configs import router as channel_config_router
from app.api.clusters import router as cluster_router
from app.api.conversations import router as conversation_router
from app.api.deploy import router as deploy_router

# EE 保留路由
from app.api.ee.audit import router as ee_audit_router
from app.api.ee.llm_analytics import router as llm_analytics_router
from app.api.engine_versions import (
    engine_version_read_router,
    engine_version_write_router,
)
from app.api.engines import router as engine_router
from app.api.environments import (
    environment_read_router,
    environment_write_router,
)
from app.api.events import router as events_router
from app.api.external import router as external_api_router
from app.api.external_knowledge_apis import router as external_knowledge_api_router
from app.api.instance_templates import router as instance_template_router
from app.api.instances import (
    instance_read_router,
    instance_write_router,
)
from app.api.knowledge_bases import router as knowledge_router
from app.api.llm_keys import router as llm_keys_router
from app.api.mcp import router as mcp_router
from app.api.observability import router as observability_router
from app.api.organizations import (
    router as organization_router,
    write_router as organization_write_router,
)
from app.api.performance import router as performance_router
from app.api.portal.agent_trace import router as agent_trace_router
from app.api.portal.channel_configs import router as portal_channel_config_router
from app.api.portal.clusters import router as portal_cluster_router, write_router as portal_cluster_write_router
from app.api.portal.deploy import router as portal_deploy_router
from app.api.portal.dispatch import router as dispatch_router
from app.api.portal.events import router as portal_events_router
from app.api.portal.instance_api_keys import router as portal_instance_api_keys_router
from app.api.portal.instance_files import router as portal_instance_files_router
from app.api.portal.instance_members import router as portal_instance_members_router
from app.api.portal.instance_schedules import router as portal_instance_schedules_router
from app.api.portal.instance_terminal import router as portal_instance_terminal_router
from app.api.portal.instance_webhooks import router as portal_instance_webhooks_router
from app.api.portal.instances import router as portal_instance_router
from app.api.portal.mcp import router as portal_mcp_router
from app.api.portal.memory import router as portal_memory_router
from app.api.portal.platform_overview import router as platform_overview_router

# Re-export project router for modules that need to reference it
from app.api.portal.projects import (
    router as portal_projects_router,
    router as project_router,  # noqa: E402,F401
)
from app.api.portal.quality import router as quality_router
from app.api.portal.sessions_admin import router as sessions_admin_router
from app.api.portal.task_cases import router as task_case_router
from app.api.portal.triage import router as triage_router
from app.api.portal.workbench import router as workbench_router
from app.api.portal.workbench_schedules import router as workbench_schedules_router
from app.api.registry import router as registry_router
from app.api.runtime_platform import router as runtime_platform_router
from app.api.security_ws import router as security_ws_router
from app.api.settings import router as settings_router
from app.api.skills import router as skill_router
from app.api.sop import router as sop_router
from app.api.spec_presets import router as spec_presets_router
from app.api.storage import router as storage_router
from app.api.system_init import router as system_init_router
from app.api.templates import router as template_router
from app.api.trust import router as trust_router
from app.api.tunnel import router as tunnel_router
from app.api.users import router as user_admin_router
from app.api.webhooks import router as webhook_router  # noqa: F401 — 由 app.main 导入挂载
from app.api.workspace_deploys import router as workspace_deploys_router
from app.api.workspaces import router as workspace_router
from app.core.config import settings
from app.core.deps import _get_current_user_dep, require_admin
from app.core.exceptions import ForbiddenError, NotFoundError

# ── Portal 公共 API（/api/v1）──────────────────────────────
# Portal 使用 portal/ 下的独立路由，内置实例级权限检查。

api_router = APIRouter()


@api_router.get("/health", tags=["系统"])
async def health_check():
    """StaffOS backend health probe."""
    return {"status": "ok"}


@api_router.get("/system/info", tags=["系统"])
async def system_info():
    """暴露版本信息，供前端初始化使用。"""
    return {
    "edition": "ce",
    "version": settings.APP_VERSION,
    "features": [],
    }


@api_router.get("/system/capabilities", tags=["系统"])
async def system_capabilities():
    """暴露系统能力状态（如文件上传是否可用），供前端控制 UI 状态。"""
    from app.services import storage_service
    return {
        "file_upload_enabled": storage_service.is_configured(),
        # 新建智能体默认挂共享宿主还是独占容器。建实例向导据此决定默认勾选哪一项，
        # 以及要不要显示规格 / 镜像版本 / 集群 —— 这三项在共享模式下不生效，
        # 摆出来让用户选、后端却照抄宿主，比不显示更糟
        "shared_host_default_attach": settings.SHARED_HOST_DEFAULT_ATTACH,
    }


@api_router.get("/files/local/{file_key:path}", tags=["文件"])
async def serve_local_file(file_key: str, expires: str = "", sig: str = ""):
    """Serve a local file using HMAC-signed URL (no Bearer token required)."""
    from fastapi.responses import FileResponse

    from app.services import storage_service

    if storage_service._use_s3():
        raise NotFoundError("对象存储启用时不提供本地文件服务", "errors.storage.local_file_disabled")

    if not expires or not sig:
        raise ForbiddenError("缺少签名参数", "errors.storage.signature_missing")

    if not storage_service.verify_signature(file_key, expires, sig):
        raise ForbiddenError("签名无效或已过期", "errors.storage.signature_invalid")

    file_path = storage_service._get_local_dir() / file_key
    if not file_path.is_file():
        raise NotFoundError("文件不存在", "errors.storage.file_not_found")

    return FileResponse(file_path)


api_router.include_router(system_init_router, tags=["系统初始化"])
api_router.include_router(auth_router, prefix="/auth", tags=["认证"])
api_router.include_router(audit_router, prefix="/audit", tags=["操作审计"])
api_router.include_router(portal_cluster_router, prefix="/clusters", tags=["集群"])
api_router.include_router(portal_cluster_write_router, prefix="/clusters", tags=["集群"],
    dependencies=[Depends(require_admin)])
api_router.include_router(portal_deploy_router, prefix="/deploy", tags=["部署"])
api_router.include_router(portal_events_router, prefix="/events", tags=["事件"])
api_router.include_router(portal_instance_router, prefix="/instances", tags=["实例"])
api_router.include_router(portal_instance_members_router, prefix="/instances", tags=["实例成员"])
api_router.include_router(portal_instance_api_keys_router, prefix="/instances", tags=["实例 API Key"])
api_router.include_router(portal_instance_webhooks_router, prefix="/instances", tags=["实例 Webhook"])
api_router.include_router(portal_instance_schedules_router, prefix="/instances", tags=["实例定时任务"])
api_router.include_router(portal_instance_terminal_router, prefix="/instances", tags=["实例终端"])
api_router.include_router(portal_channel_config_router, prefix="/instances", tags=["Channel 配置"])
api_router.include_router(portal_mcp_router, prefix="/instances", tags=["MCP"])
api_router.include_router(portal_instance_files_router, prefix="/instances", tags=["实例文件"])
api_router.include_router(portal_memory_router, prefix="/instances", tags=["记忆管理"])
api_router.include_router(organization_router, prefix="/organizations", tags=["机构"])
api_router.include_router(organization_write_router, prefix="/organizations", tags=["机构"],
    dependencies=[Depends(require_admin)])
api_router.include_router(user_admin_router, prefix="/users", tags=["用户管理"],
    dependencies=[Depends(require_admin)])
api_router.include_router(llm_keys_router, tags=["LLM Key 管理"])
api_router.include_router(performance_router, tags=["绩效"])
api_router.include_router(registry_router, prefix="/registry", tags=["镜像仓库"])
api_router.include_router(settings_router, prefix="/settings", tags=["系统配置"],
    dependencies=[Depends(require_admin)])
api_router.include_router(spec_presets_router, prefix="/spec-presets", tags=["规格预设"])
api_router.include_router(storage_router, prefix="/storage-classes", tags=["存储"])
api_router.include_router(template_router, prefix="/workspaces", tags=["办公室模板"])
api_router.include_router(workspace_deploys_router, prefix="/workspaces", tags=["办公室模板部署"])
api_router.include_router(workspace_router, prefix="/workspaces", tags=["工作区"])
api_router.include_router(knowledge_router, prefix="/knowledge-bases", tags=["知识库"])
api_router.include_router(external_knowledge_api_router, prefix="/external-knowledge-apis", tags=["外部知识库 API"])
api_router.include_router(blackboard_router, prefix="/workspaces", tags=["黑板讨论区"])
api_router.include_router(conversation_router, prefix="/workspaces", tags=["群聊"])

api_router.include_router(observability_router, prefix="/workspaces", tags=["可观测性"])
api_router.include_router(trust_router, prefix="/workspaces", tags=["渐进式信任"])
api_router.include_router(instance_template_router, tags=["AI 员工模板"])
api_router.include_router(skill_router, tags=["技能管理"])
api_router.include_router(sop_router, tags=["SOP"])
api_router.include_router(engine_router, prefix="/engines", tags=["工作引擎"])
api_router.include_router(environment_read_router, prefix="/environments", tags=["托管环境"])
api_router.include_router(environment_write_router, prefix="/environments", tags=["托管环境"],
    dependencies=[Depends(require_admin)])
api_router.include_router(engine_version_read_router, prefix="/engine-versions", tags=["引擎版本"])
api_router.include_router(engine_version_write_router, prefix="/engine-versions", tags=["引擎版本"],
    dependencies=[Depends(require_admin)])
api_router.include_router(security_ws_router, tags=["安全评估"])
api_router.include_router(tunnel_router, tags=["Agent Tunnel"])
api_router.include_router(workbench_router, prefix="/workbench", tags=["智能工作台"])
api_router.include_router(workbench_schedules_router, prefix="/workbench", tags=["智能工作台定时任务"])
api_router.include_router(sessions_admin_router, prefix="/workbench", tags=["会话管理"],
    dependencies=[Depends(require_admin)])
api_router.include_router(agent_trace_router, prefix="/workbench", tags=["日志审计"],
    dependencies=[Depends(require_admin)])
api_router.include_router(triage_router, prefix="/workbench/triage", tags=["智能体分诊"])
api_router.include_router(dispatch_router, prefix="/workbench/dispatch", tags=["统一工作入口"])
api_router.include_router(platform_overview_router, prefix="/platform-overview", tags=["运维概览"])
api_router.include_router(portal_projects_router, prefix="/projects", tags=["项目"])
api_router.include_router(quality_router, prefix="/quality", tags=["质量评估"])
api_router.include_router(task_case_router, prefix="/task-cases", tags=["案例库"])

# ── 外部 API（API Key 认证，非 JWT）─────────────────────────
api_router.include_router(external_api_router, prefix="/external", tags=["外部 API"])

# ── EE 保留路由（Portal 侧）─────────────────────────────────
api_router.include_router(llm_analytics_router, prefix="/llm-analytics", tags=["LLM 用量报表"])

# ── 管理平台 Admin API（/api/v1/admin）─────────────────────
# Admin 使用原有路由模块，通过 dependencies 注入角色检查。

admin_router = APIRouter()

# 基础路由（无额外角色限制）
admin_router.include_router(auth_router, prefix="/auth", tags=["Admin - 认证"])
admin_router.include_router(template_router, prefix="/workspaces", tags=["Admin - 办公室模板"])
admin_router.include_router(workspace_deploys_router, prefix="/workspaces", tags=["Admin - 办公室模板部署"])
admin_router.include_router(workspace_router, prefix="/workspaces", tags=["Admin - 工作区"])
admin_router.include_router(blackboard_router, prefix="/workspaces", tags=["Admin - 黑板讨论区"])
admin_router.include_router(conversation_router, prefix="/workspaces", tags=["Admin - 群聊"])

admin_router.include_router(observability_router, prefix="/workspaces", tags=["Admin - 可观测性"])
admin_router.include_router(trust_router, prefix="/workspaces", tags=["Admin - 渐进式信任"])
admin_router.include_router(channel_config_router, prefix="/instances", tags=["Admin - Channel 配置"])
admin_router.include_router(mcp_router, prefix="/instances", tags=["Admin - MCP"])

# 认证用户即可访问（只读）
admin_router.include_router(instance_read_router, prefix="/instances",
    tags=["Admin - 实例(读)"],
    dependencies=[Depends(_get_current_user_dep())])
admin_router.include_router(events_router, prefix="/events",
    tags=["Admin - 事件"],
    dependencies=[Depends(_get_current_user_dep())])
admin_router.include_router(storage_router, prefix="/storage-classes",
    tags=["Admin - 存储"],
    dependencies=[Depends(_get_current_user_dep())])

# admin 级别（实例操作 + 部署 + 集群、配置、技能、密钥等）
admin_router.include_router(instance_write_router, prefix="/instances",
    tags=["Admin - 实例(写)"],
    dependencies=[Depends(require_admin)])
admin_router.include_router(deploy_router, prefix="/deploy",
    tags=["Admin - 部署"],
    dependencies=[Depends(require_admin)])
admin_router.include_router(cluster_router, prefix="/clusters",
    tags=["Admin - 集群"],
    dependencies=[Depends(require_admin)])
admin_router.include_router(settings_router, prefix="/settings",
    tags=["Admin - 系统配置"],
    dependencies=[Depends(require_admin)])
admin_router.include_router(spec_presets_router, prefix="/spec-presets",
    tags=["Admin - 规格预设"])
admin_router.include_router(skill_router,
    tags=["Admin - 技能管理"],
    dependencies=[Depends(require_admin)])
admin_router.include_router(sop_router,
    tags=["Admin - SOP"],
    dependencies=[Depends(require_admin)])
admin_router.include_router(llm_keys_router,
    tags=["Admin - LLM Key 管理"],
    dependencies=[Depends(require_admin)])
admin_router.include_router(registry_router, prefix="/registry",
    tags=["Admin - 镜像仓库"],
    dependencies=[Depends(require_admin)])
admin_router.include_router(runtime_platform_router, prefix="/runtime",
    tags=["Admin - 运行时平台"],
    dependencies=[Depends(_get_current_user_dep())])
admin_router.include_router(environment_read_router, prefix="/environments",
    tags=["Admin - 托管环境(读)"],
    dependencies=[Depends(_get_current_user_dep())])
admin_router.include_router(environment_write_router, prefix="/environments",
    tags=["Admin - 托管环境(写)"],
    dependencies=[Depends(require_admin)])
admin_router.include_router(engine_version_read_router, prefix="/engine-versions",
    tags=["Admin - 引擎版本(读)"],
    dependencies=[Depends(_get_current_user_dep())])
admin_router.include_router(engine_version_write_router, prefix="/engine-versions",
    tags=["Admin - 引擎版本(写)"],
    dependencies=[Depends(require_admin)])
admin_router.include_router(tunnel_router, tags=["Admin - Agent Tunnel"],
    dependencies=[Depends(require_admin)])
admin_router.include_router(organization_router, prefix="/organizations",
    tags=["Admin - 机构"],
    dependencies=[Depends(_get_current_user_dep())])
admin_router.include_router(organization_write_router, prefix="/organizations",
    tags=["Admin - 机构"],
    dependencies=[Depends(require_admin)])
admin_router.include_router(user_admin_router, prefix="/users",
    tags=["Admin - 用户管理"],
    dependencies=[Depends(require_admin)])

# ── EE 保留路由（Admin 侧）─────────────────────────────────
admin_router.include_router(ee_audit_router, prefix="/audit", tags=["Admin - 操作审计"])
admin_router.include_router(llm_analytics_router, prefix="/llm-analytics", tags=["Admin - LLM 用量报表"])
