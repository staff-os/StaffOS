"""候选召回：权限口径、集群分组、无向量时的关键词回退。"""

import pytest

from app.models.instance import Instance, InstanceStatus
from app.services.triage import matcher


class _FakeScalars:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return _FakeScalars(self._rows)

    def all(self):
        return self._rows


class _FakeDb:
    """只回放预设结果，用于隔离 recall_candidates 的编排逻辑。

    ``last_stmt`` 留着实例查询本身 —— 候选池的准入条件（running + 已开启自动路由）
    是在 SQL 里裁的，回放式的假库看不到它，只能对着语句断言。
    """

    def __init__(self, rows):
        self._rows = rows
        self.last_stmt = None

    async def execute(self, stmt=None, *args, **kwargs):
        self.last_stmt = stmt
        return _FakeResult(self._rows)


def _instance(name: str, *, cluster: str, label: str = "", status: str = InstanceStatus.running) -> Instance:
    inst = Instance(
        name=name,
        slug=name,
        cluster_id=cluster,
        namespace="ns",
        image_version="v1",
    )
    inst.id = f"id-{name}"
    inst.status = status
    inst.agent_label = label
    return inst


class _Profile:
    def __init__(self, summary: str, keywords: list[str]):
        self.summary = summary
        self.keywords = keywords
        self.instance_id = ""


@pytest.fixture
def _patched(monkeypatch):
    """把 recall_candidates 的外部依赖全部替换为可控桩。"""
    from app.services import workbench_service
    from app.services.tunnel import tunnel_adapter

    state = {"bindable": [], "profiles": {}, "vectors": {}, "connected": set()}

    async def _list_bindable(db, user_id, project=None):
        return [{"id": i} for i in state["bindable"]]

    async def _ensure_profiles(db, instance_ids, **kwargs):
        return state["profiles"]

    async def _vector_scores(db, instance_ids, objective):
        return state["vectors"]

    monkeypatch.setattr(
        workbench_service, "list_bindable_instances", _list_bindable,
    )
    monkeypatch.setattr(
        matcher.capability_profile, "ensure_profiles", _ensure_profiles,
    )
    monkeypatch.setattr(matcher, "_vector_scores", _vector_scores)
    monkeypatch.setattr(
        type(tunnel_adapter), "connected_instances",
        property(lambda self: state["connected"]),
    )
    return state


async def test_recall_returns_empty_when_nothing_bindable(_patched):
    _patched["bindable"] = []
    assert await matcher.recall_candidates(_FakeDb([]), "u-1", "查备案") == []


async def test_recall_falls_back_to_keywords_without_vectors(_patched):
    a = _instance("whois", cluster="c1", label="域名备案查询")
    b = _instance("writer", cluster="c1", label="文案写作")
    _patched["bindable"] = [a.id, b.id]
    _patched["connected"] = {a.id, b.id}

    got = await matcher.recall_candidates(
        _FakeDb([a, b]), "u-1", "帮我查一下这个域名的备案信息",
    )

    # 只有能力沾边的候选入选，且不需要向量
    assert [c.instance_id for c in got] == [a.id]
    assert got[0].keyword_hit is True
    assert got[0].vector_hit is False


async def test_recall_only_considers_auto_dispatch_enabled_instances(_patched):
    """没开自动路由的员工不该进候选池 —— 接自动派来的活得是显式意愿。"""
    a = _instance("whois", cluster="c1", label="域名备案查询")
    _patched["bindable"] = [a.id]
    _patched["connected"] = {a.id}
    db = _FakeDb([a])

    await matcher.recall_candidates(db, "u-1", "域名备案")

    where = str(db.last_stmt).lower()
    assert "auto_dispatch_enabled" in where
    assert "instances.status" in where


async def test_recall_uses_profile_text_when_available(_patched):
    a = _instance("agent-a", cluster="c1")
    _patched["bindable"] = [a.id]
    _patched["connected"] = {a.id}
    _patched["profiles"] = {a.id: _Profile("擅长域名备案信息核查", ["whois"])}

    got = await matcher.recall_candidates(
        _FakeDb([a]), "u-1", "查一下域名备案",
    )

    assert [c.instance_id for c in got] == [a.id]
    assert got[0].summary == "擅长域名备案信息核查"


async def test_recall_ranks_online_candidates_first(_patched):
    online = _instance("online", cluster="c1", label="域名备案")
    offline = _instance("offline", cluster="c1", label="域名备案查询")
    _patched["bindable"] = [offline.id, online.id]
    _patched["connected"] = {online.id}

    got = await matcher.recall_candidates(
        _FakeDb([offline, online]), "u-1", "域名备案",
    )

    assert [c.instance_id for c in got] == [online.id, offline.id]


async def test_recall_blends_vector_and_keyword_scores(_patched):
    a = _instance("a", cluster="c1")
    b = _instance("b", cluster="c1", label="域名备案")
    _patched["bindable"] = [a.id, b.id]
    _patched["connected"] = {a.id, b.id}
    # a 无关键词命中但向量极高，仍应排在 b 之前
    _patched["vectors"] = {a.id: 1.0, b.id: 0.1}

    got = await matcher.recall_candidates(
        _FakeDb([a, b]), "u-1", "域名备案",
    )

    assert [c.instance_id for c in got] == [a.id, b.id]
    assert got[0].vector_hit is True


def test_group_by_cluster_preserves_order():
    a = matcher.Candidate("i1", "A", "", "", [], "c1", True, 0.9)
    b = matcher.Candidate("i2", "B", "", "", [], "c1", True, 0.5)
    c = matcher.Candidate("i3", "C", "", "", [], "c2", True, 0.95)

    groups = matcher.group_by_cluster([a, b, c])
    assert list(groups) == ["c1", "c2"]
    assert [x.instance_id for x in groups["c1"]] == ["i1", "i2"]


def test_largest_cluster_prefers_member_count_then_score():
    a = matcher.Candidate("i1", "A", "", "", [], "c1", True, 0.6)
    b = matcher.Candidate("i2", "B", "", "", [], "c1", True, 0.5)
    c = matcher.Candidate("i3", "C", "", "", [], "c2", True, 0.99)

    assert [x.instance_id for x in matcher.largest_cluster([a, b, c])] == ["i1", "i2"]
    assert matcher.largest_cluster([]) == []


async def test_vector_scores_degrade_when_embedding_fails(monkeypatch):
    async def _boom(*args, **kwargs):
        raise RuntimeError("embedding down")

    monkeypatch.setattr(matcher.embedding, "embed_query", _boom)

    assert await matcher._vector_scores(None, ["i1"], "目标") == {}
