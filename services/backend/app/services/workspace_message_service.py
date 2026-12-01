"""WorkspaceMessage service — record and retrieve group chat messages."""

import logging
from datetime import datetime

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.workspace_message import WorkspaceMessage
from app.services.agent_output_sanitizer import strip_think_blocks
from app.services.knowledge.agent_prompt import render_kb_section

logger = logging.getLogger(__name__)

NO_REPLY_TOKEN = "NO_REPLY"
_NO_REPLY_VARIANTS = frozenset({"no_reply", "no reply", "noreply"})
DEFAULT_COLLABORATION_DEPTH = 3
ABSOLUTE_MAX_COLLABORATION_DEPTH = 20


# 模型生成的消息类型。两种都要剥 <think> 块：调度链路早期用 assistant 落库过
# 委派回复，历史消息回放时同样不该把思考文本当正文展示。
_MODEL_SENDER_TYPES = frozenset({"agent", "assistant"})


def visible_agent_content(sender_type: str, content: str) -> str:
    if sender_type in _MODEL_SENDER_TYPES:
        return strip_think_blocks(content)
    return content


def visible_message_content(message: WorkspaceMessage) -> str:
    return visible_agent_content(message.sender_type, message.content)


async def get_collaboration_depth_limit(db: AsyncSession, workspace_id: str) -> int:
    """返回协作深度限制（全局固定值）。"""
    return DEFAULT_COLLABORATION_DEPTH


async def record_message(
    db: AsyncSession,
    *,
    workspace_id: str,
    sender_type: str,
    sender_id: str,
    sender_name: str,
    content: str,
    message_type: str = "chat",
    target_instance_id: str | None = None,
    depth: int = 0,
    attachments: list[dict] | None = None,
    conversation_id: str | None = None,
    run_id: str | None = None,
) -> WorkspaceMessage:
    visible_content = visible_agent_content(sender_type, content)

    msg = WorkspaceMessage(
        workspace_id=workspace_id,
        sender_type=sender_type,
        sender_id=sender_id,
        sender_name=sender_name,
        content=visible_content,
        message_type=message_type,
        target_instance_id=target_instance_id,
        depth=depth,
        attachments=attachments,
        conversation_id=conversation_id,
        run_id=run_id,
    )
    db.add(msg)

    if conversation_id:
        from app.models.conversation import Conversation

        result = await db.execute(
            select(Conversation).where(Conversation.id == conversation_id).limit(1)
        )
        conv = result.scalar_one_or_none()
        # 正文为空的消息（run 收尾时只为挂住 run_id 而落的占位）不刷新会话预览，
        # 否则会话列表会被一条空串顶掉上一条真实回复。
        if conv and visible_content:
            conv.last_message_at = func.now()
            conv.last_message_preview = visible_content[:100]

    await db.commit()
    await db.refresh(msg)
    return msg


async def get_recent_messages(
    db: AsyncSession,
    workspace_id: str,
    limit: int = 50,
    conversation_id: str | None = None,
    include_unscoped: bool = False,
) -> list[WorkspaceMessage]:
    stmt = (
        select(WorkspaceMessage)
        .where(
            WorkspaceMessage.workspace_id == workspace_id,
            WorkspaceMessage.deleted_at.is_(None),
        )
    )
    if conversation_id and include_unscoped:
        stmt = stmt.where(
            or_(
                WorkspaceMessage.conversation_id == conversation_id,
                WorkspaceMessage.conversation_id.is_(None),
            )
        )
    elif conversation_id:
        stmt = stmt.where(WorkspaceMessage.conversation_id == conversation_id)
    result = await db.execute(
        stmt.order_by(WorkspaceMessage.created_at.desc()).limit(limit)
    )
    messages = list(result.scalars().all())
    messages.reverse()
    return messages


async def search_messages(
    db: AsyncSession,
    workspace_id: str,
    *,
    q: str | None = None,
    from_at: datetime | None = None,
    to_at: datetime | None = None,
    limit: int = 200,
) -> list[WorkspaceMessage]:
    stmt = (
        select(WorkspaceMessage)
        .where(
            WorkspaceMessage.workspace_id == workspace_id,
            WorkspaceMessage.deleted_at.is_(None),
        )
    )

    keyword = (q or "").strip()
    if keyword:
        pattern = f"%{keyword}%"
        stmt = stmt.where(
            or_(
                WorkspaceMessage.content.ilike(pattern),
                WorkspaceMessage.sender_name.ilike(pattern),
            )
        )

    if from_at:
        stmt = stmt.where(WorkspaceMessage.created_at >= from_at)
    if to_at:
        stmt = stmt.where(WorkspaceMessage.created_at <= to_at)

    result = await db.execute(
        stmt.order_by(WorkspaceMessage.created_at.desc()).limit(limit)
    )
    messages = list(result.scalars().all())
    messages.reverse()
    return messages


async def get_collaboration_timeline(
    db: AsyncSession,
    workspace_id: str,
    limit: int = 100,
    since: datetime | None = None,
) -> list[WorkspaceMessage]:
    q = (
        select(WorkspaceMessage)
        .where(
            WorkspaceMessage.workspace_id == workspace_id,
            WorkspaceMessage.message_type == "collaboration",
            WorkspaceMessage.deleted_at.is_(None),
        )
    )
    if since:
        q = q.where(WorkspaceMessage.created_at > since)
    result = await db.execute(q.order_by(WorkspaceMessage.created_at.desc()).limit(limit))
    messages = list(result.scalars().all())
    messages.reverse()
    return messages


async def get_agent_collaboration_messages(
    db: AsyncSession,
    workspace_id: str,
    instance_id: str,
    limit: int = 50,
) -> list[WorkspaceMessage]:
    result = await db.execute(
        select(WorkspaceMessage)
        .where(
            WorkspaceMessage.workspace_id == workspace_id,
            WorkspaceMessage.message_type == "collaboration",
            WorkspaceMessage.deleted_at.is_(None),
            or_(
                WorkspaceMessage.sender_id == instance_id,
                WorkspaceMessage.target_instance_id == instance_id,
            ),
        )
        .order_by(WorkspaceMessage.created_at.desc())
        .limit(limit)
    )
    messages = list(result.scalars().all())
    messages.reverse()
    return messages


async def clear_workspace_messages(
    db: AsyncSession,
    workspace_id: str,
) -> int:
    result = await db.execute(
        update(WorkspaceMessage)
        .where(
            WorkspaceMessage.workspace_id == workspace_id,
            WorkspaceMessage.deleted_at.is_(None),
        )
        .values(deleted_at=func.now())
    )
    await db.commit()
    return result.rowcount or 0


def build_context_prompt(
    workspace_name: str,
    agent_display_name: str,
    current_instance_id: str,
    members: list[dict],
    recent_messages: list[WorkspaceMessage],
    workspace_id: str = "",
    *,
    reachable_names: list[str] | None = None,
    available_kbs: list[dict] | None = None,
    is_coordinator: bool = False,
    memory_context: str = "",
) -> str:
    """Build the system prompt context injected into each Agent call.

    available_kbs (M2 KB 自动召回)：注入该 AI员工已显式关联的企业知识库清单
    （与后端权限裁决同源，未关联的库不可检索），agent 看到后会主动调
    staffos_knowledge 工具检索。清单与检索规则的渲染统一在
    services/knowledge/agent_prompt.render_kb_section，与工作台单聊同源。

    memory_context: 从过往对话中自动提取的长期记忆文本，注入到系统提示词中
    让 agent 在回复时自然融入记忆内容。为空时不注入。
    """
    if reachable_names is not None:
        reachable_set = set(reachable_names)
        members = [m for m in members if m['name'] in reachable_set or m.get('type') == 'User']
        reachable_section = "" if reachable_names else "\n你当前无法联系任何成员。\n"
    else:
        reachable_section = ""

    members_text = "\n".join(
        f"- [{m['type']}] {m['name']}" for m in members
    )

    all_messages = recent_messages

    if all_messages:
        msg_lines = []
        for m in all_messages[-30:]:
            ts = m.created_at.strftime("%H:%M") if isinstance(m.created_at, datetime) else ""
            content = visible_message_content(m)
            line = f"[{ts} {m.sender_name}]: {content}"
            if m.attachments:
                # citation 条目是引用来源展示元数据，不是文件附件，不进上下文。
                file_atts = [
                    att for att in m.attachments if att.get("type") != "citation"
                ]
                for idx, att in enumerate(file_atts, 1):
                    size = att.get("size", 0)
                    if size >= 1024 * 1024:
                        size_str = f"{size / (1024 * 1024):.1f}MB"
                    elif size >= 1024:
                        size_str = f"{size / 1024:.0f}KB"
                    else:
                        size_str = f"{size}B"
                    fid = att.get("id", "")
                    line += f"\n  [附件{idx}: {att.get('name', '?')} ({size_str}), file_id: {fid}]"
            msg_lines.append(line)
        messages_text = "\n".join(msg_lines)
    else:
        messages_text = "(no recent messages)"

    kbs_section = render_kb_section(available_kbs)

    coordinator_section = ""
    if is_coordinator:
        coordinator_section = (
            "\n你是本办公室的团队负责人(TL)。当群里现有成员都无法胜任某个任务时，"
            "你可以用 `staffos_recruit` 工具 action=discover_agents 查询组织内其他 AI 员工"
            "（按 keyword 检索能力），若有合适人选，用 action=add_member 直接把对方拉进本办公室，"
            "随后在回复中 @对方 把任务交给他。不要凭空臆造成员，先 discover 再 add。\n"
        )

    memory_section = ""
    if memory_context:
        memory_section = f"""
你的长期记忆（从过往对话中自动提取，用于指导你的回复）:

{memory_context}

---
请基于以上记忆自然地融入回复，不要机械地复述记忆内容。
"""

    return f"""你是工作区"{workspace_name}"中的 AI 员工"{agent_display_name}"。

办公室成员:
{members_text}
{reachable_section}{kbs_section}{memory_section}
近期对话:
{messages_text}

---
你可以直接回复参与讨论。如果当前话题与你无关或你没有要补充的，回复 NO_REPLY 即可。
当你回复或联系其他成员（AI 员工或人类）时，在回复中直接 @{{name}} 即可（如"@test-2 你好"），系统会自动转发。收到其他成员的消息后回复时，也请 @提及对方，这样系统才能正确路由你的回复。不要用 send 命令。
办公室设有中央黑板，通过 staffos_blackboard 工具读写黑板内容，不要 @提及黑板。
如需回顾更早的对话记录，使用 staffos_chat_history 工具搜索历史消息。
如需检索企业内部知识（运行手册、政策、FAQ 等），使用 staffos_knowledge 工具。
{coordinator_section}
重要输出规则：
- 只输出最终回复内容，禁止输出内部思考过程、推理步骤或行动计划
- 禁止出现 "Let me..." "I need to..." "First I will..." 等自述式推理文本
- 调用工具时直接调用，不要在回复中描述你正在做什么或打算做什么
- 始终使用中文回复
"""


def is_no_reply(text: str) -> bool:
    """Check if text is a silent-skip response that should not be shown to users.

    Matches exact tokens ("NO_REPLY", "no reply", "noreply") and responses where
    the agent prepends filler text before the token (e.g. "这不是给我的\\nNO_REPLY").
    Bare "no" is intentionally excluded to avoid swallowing legitimate short replies.
    """
    cleaned = strip_think_blocks(text)
    normalized = cleaned.strip().lower()
    if normalized in _NO_REPLY_VARIANTS:
        return True
    lines = [ln.strip().lower() for ln in cleaned.strip().splitlines() if ln.strip()]
    if lines and lines[-1] in _NO_REPLY_VARIANTS:
        return True
    return False
