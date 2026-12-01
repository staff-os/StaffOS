"""Portal workbench API endpoints — agent workbench for 1:1 AI chat."""

import asyncio
import json
import logging
import mimetypes
import time
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Query, UploadFile
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import async_session_factory, get_db, get_project_scope
from app.core.exceptions import BadRequestError, ForbiddenError, NotFoundError
from app.core.security import get_current_user
from app.models.agent_run import AgentRun
from app.models.user import User
from app.models.workbench_session import SessionKind, WorkbenchSession
from app.models.workspace_message import WorkspaceMessage
from app.schemas.common import ApiResponse
from app.services import session_budget, workbench_service
from app.services.knowledge import agent_prompt
from app.services.run_stream_hub import RunStreamHub, spawn_pump
from app.services.tunnel_stream_consumer import (
    APPROVAL_ANSWER_MAX_CHARS,
    APPROVAL_ANSWERS_MAX_ITEMS,
    apply_approval_frame,
)

if TYPE_CHECKING:
    from app.models.instance import Instance

logger = logging.getLogger(__name__)

router = APIRouter()

MAX_UPLOAD_SIZE = 20 * 1024 * 1024


def _map_tool_source(name: str, data: dict[str, Any]):
    """按工具名与事件 kind 判定工具卡片的来源标签（内置 / 技能 / MCP / Shell / 插件）。

    分类规则收在 app.services.tool_source，三条引擎链路共用一份，别再各写各的。
    """
    from app.services.tool_source import map_tool_source

    return map_tool_source(name, data.get("kind"))


# ── 会话沙箱产物识别 ─────────────────────────────────────
# 工具名单、路径归一化与产物构造提取到 app.services.session_artifacts（全局调度
# 编排同用，见该模块文档），这里保留原调用名。
from app.services.outcome_grader import (  # noqa: E402
    ArtifactRef as OutcomeArtifactRef,
    Deliverable as OutcomeDeliverable,
)
from app.services.session_artifacts import (  # noqa: E402
    AGENT_WORKSPACE_REL as _AGENT_WORKSPACE_REL,
    FILE_WRITE_TOOLS as _FILE_WRITE_TOOLS,
    SEND_FILE_TOOLS as _SEND_FILE_TOOLS,
    SESSION_DIR_PATTERN as _SESSION_DIR_PATTERN,
    SESSION_ID_PATTERN as _SESSION_ID_PATTERN,
    build_file_artifact as _build_file_artifact,
    extract_file_path_arg as _extract_file_path_arg,
    normalize_sandbox_relpath as _normalize_sandbox_relpath,
    qwenpaw_tool_result_ok as _qwenpaw_tool_result_ok,
    session_dir_prompt as _session_dir_prompt,
)
from app.services.session_tasks import (  # noqa: E402
    emit_task_event,
    extract_task_envelope,
    sweep_unlinked_tasks,
)
from app.services.task_acceptance import grade_touched_tasks  # noqa: E402

# 黑板共享文件工具（含 hermes 桥接别名，小写比较）。upload_file 成功后把上传的
# 共享文件登记为产物，保证对话产出的交付物在右侧文件面板可见、可下载——
# 这条链路不依赖 agent 把本地副本留在会话沙箱目录里。
_SHARED_FILE_TOOLS = frozenset({"staffos_shared_files"})

# openclaw 自身管理的 canvas 目录：由 openclaw 按实例统一落盘，无法从平台侧按会话
# 分目录，作为会话隔离的文档化例外放行只读访问（对话里的 canvas 链接靠它下载）。
_AGENT_CANVAS_REL = ".openclaw/canvas"


def _workspace_rel_for_runtime(
    runtime: str | None, agent_key: str | None = None,
) -> str:
    """按 runtime + agent_key 返回工作区相对路径（相对 pod /root/）。

    实现提取到 runtime_registry.workspace_rel_for_runtime（群聊产物目录同用）。
    """
    from app.services.runtime.registries.runtime_registry import (
        workspace_rel_for_runtime,
    )
    return workspace_rel_for_runtime(runtime, agent_key)


def _canvas_rel_for_runtime(runtime: str | None) -> str | None:
    """按 runtime 返回 canvas 目录相对路径，不支持 canvas 的引擎返回 None。

    canvas 是 openclaw 专有功能，其他引擎没有对应的脚手架目录。
    """
    from app.services.runtime.registries.runtime_registry import spec_of

    # runtime 为空是存量数据，按 openclaw 处理
    if spec_of(runtime or "openclaw").has_canvas:
        return _AGENT_CANVAS_REL
    return None


def _resolve_session_path(
    session_id: str,
    user_path: str,
    workspace_rel: str = _AGENT_WORKSPACE_REL,
    canvas_rel: str | None = _AGENT_CANVAS_REL,
    sibling_session_ids: frozenset[str] = frozenset(),
) -> str:
    """把用户传入的浏览/下载路径强制解析到 session 子目录前缀下。

    - 空 path -> ``{workspace_rel}/{session_id}``
    - 已含本 session 前缀 -> 原样返回
    - ``{canvas_rel}`` 子树 -> 原样放行（openclaw 管理的共享 canvas 目录；
      canvas_rel 为 None 时跳过此检查）
    - 含 *sibling_session_ids* 里的 session 前缀 -> 原样放行。调用方须先确认
      这些会话同属当前用户、同一 AI 员工实例（见 ``_sibling_session_allowance``）
    - 含其他 session 前缀 -> 拒绝（ForbiddenError，防越权访问其他会话文件）
    - workspace 根或更上层 -> 拒绝
    - 含 ``..`` -> 拒绝
    - 相对路径 ``X`` -> ``{workspace_rel}/{session_id}/X``
    """
    if not session_id or not _SESSION_ID_PATTERN.match(session_id):
        raise ForbiddenError(
            message="非法会话标识",
            message_key="errors.enterprise_files.invalid_path",
        )
    session_root = f"{workspace_rel}/{session_id}"
    if not user_path:
        return session_root
    p = user_path.strip().replace("\\", "/")
    if not p:
        return session_root
    if ".." in p.split("/"):
        raise ForbiddenError(
            message="非法路径",
            message_key="errors.enterprise_files.invalid_path",
        )
    if p == session_root or p.startswith(session_root + "/"):
        return p
    if canvas_rel and (p == canvas_rel or p.startswith(canvas_rel + "/")):
        return p
    for sibling in sibling_session_ids:
        sibling_root = f"{workspace_rel}/{sibling}"
        if p == sibling_root or p.startswith(sibling_root + "/"):
            return p
    if p.startswith(workspace_rel + "/"):
        # 路径在 workspace 下但不在本 session 下 -> 越权
        raise ForbiddenError(
            message="无权访问此路径",
            message_key="errors.enterprise_files.blocked_path",
        )
    if p == workspace_rel or not p.startswith(workspace_rel):
        # workspace 根或更上层路径拒绝；以 / 或 . 开头视为非法隐藏/绝对路径
        if p.startswith("/") or p.startswith("."):
            raise ForbiddenError(
                message="无权访问此路径",
                message_key="errors.enterprise_files.blocked_path",
            )
        return f"{session_root}/{p.lstrip('/')}"
    raise ForbiddenError(
        message="无权访问此路径",
        message_key="errors.enterprise_files.blocked_path",
    )


# ── Run 产物快照兜底 ─────────────────────────────────────
# 快照 diff 逻辑提取到 app.services.sandbox_snapshot（群聊消息附件同用），
# 这里保留原调用名。
from app.services.sandbox_snapshot import (  # noqa: E402
    diff_snapshot as _diff_snapshot,
    merge_artifact_candidates as _merge_artifact_candidates,
    probe_sandbox_file as _probe_sandbox_file,
    select_delivered_artifacts as _select_run_artifacts,
    snapshot_sandbox_files as _snapshot_session_files,
)


def _extract_shared_file_info(result: Any) -> dict[str, Any] | None:
    """从共享文件工具 upload_file 的结果里提取 {id, name, size}。

    channel 的 jsonResult 返回 ``{content: [{type: "text", text: <json>}], details: <payload>}``，
    payload 为后端 ApiResponse ``{code, ..., data: FileInfo}``。逐层防御式解析，
    结构不符时返回 None（不登记产物，不影响主流程）。
    """
    payload: Any = None
    if isinstance(result, dict):
        payload = result.get("details")
        if payload is None:
            content = result.get("content")
            if isinstance(content, list) and content and isinstance(content[0], dict):
                text = content[0].get("text")
                if isinstance(text, str):
                    try:
                        payload = json.loads(text)
                    except ValueError:
                        payload = None
    elif isinstance(result, str):
        try:
            payload = json.loads(result)
        except ValueError:
            payload = None
    if not isinstance(payload, dict):
        return None
    data = payload.get("data")
    if not isinstance(data, dict):
        data = payload
    file_id = data.get("id")
    name = data.get("name")
    if not (isinstance(file_id, str) and file_id and isinstance(name, str) and name):
        return None
    if data.get("is_directory") is True:
        return None
    size = data.get("file_size")
    return {
        "id": file_id,
        "name": name,
        "size": size if isinstance(size, int) else None,
    }


def _build_shared_file_artifact(session_id: str, info: dict[str, Any]):
    """据黑板共享文件信息构造带鉴权下载 URL 的文件产物。"""
    from app.schemas.agent_event import Artifact, ArtifactKind

    url = (
        f"/workbench/shared-files/download?session_id={quote(session_id, safe='')}"
        f"&file_id={quote(info['id'], safe='')}"
    )
    mime, _ = mimetypes.guess_type(info["name"])
    return Artifact(
        id=f"shared:{info['id']}",
        kind=ArtifactKind.FILE,
        name=info["name"],
        url=url,
        mime_type=mime,
        size=info["size"],
        metadata={"shared_file_id": info["id"]},
    )


# ── Tool approval ────────────────────────────────────────
# 帧翻译与作答清洗都在 tunnel_stream_consumer，与定时任务、编排、外部 API 共用
# 一份：审批这段的判断（有没有 status、认不出的结论怎么算）漂了就是四种表现。


# ── Knowledge-base citations ─────────────────────────────
# 工具 staffos_knowledge 的 search 命中在对话中展示为"引用来源"文件列表
# （参照 Dify 引用文件展示）。两条工作引擎链路取命中的方式不同：
#   - openclaw：agent-event 结果 VERBATIM 透传完整工具返回，后端从原始结果里挖 hits；
#   - qwenpaw：channel 把工具结果扁平化并截断到 8000 字符，无法可靠解析，故 bridge 侧
#     预先抽取精简 hits 经隧道帧 payload.kb_hits 透传，后端直接消费。
# 两路最终都汇聚到 _build_kb_citations，按文档去重后发 citation.added。
_KB_TOOL_NAME = "staffos_knowledge"


# 知识库引用聚合逻辑提取到 app.services.kb_citations（群聊链路同用），
# 这里保留原调用名。
from app.services.kb_citations import (  # noqa: E402
    build_kb_citations as _build_kb_citations,
    kb_hits_from_tool_result as _kb_hits_from_tool_result,
)

# ── Schemas ──────────────────────────────────────────────


class ProvisionResponse(BaseModel):
    workspace_id: str | None = None
    instance_id: str | None = None
    status: str


class StatusResponse(BaseModel):
    status: str
    workspace_id: str | None = None
    instance_id: str | None = None
    tunnel_connected: bool = False


class SessionCreateRequest(BaseModel):
    title: str = ""
    instance_id: str | None = None
    # dispatch 表示统一工作入口的任务会话：不绑实例，由调度器决定委派给谁
    kind: Literal["agent", "dispatch"] = "agent"
    # 会话 token 硬上限，只能在这里挂（事后不能给没挂过的会话补，见 /budget）
    budget_tokens: int | None = Field(default=None, gt=0)


class SessionUpdateRequest(BaseModel):
    title: str | None = None
    status: str | None = None


class SessionResponse(BaseModel):
    id: str
    title: str
    status: str
    # agent（绑定 AI 员工的单聊）/ dispatch（统一工作入口的任务会话）
    kind: str = "agent"
    instance_id: str | None = None
    skill_config: list[str] | None = None
    kb_config: list[str] | None = None
    model_override: str | None = None
    effort_override: str | None = None
    last_message_at: str | None = None
    last_message_preview: str | None = None
    message_count: int = 0
    created_at: str
    # Snapshot of the bound AI employee's identity for UI display. Optional —
    # backward compatible with sessions not bound to an instance.
    instance_display_name: str | None = None
    instance_avatar_url: str | None = None
    instance_theme_color: str | None = None
    # 会话所属项目（资源隔离边界）
    project_id: str | None = None
    # 这条任务会话升级出来的协作群（kind == dispatch 才可能有）。会话列表据它
    # 画群聊角标 —— 「升级后的会话两处都保留」，用户顺着单聊找得回那个群。
    group_workspace_id: str | None = None
    # 会话 token 硬上限。None = 无预算，此时 used 恒为 0、exhausted 恒为 False。
    budget_tokens: int | None = None
    budget_tokens_used: int = 0
    budget_exhausted: bool = False
    # 预算被移除过。移除是单向的，前端据此把「设置预算」置灰。
    budget_removed: bool = False
    # 建会话那一刻这个 AI 员工的配置版本，用于事后归因。dispatch 会话、
    # 不绑实例的会话、迁移前的存量会话为空。
    agent_config_version: int | None = None
    agent_config_current_version: int | None = None
    # 派生量：配置在本会话开始之后变过。UI 据此给一条中性提示（不是错误）。
    agent_config_drifted: bool = False
    # 派生量：这条会话还有没收尾的 run。前端据此在任务列表上打「执行中」——
    # 本端的流式状态只活在当前页面里，刷新一下就什么都不知道了。口径见
    # ``_running_session_ids``。
    running: bool = False


class SessionListResponse(BaseModel):
    sessions: list[SessionResponse]
    total: int
    page: int
    page_size: int


class SkillsUpdateRequest(BaseModel):
    skill_slugs: list[str]


class KbUpdateRequest(BaseModel):
    kb_ids: list[str]


class ModelUpdateRequest(BaseModel):
    model: str
    #: 思考强度（low / medium / high / max）。**三态**：
    #: 省略 = 不动它，空串 = 清掉（沿用引擎默认），其余 = 设成这个档。
    #:
    #: 不能用「空串 = 不改」：那样只改模型的旧客户端会把用户设过的强度悄悄清掉。
    #: 也不能用「空串 = 设空」而必填：那样前端每次改模型都得记得把当前强度带上。
    #:
    #: 与 model 同一个请求改：它们描述的是同一件事「这条会话用多强的脑子」，
    #: 分成两个接口的话前端要发两次、中间那一下还是不一致的状态。
    effort: str | None = None


class BudgetUpdateRequest(BaseModel):
    # None = 移除预算（单向，移除后不能再挂回来）
    budget_tokens: int | None = Field(default=None, gt=0)


class ChatRequest(BaseModel):
    message: str
    file_ids: list[str] | None = None
    approval_level: str | None = None


class ApprovalDecisionRequest(BaseModel):
    decision: str  # approve / deny
    # 仅批准时有意义：exact 只放行本次原文，similar 记录泛化规则（同类不再询问）。
    scope: str | None = None
    # 交互型工具（AskUserQuestion）的作答，问题 → 答案。引擎侧据此拼 updatedInput，
    # 工具结果里才有用户的选择；只带答案，入参原文由 bridge 缓存，前端改不了。
    answers: dict[str, str] | None = None


class FileUploadResponse(BaseModel):
    file_id: str
    file_name: str
    file_size: int


# ── Helpers ──────────────────────────────────────────────


async def _group_workspace_map(
    db: AsyncSession, session_ids: list[str],
) -> dict[str, str]:
    """任务会话 -> 它升级出来的协作群。一条会话可以多轮分派，取最后建的那个群。

    只查 dispatch 会话的量级：一页 50 条会话里通常只有几条是任务会话。
    """
    if not session_ids:
        return {}
    from app.models.dispatch_run import DispatchRun

    rows = (await db.execute(
        select(DispatchRun.session_id, DispatchRun.workspace_id).where(
            DispatchRun.session_id.in_(session_ids),
            DispatchRun.workspace_id.is_not(None),
            DispatchRun.deleted_at.is_(None),
        ).order_by(DispatchRun.created_at.asc())
    )).all()
    return {sid: ws for sid, ws in rows}


async def _budget_used_map(
    db: AsyncSession, session_ids: list[str],
) -> dict[str, int]:
    """会话 -> 已消耗 token。口径见 ``services/session_budget.py``（input + output）。

    只给**挂了预算**的会话算：绝大多数会话没有预算，这个数字对它们没有意义，
    白搭一次聚合。
    """
    if not session_ids:
        return {}
    from app.models.agent_run import AgentRun

    rows = (await db.execute(
        select(
            AgentRun.session_id,
            func.coalesce(
                func.sum(AgentRun.usage_input_tokens + AgentRun.usage_output_tokens), 0,
            ),
        ).where(
            AgentRun.session_id.in_(session_ids),
            AgentRun.deleted_at.is_(None),
        ).group_by(AgentRun.session_id)
    )).all()
    return {sid: int(used or 0) for sid, used in rows}


#: 没收尾的 run 状态。paused 是停在审批门上等人点头 —— 对用户来说同样是「这事还没完」，
#: 跟正在跑归一类；真要分开显示得再加一个字段，那是另一回事。
_LIVE_RUN_STATUSES = ("pending", "planning", "running", "paused")

#: 起跑超过这么久还没收尾的 run 不再算在跑。没有任何东西会去改引擎/后端崩溃时
#: 遗留下来的 running 行，不设上限的话一次崩溃就够让那条会话永远挂着「执行中」。
#: 取 6 小时：比任何一轮正常执行都长得多，又短到幽灵状态当天就会消失。
_LIVE_RUN_MAX_AGE = timedelta(hours=6)


async def _running_session_ids(
    db: AsyncSession, session_ids: list[str],
) -> set[str]:
    """这批会话里，哪些还有没收尾的 run。

    只按 run 的状态判断，跟「谁在看这条会话」无关：换个浏览器、刷新一下都得认得出来。

    注意它盖不住引擎的**后台任务**：那种任务一丢进后台，当前这一轮就收尾了，库里
    没有在跑的 run（进度在最后一轮的 background_tasks 快照里，见前端
    useBackgroundTasks）。这里报的是「引擎此刻正为这条会话干活」。
    """
    if not session_ids:
        return set()

    cutoff = datetime.now(timezone.utc) - _LIVE_RUN_MAX_AGE
    rows = (await db.execute(
        select(AgentRun.session_id).where(
            AgentRun.session_id.in_(session_ids),
            AgentRun.status.in_(_LIVE_RUN_STATUSES),
            AgentRun.started_at >= cutoff,
            AgentRun.deleted_at.is_(None),
        ).distinct()
    )).all()
    return {sid for (sid,) in rows}


async def _config_version_map(
    db: AsyncSession, instance_ids: list[str],
) -> dict[str, int]:
    """实例 -> 当前配置版本号。会话据此判断「配置在我开始后变过没有」。"""
    if not instance_ids:
        return {}
    from app.models.agent_config_version import AgentConfigVersion

    rows = (await db.execute(
        select(
            AgentConfigVersion.instance_id,
            func.max(AgentConfigVersion.version),
        ).where(
            AgentConfigVersion.instance_id.in_(instance_ids),
            AgentConfigVersion.deleted_at.is_(None),
        ).group_by(AgentConfigVersion.instance_id)
    )).all()
    return {iid: int(v) for iid, v in rows if v is not None}


async def _session_to_dict(
    s: WorkbenchSession,
    db: AsyncSession | None = None,
    instance_map: dict[str, Any] | None = None,
    group_map: dict[str, str] | None = None,
    budget_used_map: dict[str, int] | None = None,
    config_version_map: dict[str, int] | None = None,
    running_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Serialize a session, enriching with bound instance identity if available.

    Pass `instance_map` (instance_id -> Instance) when serializing a batch to
    avoid N+1 queries. Pass `db` to lazy-load a single instance otherwise.

    `group_map`（session_id -> workspace_id）同理，批量序列化时预先算好；单条时
    给了 `db` 就现查一次。`budget_used_map`（session_id -> 已用 token）、
    `running_ids`（还有 run 在跑的会话）也是。
    """
    from app.models.instance import Instance

    inst: Any = None
    if s.instance_id:
        if instance_map is not None:
            inst = instance_map.get(s.instance_id)
        elif db is not None:
            inst = (
                await db.execute(
                    select(Instance).where(
                        Instance.id == s.instance_id,
                        Instance.deleted_at.is_(None),
                    )
                )
            ).scalar_one_or_none()

    group_ws: str | None = None
    if s.kind == SessionKind.dispatch:
        if group_map is not None:
            group_ws = group_map.get(s.id)
        elif db is not None:
            group_ws = (await _group_workspace_map(db, [s.id])).get(s.id)

    # 没挂预算就不查用量：这个数字对它们没有意义。
    budget_used = 0
    if s.budget_tokens is not None:
        if budget_used_map is not None:
            budget_used = budget_used_map.get(s.id, 0)
        elif db is not None:
            budget_used = await session_budget.session_tokens_used(db, s.id)

    # 会话钉住的配置版本 vs 该员工当前的版本。不一致 = 配置在本会话开始后变过。
    # 没钉版本（dispatch 会话、不绑实例的会话、迁移前的存量会话）一律不提示。
    config_current: int | None = None
    if s.agent_config_version is not None and s.instance_id:
        if config_version_map is not None:
            config_current = config_version_map.get(s.instance_id)
        elif db is not None:
            from app.services import agent_config_version as config_version_service

            config_current = await config_version_service.current_version_number(
                db, s.instance_id,
            )

    running = False
    if running_ids is not None:
        running = s.id in running_ids
    elif db is not None:
        running = s.id in await _running_session_ids(db, [s.id])

    from app.services.runtime.registries.runtime_registry import default_avatar_of

    return {
        "id": s.id,
        "title": s.title,
        "status": s.status,
        "kind": s.kind,
        "instance_id": s.instance_id,
        "skill_config": s.skill_config or [],
        "kb_config": s.kb_config or [],
        "model_override": s.model_override,
        "effort_override": s.effort_override,
        "last_message_at": s.last_message_at.isoformat() if s.last_message_at else None,
        "last_message_preview": s.last_message_preview,
        "message_count": s.message_count,
        "created_at": s.created_at.isoformat() if s.created_at else "",
        "instance_display_name": (
            (inst.agent_display_name or inst.name) if inst is not None else None
        ),
        "instance_avatar_url": (
            (inst.agent_avatar_url or default_avatar_of(inst.runtime))
            if inst is not None else None
        ),
        "instance_theme_color": inst.agent_theme_color if inst is not None else None,
        "project_id": s.project_id,
        "group_workspace_id": group_ws,
        "budget_tokens": s.budget_tokens,
        "budget_tokens_used": budget_used,
        # 派生量，不落库：调高预算后它自己就变回 False，没有暂停状态要清。
        "budget_exhausted": (
            s.budget_tokens is not None and budget_used >= s.budget_tokens
        ),
        "budget_removed": s.budget_removed_at is not None,
        "agent_config_version": s.agent_config_version,
        "agent_config_current_version": config_current,
        "agent_config_drifted": (
            config_current is not None
            and s.agent_config_version is not None
            and config_current != s.agent_config_version
        ),
        "running": running,
    }


async def _rename_session_async(
    session_id: str, user_message: str,
) -> None:
    """Background task: generate an LLM title and PATCH the session.

    Uses an independent DB session so the parent request can return promptly.
    Any failure is logged but never raised.
    """
    from app.services.title_summary_service import generate_session_title

    try:
        async with async_session_factory() as bg_db:
            title = await generate_session_title(bg_db, user_message)
            if not title:
                return
            await workbench_service.update_workbench_session(
                bg_db, session_id, title=title,
            )
            logger.info(
                "workbench: auto-renamed session %s to '%s'", session_id, title,
            )
    except Exception as exc:  # noqa: BLE001 — background task must not crash
        logger.warning(
            "workbench: failed to auto-rename session %s: %s", session_id, exc,
        )


async def _persist_workbench_reply(
    *,
    workspace_id: str,
    conversation_id: str | None,
    instance_id: str,
    content: str,
    run_id: str,
    session_id: str,
    allow_empty: bool = False,
) -> None:
    """Persist an agent reply (full, or partial-on-abort) and bump session stats.

    Thin delegation to ``workbench_service.persist_agent_reply``; kept as a
    module-local alias so the many streaming call sites read unchanged.
    """
    await workbench_service.persist_agent_reply(
        workspace_id=workspace_id,
        conversation_id=conversation_id,
        instance_id=instance_id,
        content=content,
        run_id=run_id,
        session_id=session_id,
        allow_empty=allow_empty,
    )


# ── Provision & Status ──────────────────────────────────


@router.post("/provision", response_model=ApiResponse[ProvisionResponse])
async def provision_workbench(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Provision workbench workspace + agent instance (lazy creation)."""
    result = await workbench_service.ensure_workbench(db, current_user)
    return ApiResponse(data=ProvisionResponse(**result))


@router.get("/status", response_model=ApiResponse[StatusResponse])
async def get_workbench_status(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Get workbench provisioning status."""
    result = await workbench_service.get_workbench_status(db, current_user)
    return ApiResponse(data=StatusResponse(**result))


async def _ensure_instance_conversable(
    db: AsyncSession, current_user: User, instance_id: str,
) -> None:
    """确认当前用户有权与该 AI 员工对话，无权则抛 Forbidden/NotFound。

    可见性口径（实例成员 / 全局共享）由
    ``instance_member_service.check_instance_visible`` 统一裁决，与
    ``workbench_service.list_bindable_instances`` 一一对应：列表能看到的就能对话，
    看不到的即便拿到 instance_id 也进不来。
    """
    from app.services import instance_member_service

    await instance_member_service.check_instance_visible(instance_id, current_user, db)


@router.get("/available-instances", response_model=ApiResponse[list[dict]])
async def list_available_instances(
    db: AsyncSession = Depends(get_db),
    scope=Depends(get_project_scope),
):
    """List instances a workbench session can converse with."""
    instances = await workbench_service.list_bindable_instances(
        db, scope.user.id, project=scope.project,
    )
    return ApiResponse(data=instances)


@router.get(
    "/instances/{instance_id}/connection-status",
    response_model=ApiResponse[dict],
)
async def get_instance_connection_status(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Report whether a target AI-employee instance is ready to chat.

    `ready`      — chat will work (tunnel connected, or pod health probe
                   reports healthy and the in-pod tunnel client should come
                   up within the chat endpoint's 12s wait_until_connected
                   window).
    `connecting` — instance is mid-deploy / restart; the user should wait.
    `offline`    — neither connected nor in a transitional state.

    The "pod healthy ⇒ ready" branch mirrors the AI 员工 detail page's
    display_status logic (`evaluate_k8s_health`) so both surfaces agree on
    whether the employee is usable. Without it the workbench would sit on
    "正在启动" indefinitely whenever the tunnel client hasn't (re)connected
    to *this* backend process — even though the detail page shows 已就位
    and chat in fact works.
    """
    from app.models.instance import Instance
    from app.services.tunnel import tunnel_adapter

    inst = await db.get(Instance, instance_id)
    if inst is None or inst.deleted_at is not None:
        return ApiResponse(error_code=40430, message="实例不存在")
    await _ensure_instance_conversable(db, current_user, instance_id)

    tunnel_connected = instance_id in tunnel_adapter.connected_instances
    # 判定收在 workbench_service.derive_connection_status，与列表页的批量状态同源。
    status = workbench_service.derive_connection_status(
        inst.status, inst.health_status, tunnel_connected,
    )

    if status != "ready":
        logger.trace(
            "connection_status: instance=%s runtime=%s status=%s health=%s "
            "tunnel_connected=%s connected_count=%d",
            instance_id, inst.runtime, inst.status, inst.health_status,
            tunnel_connected,
            len(tunnel_adapter.connected_instances),
        )

    # tunnel_connected 单独返回：ready 有「隧道已连接」与「pod 健康推断」两种来源，
    # 后者在实例装技能反复重启时会误判。前端在一次发送已经失败后据此收紧判定，
    # 只认真正连上隧道的 ready。
    return ApiResponse(data={
        "status": status,
        "instance_status": inst.status,
        "tunnel_connected": tunnel_connected,
    })


@router.get(
    "/instances/connection-statuses",
    response_model=ApiResponse[list[dict]],
)
async def list_instance_connection_statuses(
    db: AsyncSession = Depends(get_db),
    scope=Depends(get_project_scope),
):
    """批量返回可见 AI 员工的对话可用性，给智能体列表 / 会话列表的状态点用。

    与单实例的 ``connection-status`` 同一套判定
    （``workbench_service.derive_connection_status``），可见性也与
    ``available-instances`` 一致，所以列表里的状态点和进了会话之后输入框的
    锁定/解锁不会互相打脸。

    列表页要按秒级刷新，故不复用 ``available-instances``：那条链路会给每个实例
    解析一次头像签名 URL。
    """
    items = await workbench_service.list_instance_connection_statuses(
        db, scope.user.id, project=scope.project,
    )
    return ApiResponse(data=items)


# ── Session Search ───────────────────────────────────────


def _make_snippet(content: str, keyword: str, context: int = 50) -> str:
    """从消息内容中截取关键词周围的文本片段。"""
    if not content:
        return ""
    lower_content = content.lower()
    lower_keyword = keyword.lower()
    idx = lower_content.find(lower_keyword)
    if idx == -1:
        # 找不到就取开头
        return content[:context * 2].strip() + ("..." if len(content) > context * 2 else "")
    start = max(0, idx - context)
    end = min(len(content), idx + len(keyword) + context)
    snippet = content[start:end].strip()
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(content) else ""
    return f"{prefix}{snippet}{suffix}"


@router.get("/sessions/search", response_model=ApiResponse[dict])
async def search_sessions(
    q: str = Query(..., min_length=1, description="搜索关键词"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=50),
    db: AsyncSession = Depends(get_db),
    scope=Depends(get_project_scope),
):
    """搜索当前项目作用域内的工作台会话。

    同时匹配会话标题和会话内所有消息内容，返回命中关键词的会话列表，
    每个会话附带第一条匹配消息的内容片段（snippet）供前端展示。
    """
    user_id = scope.user.id
    project = scope.project

    # 构建当前用户可见的会话基础查询
    from app.services.project_scope import session_scope_clause

    session_q = select(WorkbenchSession).where(
        WorkbenchSession.deleted_at.is_(None),
    )
    if project is None:
        session_q = session_q.where(WorkbenchSession.user_id == user_id)
    else:
        session_q = session_q.where(session_scope_clause(project, user_id))

    # 关键词小写化，用于 ILIKE 模糊匹配
    keyword = f"%{q}%"

    # 1. 标题匹配的会话
    title_match_q = session_q.where(
        WorkbenchSession.title.ilike(keyword),
    )

    # 2. 消息内容匹配的会话（通过 conversation_id 关联）
    # WorkspaceMessage.conversation_id -> WorkbenchSession.conversation_id
    msg_match_q = (
        select(
            WorkbenchSession,
            WorkspaceMessage.content.label("matched_content"),
            WorkspaceMessage.created_at.label("matched_at"),
        )
        .join(
            WorkspaceMessage,
            WorkspaceMessage.conversation_id == WorkbenchSession.conversation_id,
        )
        .where(
            WorkbenchSession.deleted_at.is_(None),
            WorkspaceMessage.deleted_at.is_(None),
            WorkspaceMessage.content.ilike(keyword),
        )
    )
    if project is None:
        msg_match_q = msg_match_q.where(WorkbenchSession.user_id == user_id)
    else:
        msg_match_q = msg_match_q.where(session_scope_clause(project, user_id))

    # 取消息匹配的会话（去重，每个会话取最早一条匹配消息）
    msg_match_q = msg_match_q.order_by(
        WorkbenchSession.id,
        WorkspaceMessage.created_at.asc(),
    )

    msg_result = await db.execute(msg_match_q)
    msg_rows = msg_result.all()

    # 按会话 id 去重，保留第一条匹配消息
    seen_session_ids: set[str] = set()
    msg_matches: dict[str, dict] = {}
    for row in msg_rows:
        session = row[0]
        if session.id in seen_session_ids:
            continue
        seen_session_ids.add(session.id)
        matched_content = row[1] or ""
        # 截取匹配关键词前后各 50 字符作为片段
        snippet = _make_snippet(matched_content, q, context=50)
        msg_matches[session.id] = {
            "snippet": snippet,
            "matched_at": row[2].isoformat() if row[2] else None,
        }

    # 标题匹配的会话
    title_result = await db.execute(title_match_q)
    title_sessions = list(title_result.scalars().all())

    # 合并结果：标题匹配 + 消息匹配，去重
    all_session_ids: list[str] = []
    sessions_map: dict[str, WorkbenchSession] = {}

    for s in title_sessions:
        if s.id not in sessions_map:
            sessions_map[s.id] = s
            all_session_ids.append(s.id)

    for sid in msg_matches:
        if sid not in sessions_map:
            # 需要从 msg_rows 中找到对应的 session 对象
            for row in msg_rows:
                if row[0].id == sid:
                    sessions_map[sid] = row[0]
                    all_session_ids.append(sid)
                    break

    # 按 last_message_at desc 排序
    all_session_ids.sort(
        key=lambda sid: (
            sessions_map[sid].last_message_at or sessions_map[sid].created_at
        ),
        reverse=True,
    )

    total = len(all_session_ids)
    offset = (page - 1) * page_size
    paged_ids = all_session_ids[offset : offset + page_size]

    # 批量加载实例信息
    from app.models.instance import Instance

    inst_ids = {sessions_map[sid].instance_id for sid in paged_ids if sessions_map[sid].instance_id}
    inst_map: dict[str, Any] = {}
    if inst_ids:
        rows = await db.execute(
            select(Instance).where(
                Instance.id.in_(inst_ids),
                Instance.deleted_at.is_(None),
            )
        )
        for inst in rows.scalars().all():
            inst_map[inst.id] = inst

    budget_used_map = await _budget_used_map(
        db, [sid for sid in paged_ids if sessions_map[sid].budget_tokens is not None],
    )
    cfg_ver_map = await _config_version_map(
        db,
        [
            sessions_map[sid].instance_id for sid in paged_ids
            if sessions_map[sid].instance_id
            and sessions_map[sid].agent_config_version is not None
        ],
    )

    results = []
    for sid in paged_ids:
        s = sessions_map[sid]
        match_info = msg_matches.get(sid)
        results.append({
            **(await _session_to_dict(
                s, instance_map=inst_map, budget_used_map=budget_used_map,
                config_version_map=cfg_ver_map,
            )),
            "match_type": "message" if match_info else "title",
            "snippet": match_info["snippet"] if match_info else None,
            "matched_at": match_info["matched_at"] if match_info else None,
        })

    return ApiResponse(data={
        "results": results,
        "total": total,
        "page": page,
        "page_size": page_size,
        "query": q,
    })


# ── Session CRUD ────────────────────────────────────────


@router.get("/sessions", response_model=ApiResponse[SessionListResponse])
async def list_sessions(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    scope=Depends(get_project_scope),
):
    """List sessions visible in the current project scope."""
    sessions, total = await workbench_service.list_workbench_sessions(
        db, scope.user.id, project=scope.project,
        page=page, page_size=page_size,
    )
    # Batch-load instances to enrich session.instance_* identity fields.
    from app.models.instance import Instance
    inst_ids = {s.instance_id for s in sessions if s.instance_id}
    inst_map: dict[str, Any] = {}
    if inst_ids:
        rows = await db.execute(
            select(Instance).where(
                Instance.id.in_(inst_ids),
                Instance.deleted_at.is_(None),
            )
        )
        for inst in rows.scalars().all():
            inst_map[inst.id] = inst
    group_map = await _group_workspace_map(
        db, [s.id for s in sessions if s.kind == SessionKind.dispatch],
    )
    budget_used_map = await _budget_used_map(
        db, [s.id for s in sessions if s.budget_tokens is not None],
    )
    cfg_ver_map = await _config_version_map(
        db,
        [
            s.instance_id for s in sessions
            if s.instance_id and s.agent_config_version is not None
        ],
    )
    running_ids = await _running_session_ids(db, [s.id for s in sessions])
    return ApiResponse(data=SessionListResponse(
        sessions=[
            SessionResponse(**(await _session_to_dict(
                s, instance_map=inst_map, group_map=group_map,
                budget_used_map=budget_used_map, config_version_map=cfg_ver_map,
                running_ids=running_ids,
            )))
            for s in sessions
        ],
        total=total,
        page=page,
        page_size=page_size,
    ))


@router.post("/sessions", response_model=ApiResponse[SessionResponse])
async def create_session(
    data: SessionCreateRequest,
    db: AsyncSession = Depends(get_db),
    scope=Depends(get_project_scope),
):
    """Create a session in the current project scope, bound to a chosen AI employee."""
    current_user = scope.user
    project = scope.project

    if data.instance_id:
        inst = await workbench_service.get_instance_by_id(db, data.instance_id)
        if inst is None:
            raise NotFoundError("AI 员工实例不存在", "errors.workbench.instance_not_found")
        await _ensure_instance_conversable(db, current_user, data.instance_id)

    if project is not None:
        if project.status == "archived":
            raise BadRequestError("项目已归档，只读", "errors.project.archived")
        # 绑定实例必须落在项目作用域内，否则会跨项目借用员工
        if data.instance_id:
            from app.models.instance import Instance
            from app.services.project_scope import instance_scope_clause
            in_scope = await db.scalar(
                select(Instance.id).where(
                    Instance.id == data.instance_id,
                    Instance.deleted_at.is_(None),
                    instance_scope_clause(project),
                )
            )
            if in_scope is None:
                raise BadRequestError(
                    "该 AI 员工不在当前项目内",
                    "errors.project.instance_not_in_project",
                )

    # Get or provision workbench
    wb = await workbench_service.ensure_workbench(db, current_user)

    session = await workbench_service.create_workbench_session(
        db, wb["workspace_id"], current_user.id,
        title=data.title, instance_id=data.instance_id, kind=data.kind,
        project_id=project.id if project else None,
        budget_tokens=data.budget_tokens,
    )
    return ApiResponse(data=SessionResponse(**(await _session_to_dict(session, db=db))))


@router.get("/sessions/{session_id}", response_model=ApiResponse[SessionResponse])
async def get_session(
    session_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Get a workbench session details."""
    session = await workbench_service.get_workbench_session_unscoped(db, session_id)
    if session is None:
        return ApiResponse(error_code=40430, message="会话不存在")
    await workbench_service.ensure_session_accessible(db, current_user, session)
    return ApiResponse(data=SessionResponse(**(await _session_to_dict(session, db=db))))


@router.patch("/sessions/{session_id}", response_model=ApiResponse[SessionResponse])
async def update_session(
    session_id: str,
    data: SessionUpdateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Update session title or status."""
    updates = {k: v for k, v in data.model_dump(exclude_none=True).items() if v is not None}
    session = await workbench_service.get_workbench_session_unscoped(db, session_id)
    if session is None:
        return ApiResponse(error_code=40430, message="会话不存在")
    await workbench_service.ensure_session_accessible(db, current_user, session)
    session = await workbench_service.update_workbench_session(
        db, session_id, **updates,
    )
    return ApiResponse(data=SessionResponse(**(await _session_to_dict(session, db=db))))


@router.delete("/sessions/{session_id}", response_model=ApiResponse[dict])
async def delete_session(
    session_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Soft delete a workbench session."""
    session = await workbench_service.get_workbench_session_unscoped(db, session_id)
    if session is None:
        raise NotFoundError("会话不存在", "errors.workbench.session_not_found")
    await workbench_service.ensure_session_accessible(db, current_user, session)
    await workbench_service.delete_workbench_session(db, session_id)
    return ApiResponse(data={"deleted": True})


# ── Session Configuration ────────────────────────────────


@router.put("/sessions/{session_id}/skills", response_model=ApiResponse[SessionResponse])
async def update_session_skills(
    session_id: str,
    data: SkillsUpdateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Update skills (skills) enabled for this session and sync them to the agent."""
    existing = await workbench_service.get_workbench_session_unscoped(db, session_id)
    if existing is None:
        return ApiResponse(error_code=40430, message="会话不存在")
    await workbench_service.ensure_session_accessible(db, current_user, existing)
    old_slugs = set(existing.skill_config or [])
    new_slugs = set(data.skill_slugs)

    session = await workbench_service.update_workbench_session(
        db, session_id, skill_config=data.skill_slugs,
    )
    await workbench_service.sync_workbench_skills(
        db, session.instance_id, session_id,
        added=new_slugs - old_slugs,
        removed=old_slugs - new_slugs,
    )
    return ApiResponse(data=SessionResponse(**(await _session_to_dict(session, db=db))))


@router.put("/sessions/{session_id}/knowledge-bases", response_model=ApiResponse[SessionResponse])
async def update_session_kbs(
    session_id: str,
    data: KbUpdateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Update knowledge bases linked to this session and sync agent links."""
    existing = await workbench_service.get_workbench_session_unscoped(db, session_id)
    if existing is None:
        return ApiResponse(error_code=40430, message="会话不存在")
    await workbench_service.ensure_session_accessible(db, current_user, existing)
    old_ids = set(existing.kb_config or [])
    new_ids = set(data.kb_ids)

    session = await workbench_service.update_workbench_session(
        db, session_id, kb_config=data.kb_ids,
    )
    await workbench_service.sync_workbench_kbs(
        db, session.instance_id, session_id,
        added=new_ids - old_ids,
        removed=old_ids - new_ids,
    )
    return ApiResponse(data=SessionResponse(**(await _session_to_dict(session, db=db))))


@router.put("/sessions/{session_id}/model", response_model=ApiResponse[SessionResponse])
async def update_session_model(
    session_id: str,
    data: ModelUpdateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Update LLM model selection for this session."""
    session = await workbench_service.get_workbench_session_unscoped(db, session_id)
    if session is None:
        return ApiResponse(error_code=40430, message="会话不存在")
    await workbench_service.ensure_session_accessible(db, current_user, session)
    from app.services.tunnel.adapter import sanitize_effort

    updates: dict[str, Any] = {"model_override": data.model}
    if data.effort is not None:
        updates["effort_override"] = (
            sanitize_effort(data.effort, where="update_session_model") or None
        )
    session = await workbench_service.update_workbench_session(db, session_id, **updates)
    return ApiResponse(data=SessionResponse(**(await _session_to_dict(session, db=db))))


@router.put("/sessions/{session_id}/budget", response_model=ApiResponse[SessionResponse])
async def update_session_budget(
    session_id: str,
    data: BudgetUpdateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """改 / 移除这条会话的 token 硬上限。

    调高预算即恢复：``budget_exhausted`` 是派生量，下一次门禁自然放行，不需要
    另外「解除暂停」。约束（不能事后补挂、新上限须大于已用量、移除单向）都在
    ``workbench_service.update_session_budget`` 里。
    """
    session = await workbench_service.get_workbench_session_unscoped(db, session_id)
    if session is None:
        return ApiResponse(error_code=40430, message="会话不存在")
    await workbench_service.ensure_session_accessible(db, current_user, session)
    session = await workbench_service.update_session_budget(
        db, session_id, data.budget_tokens,
    )
    return ApiResponse(data=SessionResponse(**(await _session_to_dict(session, db=db))))


# ── Chat ─────────────────────────────────────────────────


@router.post("/sessions/{session_id}/chat")
async def chat(
    session_id: str,
    data: ChatRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Send a message to the workbench agent and stream the response via SSE."""
    session = await workbench_service.get_workbench_session_unscoped(db, session_id)
    if session is None:
        return ApiResponse(error_code=40430, message="会话不存在")
    await workbench_service.ensure_session_accessible(db, current_user, session)

    if session.kind == SessionKind.dispatch:
        # 任务会话不绑实例，走 /dispatch 由调度器决定委派给谁
        raise BadRequestError(
            "任务会话请使用统一工作入口发送", "errors.workbench.session_is_dispatch",
        )

    instance_id = session.instance_id
    if not instance_id:
        raise BadRequestError("会话未绑定 AI 员工，请新建会话并选择员工", "errors.workbench.session_no_instance")

    # 每轮对话都复核可访问性：员工被撤销共享或移出成员后，旧会话只能查看历史，
    # 不能继续发消息。
    await _ensure_instance_conversable(db, current_user, instance_id)

    # 预算门禁要在**落用户消息之前**：超预算不同于实例离线，它不是暂时性故障，
    # 不会自己好起来。把消息留在会话里会让用户以为系统会自动重发。
    await session_budget.ensure_session_budget(db, session)

    # Handle file attachments — query files first so we can persist
    # attachment metadata alongside the message record.
    attachment_files: list = []
    attachments_meta: list[dict] | None = None
    if data.file_ids:
        from app.models.workspace_file import WorkspaceFile

        result = await db.execute(
            select(WorkspaceFile).where(
                WorkspaceFile.id.in_(data.file_ids),
                WorkspaceFile.workspace_id == session.workspace_id,
                WorkspaceFile.deleted_at.is_(None),
            )
        )
        attachment_files = list(result.scalars().all())
        if attachment_files:
            attachments_meta = [
                {
                    "id": f.id, "name": f.original_name,
                    "size": f.file_size, "content_type": f.content_type,
                }
                for f in attachment_files
            ]

    # Record user message BEFORE checking instance connectivity so the
    # input is never lost even when the instance is offline. The frontend
    # shows "你的输入已保留" and this persistence is what actually backs that.
    from app.services import workspace_message_service as msg_service

    await msg_service.record_message(
        db,
        workspace_id=session.workspace_id,
        sender_type="user",
        sender_id=current_user.id,
        sender_name=current_user.name,
        content=data.message,
        attachments=attachments_meta,
        conversation_id=session.conversation_id,
    )
    # First message of a still-default-titled session → trigger background
    # LLM-summary rename. Non-blocking; failures are logged but not fatal.
    _default_titles = {"", "新对话", "新任务"}
    if session.message_count == 0 and (session.title or "") in _default_titles:
        asyncio.create_task(
            _rename_session_async(
                session.id, data.message,
            )
        )

    # 用户这句话立刻进侧栏预览与排序键。等 agent 回复才更新的话，回复迟迟不来
    # （引擎卡住、审批超时）的会话在列表里就是一条「暂无消息」。
    # 放在首轮重命名判断之后：那个判断认的是 message_count == 0。
    await workbench_service.bump_session_preview(db, session_id, data.message)
    await db.commit()

    from app.services.tunnel import tunnel_adapter
    # Newly-created instances need a few seconds for the in-container tunnel
    # client to come online. Short-poll instead of failing immediately so the
    # first chat after deploy doesn't bounce back with a scary error.
    if instance_id not in tunnel_adapter.connected_instances:
        logger.info(
            "workbench chat: tunnel not connected, waiting up to 12s "
            "(instance_id=%s, session_id=%s)",
            instance_id, session_id,
        )
        connected = await tunnel_adapter.wait_until_connected(
            instance_id, timeout=12.0,
        )
        if not connected:
            from app.models.instance import Instance as _Inst
            _inst = await db.get(_Inst, instance_id)
            _env = json.loads(_inst.env_vars or "{}") if _inst else {}
            logger.warning(
                "workbench chat: tunnel connection timeout after 12s "
                "(instance_id=%s, runtime=%s, status=%s, health_status=%s, "
                "env_vars_keys=%s, staffos_api_url=%s, "
                "connected_instances=%s)",
                instance_id,
                _inst.runtime if _inst else "?",
                _inst.status if _inst else "?",
                _inst.health_status if _inst else "?",
                sorted(_env.keys()) if _env else [],
                _env.get("STAFFOS_API_URL", "<not set>"),
                tunnel_adapter.connected_instances,
            )
            raise BadRequestError(
                "AI 员工实例未连接，请检查实例状态",
                "errors.workbench.instance_not_connected",
            )

    # Fetch instance to get runtime for workspace path computation.
    from app.models.instance import Instance as _Inst
    _inst = await db.get(_Inst, instance_id)
    _ws_rel = _workspace_rel_for_runtime(
        _inst.runtime if _inst else None, _inst.agent_key if _inst else None,
    )

    # Build system prompt
    # 会话专属文件目录：与 _resolve_session_path/_normalize_sandbox_relpath 的
    # 会话隔离约定对齐，agent 写到该目录下的文件才能被边栏列出与下载。
    # 路径按 runtime 动态计算（openclaw -> .openclaw/workspace, qwenpaw -> .qwenpaw/workspace …）
    context_prompt = (
        "你是用户的工作台 AI 助手，负责帮助用户完成各项任务。"
        "请根据用户的指令提供准确、有用的帮助。"
        + _session_dir_prompt(_ws_rel, session_id)
    )

    # 关联了知识库的 AI员工要在这里被告知清单，否则它不知道自己有内部资料可查，
    # 遇到公司内部问题会直接上公网搜索。未关联时返回空串，行为不变。
    context_prompt += await agent_prompt.build_kb_prompt_section(db, instance_id)

    messages = [
        {"role": "system", "content": context_prompt},
        {"role": "user", "content": data.message},
    ]

    # Append file references to the user prompt for the LLM
    if attachment_files:
        from app.services import storage_service

        attachments_text = ""
        for f in attachment_files:
            try:
                url = await storage_service.get_presigned_url(f.storage_key, expires=3600)
                url = storage_service.to_public_url(url)
                attachments_text += f"\n附件: {f.original_name} ({url})"
            except Exception:
                logger.warning("Failed to generate presigned URL for file %s", f.id)
        if attachments_text:
            messages[-1]["content"] += attachments_text

    # 非法档位一律丢弃而不是报错（口径见 sanitize_approval_level）。
    from app.services.tunnel.adapter import sanitize_approval_level

    approval_level = sanitize_approval_level(
        data.approval_level, where=f"workbench chat session_id={session_id}",
    )

    # 泵化之后这个生成器活得比 HTTP 请求久，请求级的东西一律不能带进去：
    # current_user 是 ORM 对象，请求那份 db 一关它就 expire，异步下再读属性就是
    # MissingGreenlet。只需要 id，先取成普通字符串。session / _inst 两个实体在
    # 生成器里用自己的 emit_db 重新加载（见下）。
    chat_user_id = current_user.id

    async def stream():
        nonlocal session, _inst
        from app.schemas.agent_event import PlanStep, StepStatus, StopReason
        from app.services.agent_event_emitter import (
            AgentEventEmitter,
            usage_from_payload,
        )
        from app.services.agent_run_registry import agent_run_registry
        from app.services.tunnel.adapter import STREAM_HEARTBEAT
        from app.services.tunnel.protocol import TunnelMessageType

        async with async_session_factory() as emit_db:
            # 这一轮由后台泵驱动，请求那份 db 会先一步关掉。本轮全程要读属性的
            # 两个 ORM 实体挂到 emit_db 上重新加载一遍，生命周期才跟泵对齐；
            # 拿不到（会话/实例同时被删）就退回请求那份，反正马上要报错收场。
            session = (
                await workbench_service.get_workbench_session_unscoped(
                    emit_db, session_id,
                )
            ) or session
            _inst = await emit_db.get(_Inst, instance_id) or _inst

            emitter = AgentEventEmitter(
                db=emit_db,
                session_id=session_id,
                user_id=chat_user_id,
                instance_id=instance_id,
                model=session.model_override or "default",
                goal=data.message,
            )
            yield await emitter.start()

            cancel_event = agent_run_registry.cancel_event(emitter.run_id)
            pause_event = agent_run_registry.pause_event(emitter.run_id)

            full_response = ""
            input_tokens = 0
            output_tokens = 0
            cached_tokens = 0
            # None = 这个引擎没上报后台任务（老 bridge / 其他引擎），与「上报了但
            # 是空的」不是一回事：后者才是「都跑完了，撤掉横幅」。
            background_tasks: list[dict] | None = None
            budget_stopped = False
            # Per-index state for streaming tool_calls: tracks whether
            # tool.invoked has been emitted yet for each index and buffers
            # any arguments_delta that arrive before id+name are complete.
            tool_delta_state: dict[int, dict] = {}
            # Tracks tool calls already opened via the direct agent-event channel
            # (CHAT_RESPONSE_AGENT_EVENT) so a `result` can compute latency and so
            # we don't double-open. Also tracks whether a plan has been emitted yet
            # (first plan -> plan.created, later -> plan.updated).
            agent_tool_started_at: dict[str, float] = {}
            # agent-event 工具结果帧不带 name，start 阶段记下 call_id -> tool name，
            # result 阶段据此识别知识库检索工具并抽取引用来源（openclaw 链路）。
            agent_tool_names: dict[str, str] = {}
            # 写文件类工具：start 时记下目标路径与字节数，result 成功时按 deliver
            # 分流——交付工具即时登记产物，普通写文件只进缓冲等 run 末统一筛选。
            pending_file_writes: dict[str, dict[str, Any]] = {}
            # 工具级检测到的候选文件 {rel_path: size}，run 末与快照 diff 合并后
            # 一起过交付物筛选，避免生成脚本、中间 json 直接冒出来当附件。
            buffered_candidates: dict[str, int | None] = {}
            # 共享文件工具 upload_file：result 成功时把上传的黑板文件登记为产物。
            pending_shared_uploads: set[str] = set()
            emitted_artifact_paths: set[str] = set()
            # 本次 run 已发过引用来源的文档键，跨多次 search 调用去重。
            emitted_citation_docs: set[str] = set()
            # 本次 run 已推送过 task.* 事件的任务 id：既做去重（同一任务会被反复
            # update），也作为 run 末兜底扫描的排除集。
            emitted_task_ids: set[str] = set()
            # run 起始时刻，任务兜底扫描的时间窗下界。
            run_started_at = datetime.now(timezone.utc)
            plan_emitted = False

            async def _task_event_for(result: Any):
                """从工具结果里识别黑板任务动作，返回要发的 SSE 或 None。

                两条引擎链路共用（openclaw agent-event / qwenpaw tool-result），
                口径必须一致，故收敛到这一处。
                """
                envelope = extract_task_envelope(result)
                if envelope is None:
                    return None
                return await emit_task_event(
                    emitter, envelope,
                    session_id=session_id,
                    emitted_task_ids=emitted_task_ids,
                )

            async def _artifact_for_pending(pending: dict[str, Any]):
                """写文件/交付工具成功后的产物处理，返回要发的 Artifact 或 None。

                - 交付工具（send_file_to_user）：探测文件确实存在后即时登记，
                  让下载链接随工具结果实时出现；文件不存在就不发死链。
                - 普通写文件工具：只进缓冲，run 末与快照 diff 一起过交付物筛选，
                  避免生成脚本、中间产物直接冒充交付物。
                """
                rel_path = _normalize_sandbox_relpath(
                    pending["raw_path"], session_id, _ws_rel,
                )
                if not rel_path or rel_path in emitted_artifact_paths:
                    return None
                if not pending.get("deliver"):
                    buffered_candidates.setdefault(rel_path, pending["size"])
                    return None
                status, probed_size = await _probe_sandbox_file(_inst, emit_db, rel_path)
                if status == "missing":
                    logger.trace("skip artifact for missing sandbox file: %s", rel_path)
                    return None
                emitted_artifact_paths.add(rel_path)
                return _build_file_artifact(
                    session_id, rel_path,
                    probed_size if probed_size is not None else pending["size"],
                )

            # run 前拍会话目录快照，结束后 diff 找出本轮产出的文件登记为产物
            # （覆盖 shell 命令等工具级检测感知不到的文件生成方式）。
            _session_root = f"{_ws_rel}/{session_id}"
            pre_snapshot = await _snapshot_session_files(_inst, emit_db, _session_root)
            # 轮内预算门禁。轮间门禁已经在落用户消息之前查过一次，这里查的是
            # **本轮跑到一半**烧超没有；没挂预算时它整个不工作。
            budget_guard = await session_budget.in_turn_guard(
                emit_db, instance_id=instance_id,
                status=await session_budget.session_budget_status_by_id(
                    emit_db, session_id,
                ),
            )
            chat_stream = None
            try:
                chat_stream = await tunnel_adapter.send_chat_request(
                    instance_id, messages,
                    workspace_id=session.workspace_id,
                    stream=True,
                    # 会话级 session key：工作台一个用户只有一个 workspace，
                    # 不带上它则该用户的所有对话在 qwenpaw 侧共用一个队列串行，
                    # 任一 run 卡住就会把其余对话全部堵死。
                    session_key=session_id,
                    approval_level=approval_level,
                    # 会话选定的模型。dataagent bridge 会据此把引擎的 active
                    # provider 热切过去；其余引擎忽略（工作台侧已置灰选择器）。
                    model=session.model_override or "",
                    effort=session.effort_override or "",
                    # 工具审批期间隧道上一帧不发，这条 SSE 要靠心跳撑过网关的
                    # 300s 读超时，否则 run 被判 aborted、审批卡片再也点不动。
                    heartbeat=True,
                )
                # Bind this run to the tunnel request so /runs/{id}/abort can
                # forward a CHAT_CANCEL to the instance and truly stop the agent.
                request_id = getattr(chat_stream, "request_id", None)
                if request_id:
                    agent_run_registry.bind_request(
                        emitter.run_id, instance_id, request_id,
                    )
                async for chunk_msg in chat_stream:
                    # 轮内预算门禁：一轮可以跑几十次模型请求，只在轮间卡的话超出量
                    # 没有实际上界。撞上就把 CHAT_CANCEL 送下去让引擎收手，然后**继续
                    # 读到收尾帧**——引擎被打断后仍会回一帧 done，本轮的真实用量在
                    # 那里面，直接掐断的话这一轮就白烧了、账还记不上。
                    if not budget_stopped and await budget_guard.tripped(emit_db):
                        budget_stopped = True
                        logger.info(
                            "workbench run hit budget mid-turn: run_id=%s session_id=%s",
                            emitter.run_id, session_id,
                        )
                        if request_id:
                            try:
                                await tunnel_adapter.send_chat_cancel(
                                    instance_id, request_id,
                                )
                            except Exception as e:  # noqa: BLE001
                                # 送不下去也要把 stop_reason 记成 budget_reached：
                                # 用户该知道这一轮为什么停，哪怕引擎那边还在跑。
                                logger.warning(
                                    "budget stop cancel failed: run_id=%s err=%s",
                                    emitter.run_id, e,
                                )
                    # 静默心跳：隧道上没有新帧，但要给浏览器发点东西，否则网关的
                    # 300s 读超时会掐断 SSE。SSE 注释行不带 data:，前端解析时
                    # 天然跳过，也不占 event_id、不落库。工具审批一等就是几分钟，
                    # 这条保活是审批卡片还点得动的前提。
                    if chunk_msg.type == STREAM_HEARTBEAT:
                        yield ": ping\n\n"
                        continue
                    logger.trace("Workbench stream: chunk_msg type=%s", chunk_msg.type)
                    if cancel_event is not None and cancel_event.is_set():
                        await _persist_workbench_reply(
                            workspace_id=session.workspace_id,
                            conversation_id=session.conversation_id,
                            instance_id=instance_id,
                            content=full_response,
                            run_id=emitter.run_id,
                            session_id=session_id,
                            allow_empty=True,
                        )
                        yield await emitter.run_aborted()
                        return
                    while pause_event is not None and pause_event.is_set():
                        if cancel_event is not None and cancel_event.is_set():
                            await _persist_workbench_reply(
                                workspace_id=session.workspace_id,
                                conversation_id=session.conversation_id,
                                instance_id=instance_id,
                                content=full_response,
                                run_id=emitter.run_id,
                                session_id=session_id,
                                allow_empty=True,
                            )
                            yield await emitter.run_aborted()
                            return
                        await asyncio.sleep(0.2)

                    if chunk_msg.type == TunnelMessageType.CHAT_RESPONSE_ERROR:
                        # 隧道断连、实例重启都从这里收尾。同样要挂住 run_id：
                        # 出错的 run 更需要能回看到底走到哪一步。
                        await _persist_workbench_reply(
                            workspace_id=session.workspace_id,
                            conversation_id=session.conversation_id,
                            instance_id=instance_id,
                            content=full_response,
                            run_id=emitter.run_id,
                            session_id=session_id,
                            allow_empty=True,
                        )
                        # 用量跟着 error 帧一起记：失败的轮次一样烧了 token，
                        # 不记的话反复失败就能绕过预算上限。带不带得上由实例侧
                        # 决定，带不上按 0 记（隧道断连这类本来就没有用量可带）。
                        err_in, err_out, err_cached = usage_from_payload(
                            chunk_msg.payload,
                        )
                        yield await emitter.run_error(
                            chunk_msg.payload.get("error", "unknown"),
                            input_tokens=err_in,
                            output_tokens=err_out,
                            cached_tokens=err_cached,
                            background_tasks=_background_tasks_payload(chunk_msg.payload),
                        )
                        return
                    if chunk_msg.type == TunnelMessageType.CHAT_RESPONSE_DONE:
                        input_tokens, output_tokens, cached_tokens = (
                            usage_from_payload(chunk_msg.payload)
                        )
                        # 收尾时刻仍在实例里跑着的后台任务。用户这一轮结束后它们
                        # 还会继续跑几十分钟，界面上只剩一句「已完成」的话，用户
                        # 分不出任务是跑完了还是还在后台跑。
                        background_tasks = _background_tasks_payload(chunk_msg.payload)
                        break
                    if chunk_msg.type == TunnelMessageType.CHAT_RESPONSE_AGENT_EVENT:
                        # Direct agent-event passthrough from the channel plugin's
                        # subscription to OpenClaw's in-process event bus. Carries
                        # tool/thinking/plan mid-state that the chat-completions SSE
                        # drops. payload = {stream, data, seq}.
                        ev_stream = chunk_msg.payload.get("stream")
                        ev_data = chunk_msg.payload.get("data") or {}
                        if ev_stream == "tool":
                            call_id = str(ev_data.get("toolCallId") or "")
                            phase = ev_data.get("phase")
                            if not call_id:
                                continue
                            if phase == "start":
                                name = str(ev_data.get("name") or "tool")
                                args = ev_data.get("args")
                                if not isinstance(args, dict):
                                    args = {} if args is None else {"raw": args}
                                agent_tool_started_at[call_id] = time.monotonic()
                                agent_tool_names[call_id] = name
                                if name.lower() in _FILE_WRITE_TOOLS:
                                    raw_path = _extract_file_path_arg(args)
                                    if raw_path:
                                        content = args.get("content")
                                        pending_file_writes[call_id] = {
                                            "raw_path": raw_path,
                                            "size": (
                                                len(content.encode("utf-8"))
                                                if isinstance(content, str) else None
                                            ),
                                            "deliver": False,
                                        }
                                if (
                                    name.lower() in _SHARED_FILE_TOOLS
                                    and args.get("action") == "upload_file"
                                ):
                                    pending_shared_uploads.add(call_id)
                                yield await emitter.tool_invoked(
                                    call_id=call_id, name=name,
                                    source=_map_tool_source(name, ev_data),
                                    args=args,
                                )
                            elif phase == "result":
                                started = agent_tool_started_at.pop(call_id, None)
                                latency_ms = (
                                    int((time.monotonic() - started) * 1000)
                                    if started is not None else 0
                                )
                                is_error = ev_data.get("isError") is True
                                yield await emitter.tool_completed(
                                    call_id=call_id,
                                    ok=not is_error,
                                    latency_ms=latency_ms,
                                    result=ev_data.get("result"),
                                    error=(
                                        str(ev_data.get("error") or ev_data.get("result") or "")
                                        if is_error else None
                                    ),
                                )
                                # 知识库检索命中 -> 引用来源（openclaw 链路，完整结果透传）。
                                if (
                                    not is_error
                                    and agent_tool_names.pop(call_id, "") == _KB_TOOL_NAME
                                ):
                                    hits = _kb_hits_from_tool_result(ev_data.get("result"))
                                    for cite in _build_kb_citations(hits, emitted_citation_docs):
                                        yield await emitter.citation_added(cite)
                                # 黑板任务动作 -> 对话内任务卡片（openclaw 链路）。
                                if not is_error:
                                    task_sse = await _task_event_for(ev_data.get("result"))
                                    if task_sse:
                                        yield task_sse
                                pending = pending_file_writes.pop(call_id, None)
                                if pending and not is_error:
                                    artifact = await _artifact_for_pending(pending)
                                    if artifact is not None:
                                        yield await emitter.artifact_created(artifact)
                                if call_id in pending_shared_uploads:
                                    pending_shared_uploads.discard(call_id)
                                    if not is_error:
                                        info = _extract_shared_file_info(
                                            ev_data.get("result"),
                                        )
                                        shared_key = (
                                            f"shared:{info['id']}" if info else None
                                        )
                                        if shared_key and shared_key not in emitted_artifact_paths:
                                            emitted_artifact_paths.add(shared_key)
                                            yield await emitter.artifact_created(
                                                _build_shared_file_artifact(session_id, info)
                                            )
                            continue
                        if ev_stream == "progress":
                            # 一行进度。dataagent bridge 用它透出子智能体的动静
                            # （父调用的卡片上显示子智能体在调什么），以及上下文
                            # 压缩这类「看着卡住其实在干活」的状态。
                            #
                            # 带 toolCallId 的挂在那张工具卡片上；**不带的是轮次级**
                            # 的（P1-A-2），挂在 run 头部——压缩常发生在两次工具调用
                            # 之间，那时候没有卡片可挂，而那正是最需要它的时候。
                            # 轮次级允许空消息，语义是「把那行清掉」。
                            prog_call_id = str(ev_data.get("toolCallId") or "")
                            prog_message = str(ev_data.get("message") or "")
                            if prog_call_id:
                                if prog_message:
                                    yield await emitter.tool_progress(
                                        call_id=prog_call_id, message=prog_message,
                                    )
                            else:
                                yield await emitter.run_progress(
                                    message=prog_message,
                                    phase=str(ev_data.get("phase") or "") or None,
                                )
                            continue
                        if ev_stream == "thinking":
                            delta = ev_data.get("delta") or ev_data.get("text") or ""
                            if delta:
                                yield await emitter.thinking_delta(str(delta))
                            continue
                        if ev_stream == "plan":
                            raw_steps = ev_data.get("steps")
                            steps: list[PlanStep] = []
                            if isinstance(raw_steps, list):
                                for i, s in enumerate(raw_steps):
                                    title = s if isinstance(s, str) else (
                                        (s or {}).get("title") if isinstance(s, dict) else None
                                    )
                                    if not title:
                                        continue
                                    steps.append(PlanStep(
                                        id=str(i), title=str(title), status=StepStatus.PENDING,
                                    ))
                            if steps:
                                if plan_emitted:
                                    yield await emitter.plan_updated(steps)
                                else:
                                    plan_emitted = True
                                    yield await emitter.plan_created(steps)
                            continue
                        continue
                    if chunk_msg.type == TunnelMessageType.CHAT_RESPONSE_TOOL:
                        # Legacy at-end consolidated tool message — bridges now
                        # stream via CHAT_RESPONSE_TOOL_DELTA, but we keep this
                        # branch so older bridge versions still surface the call.
                        call_id = chunk_msg.payload.get("call_id", "")
                        if call_id and call_id not in {
                            s.get("call_id") for s in tool_delta_state.values()
                        }:
                            tool_name = chunk_msg.payload.get("name", "unknown")
                            tool_args_raw = chunk_msg.payload.get("arguments", "{}")
                            try:
                                tool_args = (
                                    json.loads(tool_args_raw)
                                    if isinstance(tool_args_raw, str)
                                    else tool_args_raw
                                )
                            except (json.JSONDecodeError, TypeError):
                                tool_args = {"raw": tool_args_raw}
                            # qwenpaw/hermes 链路的工具级产物检测：写文件工具与
                            # send_file_to_user 交付工具，结果成功时登记产物
                            # （对齐 openclaw agent-event 链路的处理）。
                            lname = str(tool_name).lower()
                            if (
                                lname in _FILE_WRITE_TOOLS
                                or lname in _SEND_FILE_TOOLS
                            ) and isinstance(tool_args, dict):
                                raw_path = _extract_file_path_arg(tool_args)
                                if raw_path:
                                    content = tool_args.get("content")
                                    pending_file_writes[call_id] = {
                                        "raw_path": raw_path,
                                        "size": (
                                            len(content.encode("utf-8"))
                                            if isinstance(content, str) else None
                                        ),
                                        "deliver": lname in _SEND_FILE_TOOLS,
                                    }
                            yield await emitter.tool_invoked(
                                call_id=call_id, name=tool_name,
                                source=_map_tool_source(tool_name, chunk_msg.payload),
                                args=tool_args,
                            )
                        continue
                    if chunk_msg.type == TunnelMessageType.CHAT_RESPONSE_TOOL_RESULT:
                        call_id = chunk_msg.payload.get("call_id", "")
                        if not call_id:
                            continue
                        ok = bool(chunk_msg.payload.get("ok", True))
                        latency_ms = int(chunk_msg.payload.get("latency_ms") or 0)
                        error = chunk_msg.payload.get("error")
                        result = chunk_msg.payload.get("result")
                        yield await emitter.tool_completed(
                            call_id=call_id, ok=ok, latency_ms=latency_ms,
                            result=result, error=error if not ok else None,
                        )
                        # 知识库检索命中 -> 引用来源（qwenpaw 链路，bridge 侧已抽取的
                        # 精简 hits 经 payload.kb_hits 透传，绕开工具结果文本截断）。
                        if ok:
                            for cite in _build_kb_citations(
                                chunk_msg.payload.get("kb_hits"), emitted_citation_docs,
                            ):
                                yield await emitter.citation_added(cite)
                        # 黑板任务动作 -> 对话内任务卡片（qwenpaw/hermes 链路）。
                        if ok:
                            task_sse = await _task_event_for(result)
                            if task_sse:
                                yield task_sse
                        # 写文件 -> 进缓冲；send_file_to_user 成功 -> 实时登记产物。
                        pending = pending_file_writes.pop(call_id, None)
                        if pending and ok and _qwenpaw_tool_result_ok(result):
                            artifact = await _artifact_for_pending(pending)
                            if artifact is not None:
                                yield await emitter.artifact_created(artifact)
                        continue
                    if chunk_msg.type == TunnelMessageType.CHAT_RESPONSE_APPROVAL:
                        # qwenpaw 工具审批：引擎此刻正阻塞等待用户决定，run 不会结束。
                        approval_sse = await apply_approval_frame(
                            emitter, chunk_msg.payload,
                        )
                        if approval_sse is not None:
                            yield approval_sse
                        continue
                    if chunk_msg.type == TunnelMessageType.CHAT_RESPONSE_TOOL_DELTA:
                        idx = int(chunk_msg.payload.get("index", 0))
                        state = tool_delta_state.setdefault(idx, {
                            "call_id": "", "name": "", "args_buf": "", "invoked": False,
                        })
                        delta_id = chunk_msg.payload.get("id") or ""
                        delta_name = chunk_msg.payload.get("name") or ""
                        delta_args = chunk_msg.payload.get("arguments_delta") or ""
                        if delta_id:
                            state["call_id"] = delta_id
                        if delta_name:
                            state["name"] = delta_name
                        # Emit tool.invoked the moment we have both id+name.
                        if state["call_id"] and state["name"] and not state["invoked"]:
                            state["invoked"] = True
                            yield await emitter.tool_invoked(
                                call_id=state["call_id"], name=state["name"],
                                source=_map_tool_source(
                                    state["name"], chunk_msg.payload,
                                ),
                                args={},
                            )
                            # Flush any args buffered before invoked was emitted.
                            if state["args_buf"]:
                                yield await emitter.tool_args_delta(
                                    call_id=state["call_id"], delta=state["args_buf"],
                                )
                                state["args_buf"] = ""
                        if delta_args:
                            if state["invoked"]:
                                yield await emitter.tool_args_delta(
                                    call_id=state["call_id"], delta=delta_args,
                                )
                            else:
                                state["args_buf"] += delta_args
                        continue
                    if chunk_msg.type == TunnelMessageType.CHAT_RESPONSE_THINKING:
                        thinking_text = chunk_msg.payload.get("content", "")
                        if thinking_text:
                            yield await emitter.thinking_delta(thinking_text)
                        continue
                    content = chunk_msg.payload.get("content", "")
                    if content:
                        full_response += content
                        yield await emitter.message_delta(content)
            except ConnectionError as e:
                yield await emitter.run_error(str(e), retryable=True)
                return
            except asyncio.CancelledError:
                # 泵被取消：进程关闭，或 /runs/{id}/abort。**浏览器断开走不到
                # 这里**——SSE 只是 hub 的订阅者，断一个订阅者不碰泵。
                #
                # 收尾必须挡住取消：当前 task 已处于取消态，直接 await 会在第一个
                # 真正的挂起点（建 DB 连接）就被打断，run 于是永远停在 running。
                # 2026-09-10 线上那条 9cd5aa8d 就是这么留下的，日志里配套的是
                # 「Client disconnect interrupted connection cleanup」。
                #
                # 收尾事件不再 yield：这一刻多半已经没有订阅者，落库就够——前端
                # 刷新后靠 /runs/{id}/events 回放拿到 run.aborted。
                await workbench_service.settle_cancelled_run(
                    emitter=emitter,
                    workspace_id=session.workspace_id,
                    conversation_id=session.conversation_id,
                    instance_id=instance_id,
                    content=full_response,
                    session_id=session_id,
                )
                raise
            except Exception as e:
                yield await emitter.run_error(f"stream failed: {e}", retryable=False)
                return
            finally:
                # 消费循环无论怎么退出，隧道那头的流注册都要撤掉。正常收尾时流
                # 早已自行注销，这里空转；异常/取消路径靠它兜住——不撤的话引擎
                # 后续每一帧都会被投进一个没人读的队列，既不判孤儿也不下发
                # chat.cancel，一条告警都不会有。
                if chat_stream is not None:
                    await chat_stream.aclose()

            # If cancel landed mid-iteration, the channel aborts the gateway fetch
            # and ends the upstream stream with `done`, so the `async for` exits
            # normally. Finalize as aborted (not completed) and keep the partial.
            if cancel_event is not None and cancel_event.is_set():
                await _persist_workbench_reply(
                    workspace_id=session.workspace_id,
                    conversation_id=session.conversation_id,
                    instance_id=instance_id,
                    content=full_response,
                    run_id=emitter.run_id,
                    session_id=session_id,
                    allow_empty=True,
                )
                yield await emitter.run_aborted()
                return

            # run 末统一登记产物：快照 diff（覆盖 shell 命令等感知不到的生成方式）
            # 与工具级检测的缓冲候选合并后，一起过交付物筛选——只留回复正文提到
            # 的文件，把生成脚本、中间产物挡在附件区之外。已即时发过的路径经
            # emitted_artifact_paths 去重。失败只降级为"无产物"，不影响回复。
            post_snapshot: dict[str, tuple[float, int]] | None = None
            changed: list[tuple[str, int, float]] = []
            if pre_snapshot is not None:
                post_snapshot = await _snapshot_session_files(
                    _inst, emit_db, _session_root,
                )
                if post_snapshot is not None:
                    changed = _diff_snapshot(pre_snapshot, post_snapshot)
            candidates = _merge_artifact_candidates(
                changed, buffered_candidates, post_snapshot, time.time(),
            )
            for rel_path, size in _select_run_artifacts(candidates, full_response):
                if rel_path in emitted_artifact_paths:
                    continue
                if rel_path not in (post_snapshot or {}):
                    # 快照没见过的候选（写到会话目录之外，或快照扫描失败）：
                    # 探一下再登记，别把不存在的路径做成死链。
                    status, probed_size = await _probe_sandbox_file(
                        _inst, emit_db, rel_path,
                    )
                    if status == "missing":
                        logger.trace(
                            "skip artifact for missing sandbox file: %s", rel_path,
                        )
                        continue
                    if probed_size is not None:
                        size = probed_size
                emitted_artifact_paths.add(rel_path)
                yield await emitter.artifact_created(
                    _build_file_artifact(session_id, rel_path, size)
                )

            # 验收标准由**独立 grader** 判（P2-B-2）：智能体不再给自己打勾。
            # 只评这一轮动过的任务，判据与下面的任务兜底一致。评不动就不动。
            for acc_sse in await grade_touched_tasks(
                emitter,
                workspace_id=session.workspace_id,
                session_id=session_id,
                instance_id=instance_id,
                since=run_started_at,
                deliverable=OutcomeDeliverable(
                    text=full_response or "",
                    artifacts=tuple(
                        OutcomeArtifactRef(name=p.rsplit("/", 1)[-1])
                        for p in sorted(emitted_artifact_paths)
                    ),
                ),
                objective=(data.message or "")[:500],
            ):
                yield acc_sse

            # 任务兜底：信封可能因工具结果截断、脚本被改写而丢失，按时间窗补一次。
            for task_sse in await sweep_unlinked_tasks(
                emitter,
                workspace_id=session.workspace_id,
                session_id=session_id,
                instance_id=instance_id,
                since=run_started_at,
                emitted_task_ids=emitted_task_ids,
            ):
                yield task_sse

            yield await emitter.run_completed(
                input_tokens=input_tokens,
                output_tokens=output_tokens or len(full_response),
                cached_tokens=cached_tokens,
                final_summary=full_response[:200] if full_response else None,
                # 中途撞了上限就如实记 budget_reached，口径与调度编排一致：
                # 已交付的部分照常保留，前端据此说明这一轮为什么停得早。
                stop_reason=(
                    StopReason.BUDGET_REACHED if budget_stopped else StopReason.END_TURN
                ),
                background_tasks=background_tasks,
            )

        # Persist as workspace message (preserves existing UX outside of run)。
        # 纯工具执行、审批超时这类 run 没有正文，仍要落一条空消息挂住 run_id，
        # 否则 /sessions/{id}/messages 反查不到这个 run，刷新后整段执行过程消失。
        await _persist_workbench_reply(
            workspace_id=session.workspace_id,
            conversation_id=session.conversation_id,
            instance_id=instance_id,
            content=full_response,
            run_id=emitter.run_id,
            session_id=session_id,
            allow_empty=True,
        )

    # 这一轮交给后台泵驱动，HTTP 这边只是它的订阅者：浏览器刷新、切页、网络抖动
    # 都只是掉一个订阅者，引擎照常跑完，事件照常落 agent_run_events，用户回来走
    # /runs/{id}/events?since= 就能接着看。原先直接把生成器交给 StreamingResponse，
    # 客户端一断开生成器就被 cancel，整轮报废（见 run_stream_hub 的模块注释）。
    hub = RunStreamHub()
    spawn_pump(stream(), hub, label=f"session={session_id}")
    return StreamingResponse(hub.subscribe(), media_type="text/event-stream")


@router.get("/sessions/{session_id}/messages", response_model=ApiResponse[dict])
async def get_session_messages(
    session_id: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Get messages for a workbench session."""
    session = await workbench_service.get_workbench_session_unscoped(db, session_id)
    if session is None:
        return ApiResponse(error_code=40430, message="会话不存在")
    await workbench_service.ensure_session_accessible(db, current_user, session)

    from sqlalchemy import func

    base_q = select(WorkspaceMessage).where(
        WorkspaceMessage.conversation_id == session.conversation_id,
        WorkspaceMessage.deleted_at.is_(None),
    )

    count_q = select(func.count()).select_from(base_q.subquery())
    count_result = await db.execute(count_q)
    total = count_result.scalar() or 0

    offset = (page - 1) * page_size
    result = await db.execute(
        base_q.order_by(WorkspaceMessage.created_at.asc())
        .offset(offset).limit(page_size)
    )
    messages = result.scalars().all()

    # Collect run events for any message with a run_id. Single query keyed
    # by run_id IN (...) so the frontend can replay tool calls + thinking
    # blocks via the agent-run store without an extra round-trip per message.
    runs_payload: dict[str, dict] = {}
    run_ids = [m.run_id for m in messages if m.run_id]
    if run_ids:
        from app.models.agent_run_event import AgentRunEvent

        events_result = await db.execute(
            select(AgentRunEvent)
            .where(AgentRunEvent.run_id.in_(run_ids))
            .order_by(AgentRunEvent.run_id, AgentRunEvent.event_id.asc())
        )
        for ev in events_result.scalars().all():
            bucket = runs_payload.setdefault(ev.run_id, {"events": []})
            bucket["events"].append(ev.payload)

    return ApiResponse(data={
        "messages": [
            {
                "id": m.id,
                "sender_type": m.sender_type,
                "sender_name": m.sender_name,
                "content": m.content,
                "created_at": m.created_at.isoformat() if m.created_at else "",
                "attachments": m.attachments,
                "run_id": m.run_id,
            }
            for m in messages
        ],
        "runs": runs_payload,
        "total": total,
        "page": page,
        "page_size": page_size,
    })


# ── File Upload ──────────────────────────────────────────


@router.post("/sessions/{session_id}/files", response_model=ApiResponse[FileUploadResponse])
async def upload_session_file(
    session_id: str,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Upload a reference file for a workbench session."""
    from app.models.workspace_file import WorkspaceFile
    from app.services import storage_service

    session = await workbench_service.get_workbench_session_unscoped(db, session_id)
    if session is None:
        return ApiResponse(error_code=40430, message="会话不存在")
    await workbench_service.ensure_session_accessible(db, current_user, session)

    if not storage_service.is_configured():
        return ApiResponse(error_code=50301, message="对象存储未配置")

    content = await file.read()
    if len(content) > MAX_UPLOAD_SIZE:
        return ApiResponse(error_code=40002, message="文件大小超过限制（最大 20MB）")

    storage_key = await storage_service.upload_file(
        file_content=content,
        filename=file.filename or "unnamed",
        content_type=file.content_type or "application/octet-stream",
        workspace_id=session.workspace_id,
    )

    wf = WorkspaceFile(
        workspace_id=session.workspace_id,
        uploader_id=current_user.id,
        original_name=file.filename or "unnamed",
        file_size=len(content),
        content_type=file.content_type or "application/octet-stream",
        storage_key=storage_key,
    )
    db.add(wf)
    await db.commit()
    await db.refresh(wf)

    return ApiResponse(data=FileUploadResponse(
        file_id=wf.id,
        file_name=wf.original_name,
        file_size=wf.file_size,
    ))


# ── Workspace Files (agent sandbox filesystem) ───────────


async def _delegated_instance_id(
    db: AsyncSession, session_id: str, instance_id: str,
) -> str | None:
    """确认 *instance_id* 在这条任务会话里真的被委派过，是则返回它。

    任务会话不绑实例，产物 URL 自带 instance_id（见 session_artifacts），所以这个
    参数是用户可改的输入 —— 必须回查本会话的 run 树，否则就成了「随便填个实例 id
    就能读它沙箱」的越权口子。每次委派都会给被委派者建一条子 run（见
    dispatch/orchestrator），有记录即代表这位员工确实为本会话干过活。
    """
    return await db.scalar(
        select(AgentRun.instance_id).where(
            AgentRun.session_id == session_id,
            AgentRun.instance_id == instance_id,
            AgentRun.deleted_at.is_(None),
        ).limit(1)
    )


async def _resolve_session_instance(
    db: AsyncSession, current_user: User, session_id: str,
    instance_id: str = "",
) -> "Instance":
    """Resolve the AI employee instance whose sandbox a session may read.

    Returns the Instance model so callers can read runtime-specific attributes
    (e.g. ``runtime`` for workspace path computation).

    普通单聊取会话绑定的那位员工，``instance_id`` 忽略。任务会话（kind ==
    dispatch）不绑实例，每轮由编排器决定委派给谁，因此必须由调用方指明要读哪位
    员工的沙箱，并经 ``_delegated_instance_id`` 确认这位员工在本会话委派过。
    """
    from app.models.instance import Instance

    session = await workbench_service.get_workbench_session_unscoped(db, session_id)
    if session is None:
        raise NotFoundError("会话不存在", "errors.workbench.session_not_found")
    await workbench_service.ensure_session_accessible(db, current_user, session)

    target_id = session.instance_id
    if session.kind == SessionKind.dispatch:
        if not instance_id:
            raise BadRequestError(
                "任务会话需指明 AI 员工", "errors.workbench.dispatch_needs_instance",
            )
        target_id = await _delegated_instance_id(db, session_id, instance_id)
        if not target_id:
            raise ForbiddenError(
                "该 AI 员工未参与此任务", "errors.workbench.instance_not_in_session",
            )
    if not target_id:
        raise BadRequestError("会话未绑定 AI 员工", "errors.workbench.session_no_instance")
    instance = await db.get(Instance, target_id)
    if instance is None or instance.deleted_at is not None:
        raise NotFoundError("实例不存在", "errors.instance.not_found")
    return instance


def _foreign_session_dir(
    user_path: str, session_id: str, workspace_rel: str,
) -> str | None:
    """从浏览/下载路径里取出"另一个会话目录"的 id，没有则返回 None。

    只认 ``{workspace_rel}/{uuid}/…`` 形态——用于判断是否值得为它查一次库。
    """
    if not user_path:
        return None
    p = user_path.strip().replace("\\", "/")
    prefix = workspace_rel + "/"
    if not p.startswith(prefix):
        return None
    head = p[len(prefix):].split("/", 1)[0]
    if head == session_id or not _SESSION_DIR_PATTERN.match(head):
        return None
    return head


async def _sibling_session_allowance(
    db: AsyncSession,
    current_user: User,
    session_id: str,
    user_path: str,
    workspace_rel: str,
    instance: "Instance",
) -> frozenset[str]:
    """路径指向本人其他工作台会话目录时放行该目录，否则返回空集。

    qwenpaw 的对话历史按 workspace 持久化，agent 会复用旧会话目录写文件
    （见 ``_normalize_sandbox_relpath``），产物路径因此可能落在兄弟会话下。
    这些文件同属当前用户、同一 AI 员工实例，允许读取；跨用户仍由
    ``get_workbench_session(..., current_user.id)`` 拦住。
    """
    foreign = _foreign_session_dir(user_path, session_id, workspace_rel)
    if foreign is None:
        return frozenset()
    sibling = await workbench_service.get_workbench_session_unscoped(db, foreign)
    if sibling is None or sibling.instance_id != instance.id:
        return frozenset()
    try:
        await workbench_service.ensure_session_accessible(db, current_user, sibling)
    except NotFoundError:
        return frozenset()
    return frozenset({foreign})


@router.get("/files", response_model=ApiResponse)
async def list_workbench_files(
    session_id: str = Query(..., alias="session_id"),
    path: str = Query(default="", alias="path"),
    instance_id: str = Query(default="", alias="instance_id"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """List files in the session's AI employee sandbox filesystem."""
    from app.services import enterprise_file_service

    instance = await _resolve_session_instance(
        db, current_user, session_id, instance_id,
    )
    ws_rel = _workspace_rel_for_runtime(instance.runtime, instance.agent_key)
    cv_rel = _canvas_rel_for_runtime(instance.runtime)
    siblings = await _sibling_session_allowance(
        db, current_user, session_id, path, ws_rel, instance,
    )
    safe_path = _resolve_session_path(session_id, path, ws_rel, cv_rel, siblings)
    data = await enterprise_file_service.list_files_for_instance(instance.id, safe_path, db)
    return ApiResponse(data=data)


@router.get("/files/content", response_model=ApiResponse)
async def read_workbench_file(
    session_id: str = Query(..., alias="session_id"),
    path: str = Query(..., alias="path"),
    instance_id: str = Query(default="", alias="instance_id"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Read a file's content from the session's AI employee sandbox."""
    from app.services import enterprise_file_service

    instance = await _resolve_session_instance(
        db, current_user, session_id, instance_id,
    )
    ws_rel = _workspace_rel_for_runtime(instance.runtime, instance.agent_key)
    cv_rel = _canvas_rel_for_runtime(instance.runtime)
    siblings = await _sibling_session_allowance(
        db, current_user, session_id, path, ws_rel, instance,
    )
    safe_path = _resolve_session_path(session_id, path, ws_rel, cv_rel, siblings)
    data = await enterprise_file_service.read_file_for_instance(instance.id, safe_path, db)
    return ApiResponse(data=data)


@router.get("/files/download")
async def download_workbench_file(
    session_id: str = Query(..., alias="session_id"),
    path: str = Query(..., alias="path"),
    instance_id: str = Query(default="", alias="instance_id"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Download a file from the session's AI employee sandbox."""
    from app.services import enterprise_file_service

    instance = await _resolve_session_instance(
        db, current_user, session_id, instance_id,
    )
    ws_rel = _workspace_rel_for_runtime(instance.runtime, instance.agent_key)
    cv_rel = _canvas_rel_for_runtime(instance.runtime)
    siblings = await _sibling_session_allowance(
        db, current_user, session_id, path, ws_rel, instance,
    )
    safe_path = _resolve_session_path(session_id, path, ws_rel, cv_rel, siblings)
    raw_bytes, filename, mime_type = await enterprise_file_service.download_file_for_instance(
        instance.id, safe_path, db,
    )
    filename_encoded = quote(filename, safe="")
    return Response(
        content=raw_bytes,
        media_type=mime_type,
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{filename_encoded}",
            "Content-Length": str(len(raw_bytes)),
        },
    )


@router.get("/shared-files/download")
async def download_shared_file(
    session_id: str = Query(..., alias="session_id"),
    file_id: str = Query(..., alias="file_id"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Download a blackboard shared file surfaced as a workbench artifact.

    产物事件里的共享文件 URL 指向这里：按会话鉴权后校验文件归属本会话的 workspace，
    再从对象存储取字节流。相比预签名 URL，产物回放不受签名过期影响。
    """
    from app.models.blackboard_file import BlackboardFile
    from app.services import storage_service

    session = await workbench_service.get_workbench_session_unscoped(db, session_id)
    if session is None:
        raise NotFoundError("会话不存在", "errors.workbench.session_not_found")
    await workbench_service.ensure_session_accessible(db, current_user, session)
    result = await db.execute(
        select(BlackboardFile).where(
            BlackboardFile.id == file_id,
            BlackboardFile.workspace_id == session.workspace_id,
            BlackboardFile.is_directory.is_(False),
            BlackboardFile.deleted_at.is_(None),
        )
    )
    f = result.scalar_one_or_none()
    if f is None or not f.storage_key:
        raise NotFoundError("文件不存在", "errors.file.not_found")
    raw_bytes = await storage_service.download_file(f.storage_key)
    filename_encoded = quote(f.name, safe="")
    return Response(
        content=raw_bytes,
        media_type=f.content_type or "application/octet-stream",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{filename_encoded}",
            "Content-Length": str(len(raw_bytes)),
        },
    )


# ── Available Resources ──────────────────────────────────


@router.get("/available-skills", response_model=ApiResponse[list[dict]])
async def list_available_skills(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """List skills available for the workbench."""
    from app.models.skill import Skill

    result = await db.execute(
        select(Skill).where(
            Skill.deleted_at.is_(None),
            Skill.visibility.in_(["public", "org_private"]),
        ).order_by(Skill.install_count.desc())
    )
    skills = result.scalars().all()
    return ApiResponse(data=[
        {
            "slug": g.slug,
            "name": g.name,
            "description": g.description,
            "category": g.category,
        }
        for g in skills
    ])


@router.get("/mcp-servers", response_model=ApiResponse[list[dict]])
async def list_mcp_catalog(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """平台在用的 MCP 连接清单（智能体市场的「MCP 连接」栏）。

    MCP 没有全局目录：它只以 ``instance_mcp_servers`` 按智能体存在，外部 registry
    （SKILL_REGISTRIES）那套协议也只认技能。所以这里把各智能体已配置的 MCP 聚合起来
    —— 同名同传输同目标的算一条，附上装了它的员工，让人看得到「平台上有哪些连接、
    谁在用」，而不是凭空造一份目录。

    可见性跟 AI 员工列表同一条口子：看不到那个实例，就看不到它的 MCP。
    """
    from app.models.base import not_deleted
    from app.models.instance import Instance
    from app.models.instance_mcp_server import InstanceMcpServer
    from app.services import instance_member_service

    query = (
        select(InstanceMcpServer, Instance)
        .join(Instance, Instance.id == InstanceMcpServer.instance_id)
        .where(not_deleted(InstanceMcpServer), not_deleted(Instance))
        .order_by(InstanceMcpServer.name)
    )
    query = instance_member_service.apply_accessible_filter(
        query, current_user.id, db
    )

    rows = (await db.execute(query)).all()

    # 同一个 MCP 被多位员工装上时合成一条：名字 + 传输方式 + 目标（stdio 看命令、
    # http/sse 看 URL）一致就认为是同一个连接。
    merged: dict[tuple[str, str, str], dict] = {}
    for mcp, inst in rows:
        target = (mcp.url or mcp.command or "").strip()
        key = (mcp.name, mcp.transport, target)
        entry = merged.get(key)
        if entry is None:
            entry = {
                "name": mcp.name,
                "transport": mcp.transport,
                "target": target,
                "active_count": 0,
                "instances": [],
            }
            merged[key] = entry
        if mcp.is_active:
            entry["active_count"] += 1
        entry["instances"].append({
            "id": inst.id,
            "name": inst.agent_display_name or inst.name,
            "is_active": mcp.is_active,
        })

    items = sorted(
        merged.values(),
        key=lambda e: (-len(e["instances"]), e["name"]),
    )
    return ApiResponse(data=items)


@router.get("/available-knowledge-bases", response_model=ApiResponse[list[dict]])
async def list_available_kbs(
    db: AsyncSession = Depends(get_db),
    scope=Depends(get_project_scope),
):
    """List knowledge bases visible in the current project scope."""
    from app.services.knowledge import permissions as kb_permissions

    current_user = scope.user

    # list_visible_kb_ids returns None for admins (meaning "all visible");
    # an empty list means the user genuinely sees nothing.
    kb_ids = await kb_permissions.list_visible_kb_ids(db, current_user)
    if kb_ids is not None and not kb_ids:
        return ApiResponse(data=[])

    from app.models.knowledge import KnowledgeBase

    query = select(KnowledgeBase).where(
        KnowledgeBase.deleted_at.is_(None),
    )
    if scope.project is not None:
        from app.services.project_scope import kb_scope_clause
        query = query.where(kb_scope_clause(scope.project))
    if kb_ids is not None:
        query = query.where(KnowledgeBase.id.in_(kb_ids))

    result = await db.execute(query)
    kbs = result.scalars().all()
    return ApiResponse(data=[
        {
            "id": kb.id,
            "name": kb.name,
            "description": kb.description,
        }
        for kb in kbs
    ])


@router.get("/instances/{instance_id}/config", response_model=ApiResponse[dict])
async def get_instance_config(
    instance_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Preview an AI employee's currently-installed skills, linked knowledge
    bases and default model.

    Lets the workbench toolbar reflect the bound employee's latest config for a
    pending (not-yet-persisted) session, before any session row exists. The
    returned values match what `create_workbench_session` would inherit.
    """
    from app.models.instance import Instance

    inst = await db.get(Instance, instance_id)
    if inst is None or inst.deleted_at is not None:
        return ApiResponse(error_code=40430, message="实例不存在")
    await _ensure_instance_conversable(db, current_user, instance_id)

    config = await workbench_service.get_instance_config(db, instance_id)
    return ApiResponse(data=config)


@router.get("/available-models", response_model=ApiResponse[list[dict]])
async def list_available_models(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """List available LLM models for the workbench toolbar.

    Returns only system-level models (OrgModelProvider.allowed_models) — the
    ones configured in the admin "Models" page. Instance-level custom models
    are loaded separately via ``fetchInstanceModels`` so they don't pollute
    the selector for instances without their own provider configs (e.g. the
    general assistant).

    The system default model (SystemLlmKey.is_default / default_model) is
    flagged with ``is_default`` and sorted first, so the composer can preselect
    it when the session has no explicit model.
    """
    from app.models.org_llm_key import SystemLlmKey

    models: list[dict] = []
    seen: set[str] = set()

    # System-level models (shared across the whole system).
    sys_result = await db.execute(
        select(SystemLlmKey).where(
            SystemLlmKey.deleted_at.is_(None),
        )
    )
    default_key: tuple[str, str] | None = None
    for p in sys_result.scalars().all():
        if p.is_default and p.default_model:
            default_key = (p.provider, p.default_model)
            # 白名单可能没收录默认模型（管理员留空 = 不限制），这里补进列表。
            if p.default_model not in seen:
                seen.add(p.default_model)
                models.append({"provider": p.provider, "model": p.default_model})
        for model_name in (p.allowed_models or []):
            if model_name and model_name not in seen:
                seen.add(model_name)
                models.append({"provider": p.provider, "model": model_name})

    for m in models:
        m["is_default"] = default_key is not None and (m["provider"], m["model"]) == default_key
    # 默认项置顶：前端下拉在会话未指定模型时取首项。
    models.sort(key=lambda m: 0 if m["is_default"] else 1)

    return ApiResponse(data=models)


# ── Run control & replay ────────────────────────────────


def _background_tasks_payload(payload: dict) -> list[dict] | None:
    """收尾帧里的后台任务快照，转成事件 schema 认的形状。

    翻译逻辑与 ``tunnel_stream_consumer.parse_background_tasks`` 同源，这里薄薄包
    一层是因为本文件的流消费还没收口到那个模块（它夹着 ``yield`` 往 SSE 吐）。
    """
    from app.services.tunnel_stream_consumer import parse_background_tasks

    tasks = parse_background_tasks(payload)
    return None if tasks is None else [task.as_dict() for task in tasks]


async def _load_run_for_user(db: AsyncSession, run_id: str, user: User):
    from app.models.agent_run import AgentRun

    result = await db.execute(
        select(AgentRun).where(
            AgentRun.id == run_id,
            AgentRun.user_id == user.id,
            AgentRun.deleted_at.is_(None),
        )
    )
    run = result.scalar_one_or_none()
    if run is None:
        raise NotFoundError("Run 不存在", "errors.workbench.run_not_found")
    return run


@router.get("/sessions/{session_id}/runs", response_model=ApiResponse[dict])
async def list_session_runs(
    session_id: str,
    limit: int = Query(5, ge=1, le=50),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """列出这条会话最近的 run（元数据，不含事件）。

    工作台靠它发现**自己没有发起过**的 run：引擎的后台任务跑完后会自己开一轮做
    汇报（``trigger=background_report``），那一轮没有对应的 ``/chat`` 请求，前端
    那条按轮建立的 SSE 早就断了，只能主动来问一次。拿到 id 之后走既有的
    ``/runs/{id}/events?since=`` 取内容。

    只在会话确实有后台任务在跑时才会被调用，见前端 useAgentStatusPolling。
    """
    from app.models.agent_run import AgentRun

    session = await workbench_service.get_workbench_session_unscoped(db, session_id)
    if session is None:
        return ApiResponse(error_code=40430, message="会话不存在")
    await workbench_service.ensure_session_accessible(db, current_user, session)

    result = await db.execute(
        select(AgentRun)
        .where(AgentRun.session_id == session_id, AgentRun.deleted_at.is_(None))
        .order_by(AgentRun.started_at.desc())
        .limit(limit)
    )
    runs = result.scalars().all()
    return ApiResponse(data={"runs": [
        {
            "id": run.id,
            "status": run.status,
            # 存量 run 没有这一列，按当时唯一的语义回落。
            "trigger": run.trigger or "user",
            "started_at": run.started_at.isoformat() if run.started_at else None,
            "finished_at": run.finished_at.isoformat() if run.finished_at else None,
            "last_event_id": run.last_event_id,
        }
        for run in runs
    ]})


@router.get("/runs/{run_id}", response_model=ApiResponse[dict])
async def get_run(
    run_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Get an agent run's metadata (status, usage, timestamps)."""
    run = await _load_run_for_user(db, run_id, current_user)
    return ApiResponse(data={
        "id": run.id,
        "session_id": run.session_id,
        "status": run.status,
        # 存量 run 没有这个值，按当时唯一的语义（答完了）回落。
        "stop_reason": run.stop_reason or ("end_turn" if run.status == "completed" else None),
        "model": run.model,
        "goal": run.goal,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "last_event_id": run.last_event_id,
        "usage": {
            "input_tokens": run.usage_input_tokens,
            "output_tokens": run.usage_output_tokens,
            "cached_tokens": run.usage_cached_tokens,
        },
    })


@router.get("/runs/{run_id}/events", response_model=ApiResponse[dict])
async def list_run_events(
    run_id: str,
    since: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Replay agent run events with event_id > since, ordered ascending."""
    from app.models.agent_run_event import AgentRunEvent

    await _load_run_for_user(db, run_id, current_user)
    result = await db.execute(
        select(AgentRunEvent).where(
            AgentRunEvent.run_id == run_id,
            AgentRunEvent.event_id > since,
        ).order_by(AgentRunEvent.event_id)
    )
    rows = result.scalars().all()
    return ApiResponse(data={
        "events": [r.payload for r in rows],
        "last_event_id": rows[-1].event_id if rows else since,
    })


@router.post("/runs/{run_id}/abort", response_model=ApiResponse[dict])
async def abort_run(
    run_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Abort an in-flight agent run (cancel signal + DB status)."""
    from app.services.agent_event_emitter import AgentEventEmitter
    from app.services.agent_run_registry import agent_run_registry
    from app.services.tunnel import tunnel_adapter

    run = await _load_run_for_user(db, run_id, current_user)
    if run.status not in {"running", "paused", "planning", "pending"}:
        raise BadRequestError("Run 不在可中断状态", "errors.workbench.run_not_abortable")
    signalled = agent_run_registry.signal_cancel(run_id)
    # Forward a CHAT_CANCEL over the tunnel so the upstream OpenClaw agent run is
    # actually stopped (aborts the channel->gateway fetch), not just the local
    # SSE forwarding. The binding is set when the chat request was dispatched.
    binding = agent_run_registry.get_request(run_id)
    if binding is not None:
        instance_id, request_id = binding
        try:
            await tunnel_adapter.send_chat_cancel(instance_id, request_id)
        except Exception as e:  # best-effort; cancel_event still stops forwarding
            logger.warning(
                "send_chat_cancel failed: run_id=%s instance_id=%s err=%s",
                run_id, instance_id, e,
            )
    if not signalled:
        # No live stream is registered for this run in this process (e.g. the
        # run outlived a backend restart), so nothing will ever observe the
        # cancel event and finalize the run. Finalize it here directly, or it
        # stays "running" forever with no way out via the API.
        async with async_session_factory() as emit_db:
            emitter = await AgentEventEmitter.for_existing_run(emit_db, run)
            await emitter.run_aborted()
    logger.info("workbench run abort requested: run_id=%s user_id=%s", run_id, current_user.id)
    return ApiResponse(data={"aborted": True})


@router.post("/runs/{run_id}/approvals/{request_id}", response_model=ApiResponse[dict])
async def decide_approval(
    run_id: str,
    request_id: str,
    body: ApprovalDecisionRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Approve or deny a guarded tool call the engine is blocked on.

    The decision goes straight to the engine's approval service over the
    tunnel — routing it as a chat command would queue behind the very request
    it must unblock. The resulting approval.resolved event comes back through
    the run's own stream, so it is not emitted here.
    """
    from app.services.agent_run_registry import agent_run_registry
    from app.services.tunnel import tunnel_adapter

    decision = body.decision.lower()
    if decision not in {"approve", "deny"}:
        raise BadRequestError("审批结论无效", "errors.workbench.approval_decision_invalid")
    scope = (body.scope or "").lower() if decision == "approve" else None
    if scope and scope not in {"exact", "similar"}:
        raise BadRequestError("审批范围无效", "errors.workbench.approval_scope_invalid")
    # 作答只在放行时有意义：拒绝就是不执行这次工具调用，没有答案可交。
    answers = body.answers if decision == "approve" else None
    if answers is not None:
        if len(answers) > APPROVAL_ANSWERS_MAX_ITEMS or any(
            len(answer) > APPROVAL_ANSWER_MAX_CHARS for answer in answers.values()
        ):
            raise BadRequestError("审批作答超出长度限制", "errors.workbench.approval_answers_too_large")
        answers = {q: a for q, a in answers.items() if q.strip() and a.strip()} or None

    await _load_run_for_user(db, run_id, current_user)
    binding = agent_run_registry.get_request(run_id)
    if binding is None:
        raise BadRequestError("Run 已结束，无法审批", "errors.workbench.approval_run_inactive")
    instance_id, _ = binding
    sent = await tunnel_adapter.send_approval_decision(
        instance_id, request_id, decision, scope, answers,
    )
    if not sent:
        raise BadRequestError("AI 员工未连接，审批未送达", "errors.workbench.approval_not_delivered")
    logger.info(
        "workbench approval decided: run_id=%s request_id=%s decision=%s scope=%s user_id=%s",
        run_id, request_id, decision, scope or "-", current_user.id,
    )
    return ApiResponse(data={"decided": True})


@router.post("/runs/{run_id}/pause", response_model=ApiResponse[dict])
async def pause_run(
    run_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Pause an in-flight agent run."""
    from app.models.agent_run import AgentRun
    from app.services.agent_event_emitter import AgentEventEmitter
    from app.services.agent_run_registry import agent_run_registry

    run = await _load_run_for_user(db, run_id, current_user)
    if run.status != "running":
        raise BadRequestError("Run 不在可暂停状态", "errors.workbench.run_not_pausable")

    async with async_session_factory() as emit_db:
        emitter = await AgentEventEmitter.for_existing_run(emit_db, run)
        await emitter.run_paused(reason="user")
        await emit_db.execute(
            update(AgentRun).where(AgentRun.id == run_id).values(status="paused")
        )
        await emit_db.commit()

    agent_run_registry.signal_pause(run_id)
    logger.info("workbench run paused: run_id=%s user_id=%s", run_id, current_user.id)
    return ApiResponse(data={"paused": True})


@router.post("/runs/{run_id}/resume", response_model=ApiResponse[dict])
async def resume_run(
    run_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Resume a paused agent run."""
    from app.models.agent_run import AgentRun
    from app.services.agent_event_emitter import AgentEventEmitter
    from app.services.agent_run_registry import agent_run_registry

    run = await _load_run_for_user(db, run_id, current_user)
    if run.status != "paused":
        raise BadRequestError("Run 不在可恢复状态", "errors.workbench.run_not_resumable")

    async with async_session_factory() as emit_db:
        emitter = await AgentEventEmitter.for_existing_run(emit_db, run)
        await emitter.run_resumed()
        await emit_db.execute(
            update(AgentRun).where(AgentRun.id == run_id).values(status="running")
        )
        await emit_db.commit()

    agent_run_registry.signal_resume(run_id)
    logger.info("workbench run resumed: run_id=%s user_id=%s", run_id, current_user.id)
    return ApiResponse(data={"resumed": True})
