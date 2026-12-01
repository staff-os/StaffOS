"""落地执行：TL 覆盖、成员上限、跨集群剔除、全员失败时回滚。"""

import pytest

from app.schemas.triage import GROUP_MEMBER_MAX
from app.services.triage import executor


class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _FakeDb:
    def __init__(self, rows):
        self._rows = rows

    async def execute(self, *args, **kwargs):
        return _FakeResult(self._rows)


class _WsInfo:
    def __init__(self, ws_id: str):
        self.id = ws_id


@pytest.fixture
def ws_stub(monkeypatch):
    """替换 workspace_service 的副作用函数，记录调用顺序。"""
    from app.services import workspace_service

    calls = {"added": [], "coordinator": None, "deleted": [], "created": None}
    state = {"fail": set()}

    async def _create_workspace(db, user_id, data):
        calls["created"] = data
        return _WsInfo("ws-1")

    async def _add_agent(db, workspace_id, data, user_id):
        if data.instance_id in state["fail"]:
            raise ValueError("该员工不属于本办公室所在集群，无法加入")
        calls["added"].append(data.instance_id)
        return None

    async def _set_coordinator(db, workspace_id, instance_id):
        calls["coordinator"] = instance_id
        return True

    async def _delete_workspace(db, workspace_id):
        calls["deleted"].append(workspace_id)
        return True

    monkeypatch.setattr(workspace_service, "create_workspace", _create_workspace)
    monkeypatch.setattr(workspace_service, "add_agent", _add_agent)
    monkeypatch.setattr(workspace_service, "set_coordinator", _set_coordinator)
    monkeypatch.setattr(workspace_service, "delete_workspace", _delete_workspace)
    return calls, state


def test_fallback_group_name_uses_objective_prefix():
    name = executor._fallback_group_name("把上季度数据做成报表并起草对外邮件通知客户")
    assert name == "把上季度数据做成报表并起草对外邮"
    assert executor._fallback_group_name("   ") == "协作小组"


async def test_resolve_cluster_drops_cross_cluster_members():
    db = _FakeDb([("i1", "c1"), ("i2", "c1"), ("i3", "c2")])
    cluster_id, kept = await executor._resolve_cluster(db, ["i1", "i2", "i3"])
    assert cluster_id == "c1"
    assert kept == ["i1", "i2"]


async def test_resolve_cluster_follows_first_member():
    db = _FakeDb([("i1", "c2"), ("i2", "c1")])
    cluster_id, kept = await executor._resolve_cluster(db, ["i1", "i2"])
    assert cluster_id == "c2"
    assert kept == ["i1"]


async def test_resolve_cluster_rejects_unknown_members():
    with pytest.raises(executor.GroupFormationError):
        await executor._resolve_cluster(_FakeDb([]), ["ghost"])


async def test_form_group_overrides_coordinator(ws_stub):
    calls, _ = ws_stub
    db = _FakeDb([("i1", "c1"), ("i2", "c1")])

    ws_id, joined = await executor.form_group(
        db, "u-1", ["i1", "i2"],
        coordinator_id="i2", name="季度汇报", objective="做报表",
    )

    assert ws_id == "ws-1"
    assert joined == ["i1", "i2"]
    # add_agent 只在 TL 为空时设首位成员，所以必须显式覆盖
    assert calls["coordinator"] == "i2"
    assert calls["created"].name == "季度汇报"
    assert calls["created"].cluster_id == "c1"


async def test_form_group_falls_back_to_first_joined_as_coordinator(ws_stub):
    calls, _ = ws_stub
    db = _FakeDb([("i1", "c1"), ("i2", "c1")])

    await executor.form_group(
        db, "u-1", ["i1", "i2"], coordinator_id="ghost",
    )

    assert calls["coordinator"] == "i1"


async def test_form_group_uses_objective_as_name_when_unnamed(ws_stub):
    calls, _ = ws_stub
    db = _FakeDb([("i1", "c1"), ("i2", "c1")])

    await executor.form_group(
        db, "u-1", ["i1", "i2"], objective="做报表并起草邮件",
    )

    assert calls["created"].name == "做报表并起草邮件"


async def test_form_group_caps_member_count(ws_stub):
    calls, _ = ws_stub
    ids = [f"i{n}" for n in range(1, 9)]
    db = _FakeDb([(i, "c1") for i in ids])

    _, joined = await executor.form_group(db, "u-1", ids)

    assert len(joined) == GROUP_MEMBER_MAX
    assert len(calls["added"]) == GROUP_MEMBER_MAX


async def test_form_group_tolerates_partial_join_failure(ws_stub):
    calls, state = ws_stub
    state["fail"] = {"i1"}
    db = _FakeDb([("i1", "c1"), ("i2", "c1")])

    _, joined = await executor.form_group(db, "u-1", ["i1", "i2"])

    assert joined == ["i2"]
    assert calls["coordinator"] == "i2"
    assert calls["deleted"] == []


async def test_form_group_rolls_back_when_nobody_joins(ws_stub):
    calls, state = ws_stub
    state["fail"] = {"i1", "i2"}
    db = _FakeDb([("i1", "c1"), ("i2", "c1")])

    with pytest.raises(executor.GroupFormationError):
        await executor.form_group(db, "u-1", ["i1", "i2"])

    assert calls["deleted"] == ["ws-1"]
    assert calls["coordinator"] is None


async def test_bind_single_delegates_to_workbench_service(monkeypatch):
    from app.services import workbench_service

    seen = {}

    class _Session:
        id = "sess-1"

    async def _create(db, workspace_id, user_id, title="", instance_id=None):
        seen.update({
            "workspace_id": workspace_id, "user_id": user_id,
            "title": title, "instance_id": instance_id,
        })
        return _Session()

    monkeypatch.setattr(workbench_service, "create_workbench_session", _create)

    got = await executor.bind_single(None, "ws-1", "u-1", "i1", title="查备案")

    assert got == "sess-1"
    assert seen == {
        "workspace_id": "ws-1", "user_id": "u-1",
        "title": "查备案", "instance_id": "i1",
    }
