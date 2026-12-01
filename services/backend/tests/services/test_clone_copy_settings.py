"""克隆时 DB 侧配置的复制 — backup_service._copy_agent_settings / _copy_installed_skills。

MCP 配置与技能安装记录只存在平台 DB 里（都不下发到运行时配置文件），备份恢复
带不过去，不显式复制副本就是空的。技能记录必须在部署管道装完内置技能之后按差集
补，否则会撞上 uq_instance_skill_active。
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.models.instance_mcp_server import InstanceMcpServer
from app.models.skill import InstanceSkill, InstanceSkillStatus
from app.services import backup_service


class _FakeResult:
    def __init__(self, items):
        self._items = items

    def scalars(self):
        return self

    def all(self):
        return self._items


class _FakeDB:
    """按调用顺序吐出预置查询结果，记录 add 进来的对象。"""

    def __init__(self, results):
        self.results = list(results)
        self.added: list = []
        self.rolled_back = False

    async def execute(self, _stmt):
        return _FakeResult(self.results.pop(0))

    def add(self, obj):
        self.added.append(obj)

    async def commit(self):
        pass

    async def rollback(self):
        self.rolled_back = True


def _instance(iid: str, **kw) -> SimpleNamespace:
    base = dict(
        id=iid, created_by="user-1",
        agent_label=None, agent_description=None, agent_style=None,
        agent_avatar_url=None, agent_theme_color=None, llm_providers=None,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _mcp_row(
    name: str, *, env=None, headers=None, is_active: bool = True,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=f"mcp-{name}", name=name, transport="stdio", command="npx",
        url=None, args=["-y", name], env=env, headers=headers,
        is_active=is_active, source="manual", source_gene_id=None,
    )


def _gene_row(skill_id: str) -> SimpleNamespace:
    return SimpleNamespace(
        skill_id=skill_id, genome_id="genome-1",
        status=InstanceSkillStatus.installed,
        installed_version="1.2.0", learning_output="学习产出",
        config_snapshot='{"k":1}', agent_self_eval=4.5, usage_count=42,
        variant_published=True,
        installed_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )


@pytest.mark.asyncio
async def test_copy_agent_settings_copies_mcp_servers():
    src, dst = _instance("src", agent_label="研究员"), _instance("dst")
    db = _FakeDB([
        [],  # provider_configs
        [
            _mcp_row("fetch", env={"TOKEN": "T1"}, headers={"Authorization": "Bearer T2"}),
            _mcp_row("db", is_active=False),
        ],
        [],  # linked_kbs
    ])

    await backup_service._copy_agent_settings(
        src, dst, db, actor=SimpleNamespace(id="user-1"),
    )

    mcps = {m.name: m for m in db.added if isinstance(m, InstanceMcpServer)}
    assert set(mcps) == {"fetch", "db"}
    fetch = mcps["fetch"]
    assert fetch.instance_id == "dst"
    assert (fetch.transport, fetch.command, fetch.args) == ("stdio", "npx", ["-y", "fetch"])
    # env 里的凭证跟着复制：同类凭证在工作目录里已随备份整包过去，
    # 单独留空只会让副本的 MCP 连不上
    assert fetch.env == {"TOKEN": "T1"}
    # 请求头同理：HTTP/SSE 的鉴权 token 不跟着复制，副本就连不上
    assert fetch.headers == {"Authorization": "Bearer T2"}
    assert mcps["db"].is_active is False, "停用状态必须保留"


@pytest.mark.asyncio
async def test_copy_agent_settings_reports_skipped_kbs(monkeypatch):
    """两道权限过滤仍然生效，且被跳过的库要回传给调用方展示。

    原本还有一道「跨组织」过滤，去掉组织维度后不复存在。
    """
    from app.services.knowledge import permissions

    async def _deny_kb_x(_db, kb, _actor):
        return kb.id != "kb-nx"

    monkeypatch.setattr(permissions, "can_read_kb", _deny_kb_x, raising=True)

    kb_ok = SimpleNamespace(
        id="kb-ok", name="产品手册", visibility="global", created_by="other",
    )
    kb_private = SimpleNamespace(
        id="kb-p", name="我的笔记", visibility="private", created_by="other",
    )
    kb_no_perm = SimpleNamespace(
        id="kb-nx", name="受限库", visibility="global", created_by="other",
    )
    db = _FakeDB([[], [], [kb_ok, kb_private, kb_no_perm]])

    skipped = await backup_service._copy_agent_settings(
        _instance("src"), _instance("dst"), db, actor=SimpleNamespace(id="user-1"),
    )

    links = [o for o in db.added if type(o).__name__ == "KnowledgeBaseAgent"]
    assert [link.kb_id for link in links] == ["kb-ok"], "他人的私人库不能借克隆授权出去"
    assert [(s["id"], s["reason"]) for s in skipped] == [
        ("kb-p", "private"),
        ("kb-nx", "no_permission"),
    ]
    assert {s["name"] for s in skipped} == {"我的笔记", "受限库"}, "前端要按名字展示"


@pytest.mark.asyncio
async def test_copy_installed_skills_only_fills_the_gap():
    db = _FakeDB([
        ["skill-builtin"],                          # 副本已有：部署管道装的内置技能
        [_gene_row("skill-builtin"), _gene_row("skill-x")],
    ])

    await backup_service._copy_installed_skills("src", "dst", db)

    added = [g for g in db.added if isinstance(g, InstanceSkill)]
    assert len(added) == 1, "已存在的技能重复插入会撞 uq_instance_skill_active"
    skill = added[0]
    assert (skill.skill_id, skill.instance_id) == ("skill-x", "dst")
    assert skill.status == InstanceSkillStatus.installed
    assert skill.installed_version == "1.2.0"
    assert skill.config_snapshot == '{"k":1}'
    assert skill.learning_output == "学习产出"
    # 使用统计属于源实例自己，副本从零开始（未显式赋值，落库时走列默认值）
    assert getattr(skill, "usage_count", None) in (0, None)
    assert getattr(skill, "agent_self_eval", None) is None
    assert getattr(skill, "variant_published", None) in (False, None)


@pytest.mark.asyncio
async def test_copy_installed_skills_survives_db_error():
    """补技能失败不该让已经部署出来的副本整单判失败。"""

    class _BoomDB(_FakeDB):
        async def execute(self, _stmt):
            raise RuntimeError("连接断开")

    db = _BoomDB([])

    await backup_service._copy_installed_skills("src", "dst", db)

    assert db.rolled_back is True


@pytest.mark.asyncio
async def test_mark_clone_restore_failed_writes_deploy_record(monkeypatch):
    """恢复在部署管道之后，SSE 已经推过成功并结束，失败只能靠部署记录传达。"""
    import contextlib

    from app.core import deps
    from app.models.deploy_record import DeployStatus

    record = SimpleNamespace(
        id="dep-1", status=DeployStatus.success, message=None, finished_at=None,
    )
    committed = False

    class _RecordDB:
        async def execute(self, _stmt):
            return SimpleNamespace(scalar_one_or_none=lambda: record)

        async def commit(self):
            nonlocal committed
            committed = True

    @contextlib.asynccontextmanager
    async def _factory():
        yield _RecordDB()

    monkeypatch.setattr(deps, "async_session_factory", _factory, raising=True)

    await backup_service._mark_clone_restore_failed("dep-1", "数据恢复失败：连接超时")

    assert record.status == DeployStatus.failed
    assert "数据恢复失败" in record.message
    assert record.finished_at is not None
    assert committed is True


@pytest.mark.asyncio
async def test_mark_clone_restore_failed_tolerates_missing_record(monkeypatch):
    import contextlib

    from app.core import deps

    class _EmptyDB:
        async def execute(self, _stmt):
            return SimpleNamespace(scalar_one_or_none=lambda: None)

        async def commit(self):
            raise AssertionError("记录不存在时不该提交")

    @contextlib.asynccontextmanager
    async def _factory():
        yield _EmptyDB()

    monkeypatch.setattr(deps, "async_session_factory", _factory, raising=True)

    await backup_service._mark_clone_restore_failed("missing", "x")
