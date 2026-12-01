"""候选召回 — 从用户可对话的 AI 员工里挑出与目标最相关的若干个。

候选池唯一来源是 ``workbench_service.list_bindable_instances``，与工作台单聊的
可见性口径完全一致；不要在这里另写可见性查询，否则权限语义会漂移。

打分 = 向量余弦 × ``_VECTOR_WEIGHT`` + 关键词覆盖率 × (1 - ``_VECTOR_WEIGHT``)。
向量不可用（pgvector 未装、画像未生成、embedding 失败）时退化为纯关键词，
仍能给出可用的候选顺序。
"""

from __future__ import annotations

import logging

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent_capability_profile import AgentCapabilityProfile
from app.models.base import not_deleted
from app.models.instance import Instance, InstanceStatus
from app.services import text_match
from app.services.knowledge import embedding
from app.services.triage import capability_profile

logger = logging.getLogger(__name__)

DEFAULT_LIMIT = 8
# 向量与关键词的权重：向量抓语义，关键词抓专有名词（技能名、工具名）
_VECTOR_WEIGHT = 0.7
# 向量召回的候选数上限，之后再与关键词命中取并集
_VECTOR_CANDIDATE_K = 24


class Candidate:
    """一个候选 AI 员工及其相关度。"""

    __slots__ = (
        "cluster_id", "description", "instance_id", "keyword_hit", "keywords",
        "name", "online", "score", "summary", "vector_hit",
    )

    def __init__(
        self,
        instance_id: str,
        name: str,
        description: str,
        summary: str,
        keywords: list[str],
        cluster_id: str,
        online: bool,
        score: float = 0.0,
        vector_hit: bool = False,
        keyword_hit: bool = False,
    ):
        self.instance_id = instance_id
        self.name = name
        self.description = description
        self.summary = summary
        self.keywords = keywords
        self.cluster_id = cluster_id
        self.online = online
        self.score = score
        self.vector_hit = vector_hit
        self.keyword_hit = keyword_hit

    def to_dict(self) -> dict:
        return {
            "instance_id": self.instance_id,
            "name": self.name,
            "description": self.description,
            "summary": self.summary,
            "keywords": self.keywords,
            "cluster_id": self.cluster_id,
            "online": self.online,
            "score": round(self.score, 4),
        }


async def _vector_scores(
    db: AsyncSession, instance_ids: list[str], objective: str,
) -> dict[str, float]:
    """向量召回，返回 instance_id → 余弦相似度；不可用时返回空字典。"""
    try:
        query_vec = await embedding.embed_query(db, objective, model=None)
    except Exception as exc:  # noqa: BLE001 — 向量是增强项，失败退化为关键词
        logger.warning("triage.matcher: embed_query failed: %s", exc)
        return {}
    if not query_vec:
        return {}

    try:
        # cosine_distance: 0=完全相同；cosine_sim = 1 - cosine_distance
        distance = AgentCapabilityProfile.embedding.cosine_distance(query_vec)  # type: ignore[union-attr]
        rows = (await db.execute(
            select(AgentCapabilityProfile.instance_id, distance.label("distance"))
            .where(
                AgentCapabilityProfile.instance_id.in_(instance_ids),
                AgentCapabilityProfile.embedding.is_not(None),
                # 只比同维度的。换了 embedding 模型之后表里会同时存着两代向量，
                # 而 pgvector 对维度不同的两个向量算距离是直接报错 —— 不过滤的话
                # 几行旧数据就能让整个向量召回垮掉、全盘退回关键词。
                # 旧向量不会自己消失，重算走 POST /workbench/triage/profiles/refresh。
                func.vector_dims(AgentCapabilityProfile.embedding) == len(query_vec),
                not_deleted(AgentCapabilityProfile),
            )
            .order_by(distance)
            .limit(_VECTOR_CANDIDATE_K)
        )).all()
    except Exception as exc:  # noqa: BLE001 — pgvector 未装或列为 Text 时会报错
        logger.warning("triage.matcher: vector search unavailable: %s", exc)
        return {}

    return {
        iid: max(0.0, min(1.0, 1.0 - float(dist)))
        for iid, dist in rows
        if dist is not None
    }


async def recall_candidates(
    db: AsyncSession,
    user_id: str,
    objective: str,
    project=None,
    limit: int = DEFAULT_LIMIT,
) -> list[Candidate]:
    """按目标召回候选员工，按相关度倒序。

    只保留 ``running`` 且**已开启自动路由**的实例：前者是「能不能立刻对话」，
    后者是「愿不愿意接自动派来的活」（``auto_dispatch_enabled``，默认关闭）。
    两者都不满足时即便匹配度再高也不该出现在候选里。
    """
    from app.services import workbench_service

    bindable = await workbench_service.list_bindable_instances(
        db, user_id, project=project,
    )
    bindable_ids = [b["id"] for b in bindable]
    if not bindable_ids:
        return []

    instances = (await db.execute(
        select(Instance).where(
            Instance.id.in_(bindable_ids),
            Instance.status == InstanceStatus.running,
            Instance.auto_dispatch_enabled.is_(True),
            not_deleted(Instance),
        )
    )).scalars().all()
    if not instances:
        return []

    instance_ids = [i.id for i in instances]
    profiles = await capability_profile.ensure_profiles(db, instance_ids)

    vector_scores = await _vector_scores(db, instance_ids, objective)
    terms = text_match.tokenize(objective)
    keyword_weight = 1.0 - _VECTOR_WEIGHT

    from app.services.tunnel import tunnel_adapter
    connected = tunnel_adapter.connected_instances

    candidates: list[Candidate] = []
    for inst in instances:
        profile = profiles.get(inst.id)
        summary = profile.summary if profile else ""
        keywords = (profile.keywords or []) if profile else []
        # 画像缺失时用人设兜底，至少让关键词有匹配面
        haystack = " ".join([
            summary,
            " ".join(str(k) for k in keywords),
            inst.agent_display_name or inst.name or "",
            inst.agent_label or "",
            inst.agent_description or "",
        ])

        keyword_score = text_match.coverage_score(haystack, terms)
        vector_score = vector_scores.get(inst.id, 0.0)
        if vector_scores:
            score = _VECTOR_WEIGHT * vector_score + keyword_weight * keyword_score
        else:
            score = keyword_score

        if score <= 0.0:
            continue

        candidates.append(Candidate(
            instance_id=inst.id,
            name=inst.agent_display_name or inst.name,
            description=inst.agent_label or "",
            summary=summary,
            keywords=[str(k) for k in keywords],
            cluster_id=inst.cluster_id,
            online=inst.id in connected,
            score=score,
            vector_hit=inst.id in vector_scores,
            keyword_hit=keyword_score > 0.0,
        ))

    # 在线的排前：离线员工即便匹配度略高，回复也会一直挂着
    candidates.sort(key=lambda c: (-int(c.online), -c.score, c.name))
    return candidates[:limit]


async def load_candidates(
    db: AsyncSession,
    user_id: str,
    instance_ids: list[str],
) -> list[Candidate]:
    """按 id 重建候选，顺序沿用传入的 ``instance_ids``。

    用于确认门的刷新恢复：召回结果不落库，留痕的只有
    ``TriageDecision.candidate_ids``（已按相关度排好序），这里补齐展示所需的
    名称、能力自述与在线状态，不重新打分。

    可见性重新过一遍 ``list_bindable_instances`` —— 决策到刷新之间权限可能已被
    收回，拿旧 id 直接放行等于绕过鉴权。画像只读不重算（``budget_s=0``）：恢复
    一张卡不该顺带触发 LLM 生成。
    """
    if not instance_ids:
        return []

    from app.services import workbench_service

    bindable = {
        b["id"]
        for b in await workbench_service.list_bindable_instances(db, user_id)
    }
    wanted = [i for i in instance_ids if i in bindable]
    if not wanted:
        return []

    instances = (await db.execute(
        select(Instance).where(
            Instance.id.in_(wanted),
            Instance.status == InstanceStatus.running,
            not_deleted(Instance),
        )
    )).scalars().all()
    by_id = {i.id: i for i in instances}
    if not by_id:
        return []

    profiles = await capability_profile.ensure_profiles(
        db, list(by_id), budget_s=0.0,
    )

    from app.services.tunnel import tunnel_adapter
    connected = tunnel_adapter.connected_instances

    out: list[Candidate] = []
    for iid in wanted:
        inst = by_id.get(iid)
        if inst is None:
            continue
        profile = profiles.get(iid)
        out.append(Candidate(
            instance_id=inst.id,
            name=inst.agent_display_name or inst.name,
            description=inst.agent_label or "",
            summary=profile.summary if profile else "",
            keywords=[str(k) for k in (profile.keywords or [])] if profile else [],
            cluster_id=inst.cluster_id,
            online=inst.id in connected,
        ))
    return out


def group_by_cluster(candidates: list[Candidate]) -> dict[str, list[Candidate]]:
    """按集群分组，保持组内原有顺序。

    跨集群成员无法入同一个工作区（``workspace_service.add_agent`` 会
    ``raise ValueError``），因此组队只能在单个集群内进行。
    """
    groups: dict[str, list[Candidate]] = {}
    for c in candidates:
        groups.setdefault(c.cluster_id, []).append(c)
    return groups


def largest_cluster(candidates: list[Candidate]) -> list[Candidate]:
    """返回可组队的最优集群分组：先看候选数，再看组内最高分。"""
    groups = group_by_cluster(candidates)
    if not groups:
        return []
    return max(
        groups.values(),
        key=lambda g: (len(g), max(c.score for c in g)),
    )
