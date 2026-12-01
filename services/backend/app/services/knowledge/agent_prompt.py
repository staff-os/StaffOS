"""AI员工的知识库 system prompt 段落。

agent 若不知道自己关联了哪些知识库，就会跳过 staffos_knowledge 工具直接
上公网搜索。所有会给 agent 拼 system prompt 的入口（工作台单聊、办公室单聊 /
群聊广播、协作服务、隧道协作）都从这里取同一份清单与同一套检索规则，避免各
入口文案漂移。

数据源与 services/knowledge/permissions.py 的 agent 分支同源：只列 AI员工
**显式关联**的 KB，不继承创建者的可见性，因此不会提示它实际检索不到的库。
"""

from __future__ import annotations

from typing import Any

# 单次注入的 KB 条目上限；超出部分让 agent 用 list_kbs 自行查全。
_MAX_LISTED_KBS = 20

# 单条 KB 描述在 prompt 中的截断长度。
_MAX_DESC_CHARS = 80


async def fetch_agent_kbs(db: Any, instance_id: str) -> list[dict]:
    """返回该 AI员工显式关联的知识库（含文档数），按文档数倒序。"""
    from sqlalchemy import func, select

    from app.models.base import not_deleted
    from app.models.knowledge import (
        KnowledgeBase,
        KnowledgeBaseAgent,
        KnowledgeDocument,
    )

    rows = await db.execute(
        select(
            KnowledgeBase.id,
            KnowledgeBase.name,
            KnowledgeBase.description,
        ).join(
            KnowledgeBaseAgent,
            KnowledgeBaseAgent.kb_id == KnowledgeBase.id,
        ).where(
            KnowledgeBaseAgent.instance_id == instance_id,
            not_deleted(KnowledgeBase),
            not_deleted(KnowledgeBaseAgent),
        )
    )

    seen: dict[str, dict] = {}
    for kb_id, name, desc in rows.all():
        seen[kb_id] = {"id": kb_id, "name": name, "description": desc or ""}

    if not seen:
        return []

    counts = await db.execute(
        select(
            KnowledgeDocument.kb_id,
            func.count(KnowledgeDocument.id),
        ).where(
            KnowledgeDocument.kb_id.in_(list(seen.keys())),
            not_deleted(KnowledgeDocument),
        ).group_by(KnowledgeDocument.kb_id)
    )
    for kb_id, n in counts.all():
        if kb_id in seen:
            seen[kb_id]["document_count"] = int(n)

    out = []
    for v in seen.values():
        v.setdefault("document_count", 0)
        out.append(v)
    # 按 doc_count 倒序，便于 agent 先看到内容多的 KB
    out.sort(key=lambda x: (-x["document_count"], x["name"]))
    return out


def render_kb_section(kbs: list[dict] | None) -> str:
    """把 KB 清单渲染成 system prompt 段落；无关联返回空串。

    空串是有意为之：没关联任何库时提"知识库"只会让 agent 去调一个必然返回空的
    工具，反而拖慢回答。
    """
    if not kbs:
        return ""

    lines = []
    for kb in kbs[:_MAX_LISTED_KBS]:
        kb_id = kb.get("id", "")
        name = kb.get("name", "")
        desc = (kb.get("description") or "").strip().replace("\n", " ")
        if len(desc) > _MAX_DESC_CHARS:
            desc = desc[:_MAX_DESC_CHARS - 3] + "…"
        line = f"- id={kb_id} name=\"{name}\" docs={kb.get('document_count', 0)}"
        if desc:
            line += f" — {desc}"
        lines.append(line)

    extra = ""
    if len(kbs) > _MAX_LISTED_KBS:
        extra = (
            f"\n（仅显示前 {_MAX_LISTED_KBS} 个，共 {len(kbs)} 个；"
            "用 staffos_knowledge action=list_kbs 查完整列表）"
        )

    return (
        "\n你可以检索以下企业知识库（这是管理员为你配置的专属检索范围）：\n"
        + "\n".join(lines)
        + extra
        + "\n\n检索规则：\n"
        "- 用户提问涉及公司流程、制度、产品、客户、项目、内部数据等任何组织专有内容时，"
        "必须先调用 `staffos_knowledge`（action=search，kb_id 取自上面的清单）检索，"
        "再据检索结果回答\n"
        "- 只有当知识库检索确实没有相关结果时，才可使用公网搜索，"
        "并在回答中说明「知识库中未找到相关内容」\n"
        "- 不要凭训练知识猜测公司内部信息\n"
    )


async def build_kb_prompt_section(db: Any, instance_id: str) -> str:
    """取该 AI员工的 KB 清单并渲染成 prompt 段落；无关联返回空串。"""
    return render_kb_section(await fetch_agent_kbs(db, instance_id))
