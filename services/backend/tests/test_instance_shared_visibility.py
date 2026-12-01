"""智能体「全站共享」（agent_visibility='global'）的可见性、guest 只读权限与跨用户数据隔离。

覆盖三层：
- 可见性：apply_accessible_filter / get_user_instance_role / list_bindable_instances
- 权限档：check_instance_access 的 guest 放行与拒绝，guest 不可被显式分配
- 数据隔离：同一共享实例下 A/B 两用户的会话互不可见
"""

from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.exceptions import BadRequestError, ForbiddenError
from app.core.security import get_current_user
from app.main import app
from app.models.base import not_deleted
from app.models.cluster import Cluster
from app.models.instance import Instance
from app.models.instance_member import (
    ASSIGNABLE_INSTANCE_ROLES,
    INSTANCE_ROLE_LEVEL,
    InstanceMember,
    InstanceRole,
)
from app.models.user import User
from app.models.workbench_session import WorkbenchSession
from app.models.workspace import Workspace
from app.services import instance_member_service, workbench_service
from tests.conftest import TestSessionLocal


def _user(suffix: str, tag: str) -> User:
    return User(
        id=f"user-{tag}-{suffix}",
        name=f"User {tag}",
        email=f"{tag}-{suffix}@example.com",
        username=f"{tag}-{suffix}",
        password_hash="x",
        role="user",
    )


@pytest.fixture
async def shared_data():
    """一个 private 实例：owner 是实例 admin，colleague 与 outsider 都不是成员。
    三个用户都是普通角色，避免平台管理员分支干扰。"""
    suffix = uuid4().hex[:8]
    owner = _user(suffix, "owner")
    colleague = _user(suffix, "colleague")
    outsider = _user(suffix, "outsider")
    cluster = Cluster(
        id=f"cluster-shr-{suffix}",
        name=f"Cluster {suffix}",
        compute_provider="docker",
        created_by=owner.id,
    )
    instance = Instance(
        id=f"inst-shr-{suffix}",
        name=f"shared-agent-{suffix}",
        slug=f"shared-agent-{suffix}",
        cluster_id=cluster.id,
        namespace="test-ns",
        image_version="v1",
        created_by=owner.id,
        agent_visibility="private",
    )
    owner_member = InstanceMember(
        id=f"im-owner-{suffix}",
        instance_id=instance.id,
        user_id=owner.id,
        role=InstanceRole.admin,
    )

    try:
        async with TestSessionLocal() as db:
            db.add_all([owner, colleague, outsider, cluster, instance, owner_member])
            await db.commit()
    except Exception:
        pytest.skip("test database unavailable")

    return {
        "owner": owner,
        "colleague": colleague,
        "outsider": outsider,
        "instance_id": instance.id,
    }


async def _set_visibility(instance_id: str, value: str) -> None:
    async with TestSessionLocal() as db:
        inst = (await db.execute(
            select(Instance).where(Instance.id == instance_id)
        )).scalar_one()
        inst.agent_visibility = value
        await db.commit()


async def _accessible_ids(user: User) -> set[str]:
    async with TestSessionLocal() as db:
        query = select(Instance).where(not_deleted(Instance))
        query = instance_member_service.apply_accessible_filter(query, user.id, db)
        return {i.id for i in (await db.execute(query)).scalars().all()}


# ── 可见性 ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_private_instance_hidden_from_non_member(shared_data):
    ids = await _accessible_ids(shared_data["colleague"])
    assert shared_data["instance_id"] not in ids


@pytest.mark.asyncio
async def test_shared_instance_visible_to_everyone(shared_data):
    """单租户下共享即全站共享：任何登录用户都能看到，包括从没被拉进来的 outsider。"""
    await _set_visibility(shared_data["instance_id"], "global")
    assert shared_data["instance_id"] in await _accessible_ids(shared_data["colleague"])
    assert shared_data["instance_id"] in await _accessible_ids(shared_data["outsider"])


@pytest.mark.asyncio
async def test_shared_instance_role_is_guest(shared_data):
    await _set_visibility(shared_data["instance_id"], "global")
    async with TestSessionLocal() as db:
        role = await instance_member_service.get_user_instance_role(
            shared_data["instance_id"], shared_data["colleague"], db,
        )
        owner_role = await instance_member_service.get_user_instance_role(
            shared_data["instance_id"], shared_data["owner"], db,
        )
    assert role == InstanceRole.guest
    assert owner_role == InstanceRole.admin


@pytest.mark.asyncio
async def test_list_bindable_instances_marks_shared_agent(shared_data):
    await _set_visibility(shared_data["instance_id"], "global")
    async with TestSessionLocal() as db:
        items = await workbench_service.list_bindable_instances(
            db, shared_data["colleague"].id,
        )
    row = next(i for i in items if i["id"] == shared_data["instance_id"])
    assert row["my_role"] == InstanceRole.guest
    assert row["shared"] is True


# ── guest 权限档 ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_guest_passes_guest_level_check(shared_data):
    await _set_visibility(shared_data["instance_id"], "global")
    async with TestSessionLocal() as db:
        member = await instance_member_service.check_instance_access(
            shared_data["instance_id"], shared_data["colleague"], InstanceRole.guest, db,
        )
    # guest 是隐式档，没有 InstanceMember 行。
    assert member is None


@pytest.mark.asyncio
async def test_guest_rejected_for_viewer_level_check(shared_data):
    """运维面（实例详情含 env_vars、Pod 日志、备份…）仍要求 viewer 及以上。"""
    await _set_visibility(shared_data["instance_id"], "global")
    async with TestSessionLocal() as db:
        with pytest.raises(ForbiddenError) as exc:
            await instance_member_service.check_instance_access(
                shared_data["instance_id"], shared_data["colleague"], InstanceRole.viewer, db,
            )
    assert exc.value.message_key == "errors.instance.insufficient_role"


@pytest.mark.asyncio
async def test_non_member_rejected_when_not_shared(shared_data):
    async with TestSessionLocal() as db:
        with pytest.raises(ForbiddenError) as exc:
            await instance_member_service.check_instance_access(
                shared_data["instance_id"], shared_data["colleague"], InstanceRole.guest, db,
            )
    assert exc.value.message_key == "errors.instance.no_access"


@pytest.mark.asyncio
async def test_private_instance_not_visible_to_non_member(shared_data):
    async with TestSessionLocal() as db:
        with pytest.raises(ForbiddenError) as exc:
            await instance_member_service.check_instance_visible(
                shared_data["instance_id"], shared_data["colleague"], db,
            )
    assert exc.value.message_key == "errors.instance.no_access"


def test_guest_ranks_below_viewer():
    assert INSTANCE_ROLE_LEVEL[InstanceRole.guest] < INSTANCE_ROLE_LEVEL[InstanceRole.viewer]


def test_guest_is_not_assignable():
    assert InstanceRole.guest.value not in ASSIGNABLE_INSTANCE_ROLES
    assert ASSIGNABLE_INSTANCE_ROLES == frozenset({"admin", "editor", "user", "viewer"})


@pytest.mark.asyncio
async def test_add_member_rejects_guest_role(shared_data):
    async with TestSessionLocal() as db:
        with pytest.raises(BadRequestError):
            await instance_member_service.add_member(
                shared_data["instance_id"], shared_data["colleague"].id, InstanceRole.guest, db,
            )


# ── 端点 ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_visibility_endpoint_toggles_sharing(client, shared_data):
    app.dependency_overrides[get_current_user] = lambda: shared_data["owner"]
    try:
        resp = await client.patch(
            f"/api/v1/instances/{shared_data['instance_id']}/visibility",
            json={"visibility": "global"},
        )
    finally:
        app.dependency_overrides.pop(get_current_user, None)

    assert resp.status_code == 200
    assert resp.json()["data"]["agent_visibility"] == "global"

    async with TestSessionLocal() as db:
        inst = (await db.execute(
            select(Instance).where(Instance.id == shared_data["instance_id"])
        )).scalar_one()
    assert inst.agent_visibility == "global"


@pytest.mark.asyncio
async def test_visibility_endpoint_denies_guest(client, shared_data):
    """共享用户不能反过来改共享开关（需要 editor）。"""
    await _set_visibility(shared_data["instance_id"], "global")
    app.dependency_overrides[get_current_user] = lambda: shared_data["colleague"]
    try:
        resp = await client.patch(
            f"/api/v1/instances/{shared_data['instance_id']}/visibility",
            json={"visibility": "private"},
        )
    finally:
        app.dependency_overrides.pop(get_current_user, None)

    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_instance_detail_denied_for_guest(client, shared_data):
    """实例详情原样返回 env_vars（含网关令牌），共享用户不得读取。"""
    await _set_visibility(shared_data["instance_id"], "global")
    app.dependency_overrides[get_current_user] = lambda: shared_data["colleague"]
    try:
        resp = await client.get(f"/api/v1/instances/{shared_data['instance_id']}")
    finally:
        app.dependency_overrides.pop(get_current_user, None)

    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_tools_config_write_denied_for_guest(client, shared_data):
    await _set_visibility(shared_data["instance_id"], "global")
    app.dependency_overrides[get_current_user] = lambda: shared_data["colleague"]
    try:
        resp = await client.put(
            f"/api/v1/instances/{shared_data['instance_id']}/tools-config",
            json={"deny": ["bash"]},
        )
    finally:
        app.dependency_overrides.pop(get_current_user, None)

    assert resp.status_code == 403


# ── 数据隔离 ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_sessions_isolated_between_users_of_shared_agent(shared_data):
    """同一个共享实例下，owner 与 colleague 各自的会话互不可见。"""
    await _set_visibility(shared_data["instance_id"], "global")
    suffix = uuid4().hex[:8]
    instance_id = shared_data["instance_id"]

    async with TestSessionLocal() as db:
        # 工作台 workspace 按 created_by 一人一个，这里显式建两个模拟真实链路。
        ws_owner = Workspace(
            id=f"ws-owner-{suffix}",
            name="owner ws", created_by=shared_data["owner"].id,
        )
        ws_colleague = Workspace(
            id=f"ws-colleague-{suffix}",
            name="colleague ws", created_by=shared_data["colleague"].id,
        )
        sess_owner = WorkbenchSession(
            id=f"sess-owner-{suffix}", workspace_id=ws_owner.id,
            user_id=shared_data["owner"].id, instance_id=instance_id,
            title="owner session", status="active",
        )
        sess_colleague = WorkbenchSession(
            id=f"sess-colleague-{suffix}", workspace_id=ws_colleague.id,
            user_id=shared_data["colleague"].id, instance_id=instance_id,
            title="colleague session", status="active",
        )
        db.add_all([ws_owner, ws_colleague])
        # workbench_sessions 与 workspaces 之间没有 relationship，UOW 无从推断
        # 刷写顺序，先把 workspace 落库再加会话。
        await db.flush()
        db.add_all([sess_owner, sess_colleague])
        await db.commit()

    async with TestSessionLocal() as db:
        # 交叉读取对方的会话 → None（端点据此返回 404）。
        assert await workbench_service.get_workbench_session(
            db, sess_colleague.id, shared_data["owner"].id,
        ) is None
        assert await workbench_service.get_workbench_session(
            db, sess_owner.id, shared_data["colleague"].id,
        ) is None
        # 各自读自己的会话正常。
        assert await workbench_service.get_workbench_session(
            db, sess_owner.id, shared_data["owner"].id,
        ) is not None

        owner_sessions, _ = await workbench_service.list_workbench_sessions(
            db, shared_data["owner"].id,
        )
        colleague_sessions, _ = await workbench_service.list_workbench_sessions(
            db, shared_data["colleague"].id,
        )

    owner_ids = {s.id for s in owner_sessions}
    colleague_ids = {s.id for s in colleague_sessions}
    assert sess_owner.id in owner_ids and sess_colleague.id not in owner_ids
    assert sess_colleague.id in colleague_ids and sess_owner.id not in colleague_ids
    # 会话挂在各自的 workspace 上，沙箱目录与引擎 session_key 因此天然分离。
    assert sess_owner.workspace_id != sess_colleague.workspace_id
