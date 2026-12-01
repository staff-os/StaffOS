"""AI 员工能力画像的生成与维护。

画像输入 = 人设（显示名 / 一句话标签 / 描述）+ 已装技能（名称 + 简介 + 标签）
+ 显式关联的知识库 + 已启用的 MCP Server。这些输入拼成一段文本，算 SHA-256
指纹存进 ``source_hash``：指纹未变则跳过重算，避免每次分诊都打一遍 LLM。

写入时机：
- ``mark_stale``：装/卸技能、改人设等热路径只打标记，不做 LLM/embedding 调用
- ``refresh_profile``：真正重算，由分诊链路（``ensure_profiles``）或管理端批量
  回填接口触发

embedding 固定用平台内置本地模型（``model=None``）。能力画像是平台内部检索，
不需要与知识库共用组织配置的模型；本地模型维度稳定、零配置，组织换模型也不会
让历史向量失效。
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent_capability_profile import AgentCapabilityProfile
from app.models.base import not_deleted
from app.models.instance import Instance
from app.models.instance_mcp_server import InstanceMcpServer
from app.models.skill import InstanceSkill, InstanceSkillStatus, Skill
from app.services import llm_internal
from app.services.knowledge import embedding
from app.services.knowledge.agent_prompt import fetch_agent_kbs

logger = logging.getLogger(__name__)

# 关键词上限：再多对匹配没有增量，只会拉长 prompt
_MAX_KEYWORDS = 24
# 画像输入文本上限，超出截断（embedding 与 LLM 都有输入长度成本）
_MAX_SOURCE_CHARS = 4000
# 自述文本上限
_MAX_SUMMARY_CHARS = 400
# 单次 LLM 生成的超时：补画像卡在分诊之前，算交互链路，宁可降级也不能久等
_LLM_TIMEOUT_S = llm_internal.INTERACTIVE_TIMEOUT_S
# ensure_profiles 的整体预算：超时的实例本轮用已有（可能过期的）画像或纯关键词。
# 用 max 兜住「预算 > 单次」这个关系：反过来的话单次那一档永远轮不到，预算会先
# 掐断，慢模型下一个画像也补不出来。
_ENSURE_BUDGET_S = max(llm_internal.DEFAULT_TIMEOUT_S, _LLM_TIMEOUT_S * 2)

_SUMMARY_SYSTEM_PROMPT = (
    "你是一个能力标注助手。下面给出一位 AI 员工的人设、已安装技能、关联知识库和"
    "外部工具清单。请概括这位员工「能解决什么问题」，输出严格 JSON："
    '{"summary": "150 字以内的第三人称能力自述，只写实际具备的能力，不要臆造",'
    ' "keywords": ["能力关键词", "..."]}。'
    "keywords 取 5-15 个，用于检索匹配，应包含领域名词、任务动词、工具名；"
    "不要 emoji，不要输出 JSON 以外的任何内容。"
)


def _clean_line(text: str | None, limit: int = 200) -> str:
    """压成单行并截断，便于拼进画像文本与 prompt。"""
    s = (text or "").strip().replace("\n", " ")
    return s[:limit]


def _parse_tags(raw: str | None) -> list[str]:
    """Skill.tags 是以 Text 存的 JSON 数组，容忍脏数据。"""
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(parsed, list):
        return []
    return [str(t).strip() for t in parsed if str(t).strip()]


def _dedup(values: list[str], limit: int) -> list[str]:
    """按不区分大小写去重，保留首次出现的原始写法。"""
    seen: set[str] = set()
    out: list[str] = []
    for v in values:
        key = v.lower()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(v)
        if len(out) >= limit:
            break
    return out


class ProfileSource:
    """画像的原始输入：拼好的文本 + 兜底关键词。"""

    __slots__ = ("keywords", "text")

    def __init__(self, text: str, keywords: list[str]):
        self.text = text
        self.keywords = keywords


async def build_profile_text(db: AsyncSession, instance: Instance) -> ProfileSource:
    """聚合一个 AI 员工的全部能力输入。"""
    name = instance.agent_display_name or instance.name
    lines = [f"名称：{name}"]
    if instance.agent_label:
        lines.append(f"定位：{_clean_line(instance.agent_label)}")
    if instance.agent_description:
        lines.append(f"简介：{_clean_line(instance.agent_description, 600)}")

    keywords: list[str] = []
    if instance.agent_label:
        keywords.append(_clean_line(instance.agent_label, 40))

    skill_rows = (await db.execute(
        select(Skill.name, Skill.short_description, Skill.category, Skill.tags)
        .join(InstanceSkill, InstanceSkill.skill_id == Skill.id)
        .where(
            InstanceSkill.instance_id == instance.id,
            InstanceSkill.status == InstanceSkillStatus.installed,
            not_deleted(InstanceSkill),
            not_deleted(Skill),
        )
    )).all()
    if skill_rows:
        skills = []
        for skill_name, short_desc, category, tags in skill_rows:
            desc = _clean_line(short_desc, 120)
            skills.append(f"{skill_name}（{desc}）" if desc else str(skill_name))
            keywords.append(str(skill_name))
            if category:
                keywords.append(str(category))
            keywords.extend(_parse_tags(tags))
        lines.append("技能：" + "；".join(skills))

    kbs = await fetch_agent_kbs(db, instance.id)
    if kbs:
        lines.append("知识库：" + "、".join(kb["name"] for kb in kbs))
        keywords.extend(kb["name"] for kb in kbs)

    mcp_names = (await db.execute(
        select(InstanceMcpServer.name).where(
            InstanceMcpServer.instance_id == instance.id,
            InstanceMcpServer.is_active.is_(True),
            not_deleted(InstanceMcpServer),
        )
    )).scalars().all()
    if mcp_names:
        lines.append("外部工具：" + "、".join(str(n) for n in mcp_names))
        keywords.extend(str(n) for n in mcp_names)

    return ProfileSource(
        text="\n".join(lines)[:_MAX_SOURCE_CHARS],
        keywords=_dedup(keywords, _MAX_KEYWORDS),
    )


def _compute_source_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _template_summary(source: ProfileSource) -> str:
    """LLM 不可用时的降级自述：直接用输入文本，检索质量下降但不失效。"""
    return source.text.replace("\n", " ")[:_MAX_SUMMARY_CHARS]


async def _generate_summary(
    db: AsyncSession, source: ProfileSource,
) -> tuple[str, list[str], bool]:
    """用 LLM 生成自述与关键词；失败降级为模板拼接。

    第三个返回值是「这次是降级出来的」—— 调用方据此不给画像定稿，好让模型恢复后
    能自动重算，而不是把一份模板拼接当成最新结果永久留着。
    """
    parsed = await llm_internal.chat_json(
        db, _SUMMARY_SYSTEM_PROMPT, source.text,
        temperature=0.2, max_tokens=512, timeout=_LLM_TIMEOUT_S,
        purpose="capability_profile",
    )
    if not parsed:
        return _template_summary(source), source.keywords, True

    summary = _clean_line(parsed.get("summary"), _MAX_SUMMARY_CHARS)
    raw_keywords = parsed.get("keywords")
    keywords = (
        [str(k).strip() for k in raw_keywords if str(k).strip()]
        if isinstance(raw_keywords, list) else []
    )
    # LLM 关键词排前，模板关键词兜后 —— 前者更贴合语义，后者保证覆盖
    merged = _dedup(keywords + source.keywords, _MAX_KEYWORDS)
    return summary or _template_summary(source), merged, False


async def _embed(db: AsyncSession, text: str) -> list[float] | None:
    """生成画像向量；失败返回 None（匹配自动回退关键词）。"""
    try:
        vectors = await embedding.embed_batch(db, [text], model=None)
    except Exception as exc:  # noqa: BLE001 — 向量是增强项，不允许中断分诊
        logger.warning("capability_profile: embed failed: %s", exc)
        return None
    return vectors[0] if vectors else None


async def refresh_profile(
    db: AsyncSession,
    instance_id: str,
    *,
    use_llm: bool = True,
    force: bool = False,
) -> AgentCapabilityProfile | None:
    """重算一个 AI 员工的画像并写库；实例不存在返回 None。

    ``source_hash`` 未变且非 ``force`` 时只清 ``stale`` 标记，不做 LLM/embedding
    调用 —— 装了个不影响描述的技能不该触发一次完整重算。
    """
    instance = (await db.execute(
        select(Instance).where(Instance.id == instance_id, not_deleted(Instance))
    )).scalar_one_or_none()
    if instance is None:
        return None

    profile = (await db.execute(
        select(AgentCapabilityProfile).where(
            AgentCapabilityProfile.instance_id == instance_id,
            not_deleted(AgentCapabilityProfile),
        )
    )).scalar_one_or_none()

    source = await build_profile_text(db, instance)
    source_hash = _compute_source_hash(source.text)

    if profile is not None and profile.source_hash == source_hash and not force:
        profile.stale = False
        await db.flush()
        return profile

    if use_llm:
        summary, keywords, degraded = await _generate_summary(db, source)
    else:
        # 显式不用 LLM（管理端批量回填的快档）不算降级：调用方本来就没要它
        summary, keywords, degraded = _template_summary(source), source.keywords, False

    # 用自述 + 关键词一起做向量：自述偏语义，关键词补专有名词
    embed_text = summary + "\n" + " ".join(keywords)
    vector = await _embed(db, embed_text)
    if vector is None and use_llm:
        degraded = True

    # 降级出来的画像不定稿：``source_hash`` 留空、``stale`` 保持 True，等上游恢复后
    # 自动重算。定稿（写真 hash + stale=False）等于宣布「这已经是这套输入能得到的最好
    # 结果」，而模板拼接、没有向量显然不是 —— 输入不再变的话，那份残次品会一直用下去。
    # 重算的代价由 ``upstream_cooldown`` 兜住：上游还没好时下一轮 ensure 是毫秒级返回，
    # 不会变成每次分诊都干等一遍超时。
    refreshed_at = datetime.now(timezone.utc)
    stored_hash = "" if degraded else source_hash

    if profile is None:
        profile = AgentCapabilityProfile(
            instance_id=instance_id,
            summary=summary,
            keywords=keywords,
            source_hash=stored_hash,
            stale=degraded,
            refreshed_at=refreshed_at,
            embedding=vector,
        )
        db.add(profile)
    else:
        profile.summary = summary
        profile.keywords = keywords
        profile.source_hash = stored_hash
        profile.stale = degraded
        profile.refreshed_at = refreshed_at
        if vector is not None:
            profile.embedding = vector

    await db.flush()
    return profile


async def mark_stale(db: AsyncSession, instance_id: str) -> None:
    """标记画像过期，等分诊链路懒重算。

    只发 UPDATE 不 commit —— 调用方（装技能、改人设）都在自己的事务里，
    必须在其 commit 之前调用本函数，否则标记会随回滚丢失。

    这是旁路的缓存失效，失败一律吞掉：装技能、改人设是用户的核心操作，不能因为
    画像表还没建（迁移未执行）就整个失败。漏标的画像由
    ``POST /workbench/triage/profiles/refresh`` 兜底。

    UPDATE 放在 savepoint 里执行：PostgreSQL 中语句报错会让整个事务进入 aborted
    状态，只 try/except 吞掉异常的话，调用方随后的 commit 会以更难懂的
    ``InFailedSQLTransactionError`` 失败。savepoint 回滚后主事务仍可继续。
    """
    try:
        async with db.begin_nested():
            await db.execute(
                update(AgentCapabilityProfile)
                .where(
                    AgentCapabilityProfile.instance_id == instance_id,
                    AgentCapabilityProfile.deleted_at.is_(None),
                )
                .values(stale=True)
            )
    except Exception as exc:  # noqa: BLE001 — 画像失效不该影响主流程
        logger.warning(
            "triage: mark profile stale failed instance=%s: %s", instance_id, exc,
        )


async def ensure_profiles(
    db: AsyncSession,
    instance_ids: list[str],
    *,
    use_llm: bool = True,
    budget_s: float = _ENSURE_BUDGET_S,
) -> dict[str, AgentCapabilityProfile]:
    """懒补齐画像：缺失的生成、``stale`` 的重算，返回 instance_id → 画像。

    ``budget_s`` 是**整轮**的预算，且每次起步前要求剩余额度**装得下完整的一次**
    重算。只判「有没有超」是不够的：那样最后一次可以在 deadline 前一瞬起步、再花满
    一个 ``_LLM_TIMEOUT_S``，预算等于形同虚设 —— 用户看到的就是分诊卡住比预算还久。

    停下来不是失败：已有的过期画像照旧返回（过期画像比没有画像好），完全缺失的实例
    由调用方回退到关键词匹配。
    """
    if not instance_ids:
        return {}

    rows = (await db.execute(
        select(AgentCapabilityProfile).where(
            AgentCapabilityProfile.instance_id.in_(instance_ids),
            not_deleted(AgentCapabilityProfile),
        )
    )).scalars().all()
    profiles = {p.instance_id: p for p in rows}

    # 缺失的优先于过期的：前者完全没法参与匹配
    missing = [i for i in instance_ids if i not in profiles]
    stale = [i for i in instance_ids if i in profiles and profiles[i].stale]

    pending = missing + stale
    deadline = time.monotonic() + budget_s
    for idx, iid in enumerate(pending):
        # 装不下完整的一次就别起步。上游正常时一次远快于超时上限，这个保守估计只会在
        # 上游确实慢的时候咬人 —— 而那正是要早点收手的场景。上游彻底不通时有
        # ``upstream_cooldown`` 兜着，每次都是毫秒级，一轮能把该补的全补完。
        if time.monotonic() + _LLM_TIMEOUT_S > deadline:
            logger.info(
                "capability_profile: ensure budget exhausted, %s of %s left unrefreshed",
                len(pending) - idx, len(pending),
            )
            break
        refreshed = await refresh_profile(db, iid, use_llm=use_llm)
        if refreshed is not None:
            profiles[iid] = refreshed

    return profiles
