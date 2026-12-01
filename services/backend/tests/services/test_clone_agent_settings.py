"""克隆智能体 — DB 侧设置复制（人设 / 模型 provider 配置 / 知识库关联）。

工作目录由备份恢复带过去，这里只覆盖 backup_service._copy_agent_settings 负责的
DB 部分：哪些复制、哪些刻意不复制（显示名、可见性），以及知识库关联必须按克隆者
自己的读权限过滤——克隆对所有能看到该智能体的用户开放，不过滤就等于绕开知识库可见性。
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import not_deleted
from app.models.cluster import Cluster
from app.models.instance import Instance
from app.models.instance_provider_config import InstanceProviderConfig
from app.models.knowledge import KnowledgeBase, KnowledgeBaseAgent
from app.models.user import User
from app.services.backup_service import _copy_agent_settings


def _uid(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


async def _make_member(db: AsyncSession, role: str = "user") -> User:
    user = User(
        name="other",
        email=f"other-{uuid.uuid4().hex[:8]}@example.com",
        role=role,
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return user


async def _make_instance(
    db: AsyncSession, owner: User, cluster: Cluster, name: str,
) -> Instance:
    inst = Instance(
        name=name,
        slug=_uid("inst"),
        cluster_id=cluster.id,
        namespace="test-ns",
        image_version="v1",
        created_by=owner.id,
    )
    db.add(inst)
    await db.commit()
    await db.refresh(inst)
    return inst


@pytest.mark.asyncio
async def test_clone_copies_profile_provider_configs_and_kbs(
    db_session: AsyncSession,
    test_user_fixture: User,
    test_cluster_fixture: Cluster,
):
    user, cluster = test_user_fixture, test_cluster_fixture
    source = await _make_instance(db_session, user, cluster, "源智能体")
    source.agent_display_name = "小助手"
    source.agent_label = "研发助理"
    source.agent_description = "负责代码审查"
    source.agent_style = "concise"
    source.agent_avatar_url = "https://example.com/a.png"
    source.agent_theme_color = "#2f5d50"
    source.agent_visibility = "global"
    source.llm_providers = ["openai"]
    db_session.add(InstanceProviderConfig(
        instance_id=source.id,
        provider="openai",
        key_source="personal",
        selected_models=[{"id": "gpt-5"}],
        base_url="https://api.example.com",
        api_type="openai",
        is_default=True,
    ))
    kb = KnowledgeBase(
        name="产品文档", description="",
        visibility="private", created_by=user.id,
    )
    db_session.add(kb)
    await db_session.flush()
    db_session.add(KnowledgeBaseAgent(kb_id=kb.id, instance_id=source.id))
    await db_session.commit()

    target = await _make_instance(db_session, user, cluster, "源智能体 副本")

    await _copy_agent_settings(source, target, db_session, actor=user)

    await db_session.refresh(target)
    assert target.agent_label == "研发助理"
    assert target.agent_description == "负责代码审查"
    assert target.agent_style == "concise"
    assert target.agent_avatar_url == "https://example.com/a.png"
    assert target.agent_theme_color == "#2f5d50"
    assert target.llm_providers == ["openai"]
    # 显示名不复制：克隆时用户已给了新名称，沿用会出现两张同名卡片。
    assert target.agent_display_name is None
    # 可见性不复制：副本默认 private，是否全站共享由用户另行决定。
    assert target.agent_visibility == "private"

    cfgs = (await db_session.execute(
        select(InstanceProviderConfig).where(
            InstanceProviderConfig.instance_id == target.id,
            not_deleted(InstanceProviderConfig),
        )
    )).scalars().all()
    assert len(cfgs) == 1
    assert cfgs[0].provider == "openai"
    assert cfgs[0].key_source == "personal"
    assert cfgs[0].selected_models == [{"id": "gpt-5"}]
    assert cfgs[0].base_url == "https://api.example.com"
    assert cfgs[0].api_type == "openai"
    assert cfgs[0].is_default is True

    kb_ids = (await db_session.execute(
        select(KnowledgeBaseAgent.kb_id).where(
            KnowledgeBaseAgent.instance_id == target.id,
            not_deleted(KnowledgeBaseAgent),
        )
    )).scalars().all()
    assert list(kb_ids) == [kb.id]


@pytest.mark.asyncio
async def test_clone_without_extras_leaves_target_clean(
    db_session: AsyncSession,
    test_user_fixture: User,
    test_cluster_fixture: Cluster,
):
    """源实例没有 provider 配置 / 知识库时，不该给副本造出空记录。"""
    user, cluster = test_user_fixture, test_cluster_fixture
    source = await _make_instance(db_session, user, cluster, "裸智能体")
    target = await _make_instance(db_session, user, cluster, "裸智能体 副本")

    await _copy_agent_settings(source, target, db_session, actor=user)

    cfg_count = (await db_session.execute(
        select(InstanceProviderConfig).where(
            InstanceProviderConfig.instance_id == target.id,
            not_deleted(InstanceProviderConfig),
        )
    )).scalars().all()
    kb_count = (await db_session.execute(
        select(KnowledgeBaseAgent).where(
            KnowledgeBaseAgent.instance_id == target.id,
            not_deleted(KnowledgeBaseAgent),
        )
    )).scalars().all()
    assert cfg_count == []
    assert kb_count == []
    assert target.agent_description is None


@pytest.mark.asyncio
async def test_clone_by_other_user_skips_inaccessible_kb(
    db_session: AsyncSession,
    test_user_fixture: User,
    test_cluster_fixture: Cluster,
):
    """他人克隆共享智能体时，源智能体关联的私人知识库不跟着走。"""
    owner, cluster = test_user_fixture, test_cluster_fixture
    cloner = await _make_member(db_session)

    source = await _make_instance(db_session, owner, cluster, "共享智能体")
    private_kb = KnowledgeBase(
        name="私人库", description="",
        visibility="private", created_by=owner.id,
    )
    shared_kb = KnowledgeBase(
        name="共享库", description="",
        visibility="global", created_by=owner.id,
    )
    db_session.add_all([private_kb, shared_kb])
    await db_session.flush()
    db_session.add_all([
        KnowledgeBaseAgent(kb_id=private_kb.id, instance_id=source.id),
        KnowledgeBaseAgent(kb_id=shared_kb.id, instance_id=source.id),
    ])
    await db_session.commit()

    target = await _make_instance(db_session, cloner, cluster, "共享智能体 副本")

    await _copy_agent_settings(source, target, db_session, actor=cloner)

    kb_ids = (await db_session.execute(
        select(KnowledgeBaseAgent.kb_id).where(
            KnowledgeBaseAgent.instance_id == target.id,
            not_deleted(KnowledgeBaseAgent),
        )
    )).scalars().all()
    # 全站可见的库跟着走，私人库被挡掉。
    assert list(kb_ids) == [shared_kb.id]
