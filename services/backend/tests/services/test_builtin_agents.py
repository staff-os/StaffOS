"""内置智能体下发的纯逻辑 —— 已下发清单、待发顺序、宿主规格、宿主隐藏。

钉住的都是「错了不会报错，只会静默走偏」的地方：已下发清单解析失败要当空清单
而不是崩掉整轮下发；通用助手必须排在待发队首（它是统一工作入口的门面）；宿主
规格档位配错要退到一个能用的值而不是让下发停摆；宿主实例绝不能出现在任何选人
列表里。另外把「模板 slug 直接当 agent_key」这条约定钉在预设上——新增模板时
slug 写成引擎不接受的形式，报错会出现在 attach 阶段，离病根很远。

不连 DB：用回放式假会话，可见性那条直接看编译出来的 SQL。
"""

from __future__ import annotations

import json
from types import SimpleNamespace

from sqlalchemy import select

from app.models.instance import Instance
from app.services import builtin_agents, instance_member_service

# 仓库配了 asyncio_mode=auto，async 用例不需要额外标记。


class _Result:
    def __init__(self, rows):
        self._rows = list(rows)

    def scalars(self):
        return self

    def first(self):
        return self._rows[0] if self._rows else None

    def all(self):
        return list(self._rows)


class FakeDB:
    """每次 ``execute`` 都返回同一批行。本文件的用例都只查一种东西。"""

    def __init__(self, rows=()):
        self.rows = list(rows)

    async def execute(self, *_args, **_kwargs):
        return _Result(self.rows)


def _fake_config(monkeypatch, store: dict):
    from app.services import config_service

    async def get_config(key, _db):
        return store.get(key)

    async def set_config(key, value, _db):
        store[key] = value
        return SimpleNamespace(key=key, value=value)

    monkeypatch.setattr(config_service, "get_config", get_config)
    monkeypatch.setattr(config_service, "set_config", set_config)


def _tpl(slug, sort_order=0):
    return SimpleNamespace(slug=slug, sort_order=sort_order, name=slug, version="1.0.0")


class TestProvisionedList:
    """「删了不复活」全靠这份清单，它坏掉的后果是内置员工被反复重建。"""

    async def test_missing_config_is_empty(self, monkeypatch):
        _fake_config(monkeypatch, {})
        assert await builtin_agents._provisioned_slugs(FakeDB()) == []

    async def test_broken_json_degrades_to_empty(self, monkeypatch):
        _fake_config(monkeypatch, {builtin_agents.PROVISIONED_CONFIG_KEY: "not json"})
        assert await builtin_agents._provisioned_slugs(FakeDB()) == []

    async def test_non_list_degrades_to_empty(self, monkeypatch):
        _fake_config(
            monkeypatch,
            {builtin_agents.PROVISIONED_CONFIG_KEY: json.dumps({"a": 1})},
        )
        assert await builtin_agents._provisioned_slugs(FakeDB()) == []

    async def test_non_string_entries_are_dropped(self, monkeypatch):
        _fake_config(
            monkeypatch,
            {builtin_agents.PROVISIONED_CONFIG_KEY: json.dumps(["a", 2, "b"])},
        )
        assert await builtin_agents._provisioned_slugs(FakeDB()) == ["a", "b"]

    async def test_mark_appends_and_is_idempotent(self, monkeypatch):
        store = {builtin_agents.PROVISIONED_CONFIG_KEY: json.dumps(["a"])}
        _fake_config(monkeypatch, store)
        db = FakeDB()

        await builtin_agents._mark_provisioned(db, "a")
        await builtin_agents._mark_provisioned(db, "b")

        assert json.loads(store[builtin_agents.PROVISIONED_CONFIG_KEY]) == ["a", "b"]


class TestListPending:
    async def test_skips_provisioned_and_puts_general_assistant_first(self, monkeypatch):
        """通用助手是统一工作入口的门面，早上线一分钟就早一分钟有人可聊。"""
        _fake_config(monkeypatch, {
            builtin_agents.PROVISIONED_CONFIG_KEY: json.dumps(["office-assistant"]),
        })
        db = FakeDB([
            _tpl("office-assistant", 0),
            _tpl("data-analyst", 1),
            _tpl(builtin_agents.GENERAL_ASSISTANT_TEMPLATE_SLUG, 5),
            _tpl("deep-researcher", 2),
        ])

        assert [t.slug for t in await builtin_agents.list_pending(db)] == [
            builtin_agents.GENERAL_ASSISTANT_TEMPLATE_SLUG,
            "data-analyst",
            "deep-researcher",
        ]

    async def test_all_provisioned_means_nothing_to_do(self, monkeypatch):
        """全部发过就一行不返回 —— 每次后端启动都要走这条早退路径。"""
        _fake_config(monkeypatch, {
            builtin_agents.PROVISIONED_CONFIG_KEY: json.dumps(["office-assistant"]),
        })
        assert await builtin_agents.list_pending(FakeDB([_tpl("office-assistant")])) == []


class TestHostSpec:
    async def test_uses_configured_tier(self, monkeypatch):
        _fake_config(monkeypatch, {})
        from app.core.config import settings
        monkeypatch.setattr(settings, "BUILTIN_AGENTS_HOST_SPEC", "large")

        spec = await builtin_agents._host_spec(FakeDB())

        assert (spec.key, spec.cpu_limit, spec.mem_limit) == ("large", "8000m", "16Gi")

    async def test_unknown_tier_falls_back(self, monkeypatch):
        """档位名配错不该让整轮下发停摆 —— 退到清单最后一档继续。"""
        _fake_config(monkeypatch, {})
        from app.core.config import settings
        monkeypatch.setattr(settings, "BUILTIN_AGENTS_HOST_SPEC", "没有这个档位")

        assert (await builtin_agents._host_spec(FakeDB())).key == "large"

    async def test_admin_override_wins(self, monkeypatch):
        """管理员在系统设置里改过规格预设，宿主要按他改的来。"""
        from app.schemas.spec_preset import SPEC_PRESET_CONFIG_KEY
        _fake_config(monkeypatch, {
            SPEC_PRESET_CONFIG_KEY: json.dumps([
                {"key": "large", "label": "自定义", "cpu": 6, "memory": 12, "storage": 60},
            ]),
        })
        from app.core.config import settings
        monkeypatch.setattr(settings, "BUILTIN_AGENTS_HOST_SPEC", "large")

        spec = await builtin_agents._host_spec(FakeDB())

        assert (spec.cpu_limit, spec.mem_limit, spec.storage) == ("6000m", "12Gi", 60)

    async def test_broken_override_degrades_to_defaults(self, monkeypatch):
        from app.schemas.spec_preset import SPEC_PRESET_CONFIG_KEY
        _fake_config(monkeypatch, {SPEC_PRESET_CONFIG_KEY: "not json"})
        from app.core.config import settings
        monkeypatch.setattr(settings, "BUILTIN_AGENTS_HOST_SPEC", "small")

        assert (await builtin_agents._host_spec(FakeDB())).cpu_limit == "2000m"


def test_accessible_filter_excludes_the_shared_host():
    """宿主只是承载 agent 的壳，没有业务身份，不能出现在任何选人列表里。

    与平台执行器同一条收口：``GET /instances``（AI 员工列表）与
    ``list_bindable_instances``（工作台选人 + 调度候选池）都走它。
    """
    from sqlalchemy.dialects import postgresql

    query = instance_member_service.apply_accessible_filter(
        select(Instance), "user-1", None,
    )
    sql = str(query.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True},
    ))

    assert "is_builtin_host" in sql


class TestPresetsMatchProvisioningRules:
    """下发时的两条硬约定，钉在预设上而不是等 attach 阶段才炸。"""

    @staticmethod
    def _preset_slugs():
        from app.startup.seed import _load_agent_template_presets

        return [s.slug for s in _load_agent_template_presets()]

    def test_general_assistant_preset_exists(self):
        assert builtin_agents.GENERAL_ASSISTANT_TEMPLATE_SLUG in self._preset_slugs()

    def test_every_slug_is_a_valid_agent_key(self):
        """模板 slug 直接充当 QwenPaw 的 agent_key（也是工作区目录名）。"""
        from app.services.runtime.registries.runtime_registry import is_valid_agent_key

        for slug in self._preset_slugs():
            assert is_valid_agent_key(slug), slug

    def test_instance_slug_fits_the_k8s_name_limit(self):
        for slug in self._preset_slugs():
            assert len(f"{builtin_agents.INSTANCE_SLUG_PREFIX}{slug}") <= 63, slug


class TestHealHostLlmConfig:
    """宿主 provider 凭证自愈。

    凭证是容器级的、客居实例一律不写，而宿主那份只在首次认领时写过一次。宿主
    后来被换成 compose 托管的容器（数据目录跟着重建）之后就再也没人补——整个
    宿主上的内置智能体每轮对话都报「运行失败：Internal error」（引擎侧是
    ``No active model configured``）。这里钉两件事：探到缺失要补，探到还在
    不能白补一遍（补发末尾会重启宿主，晃到全部内置智能体）。
    """

    @staticmethod
    def _patch(monkeypatch, hosts, present, synced):
        from contextlib import asynccontextmanager
        from unittest.mock import AsyncMock

        from app.core import deps
        from app.services import llm_config_service

        @asynccontextmanager
        async def _factory():
            yield AsyncMock()

        monkeypatch.setattr(deps, "async_session_factory", _factory)
        monkeypatch.setattr(builtin_agents, "list_hosts", AsyncMock(return_value=hosts))
        monkeypatch.setattr(
            llm_config_service, "qwenpaw_llm_config_present",
            AsyncMock(return_value=present),
        )
        monkeypatch.setattr(llm_config_service, "sync_runtime_llm_config", synced)

    async def test_resyncs_when_providers_missing(self, monkeypatch):
        from unittest.mock import AsyncMock

        from app.models.instance import InstanceStatus

        host = SimpleNamespace(slug="builtin-host-1", status=InstanceStatus.running)
        synced = AsyncMock()
        self._patch(monkeypatch, [host], present=False, synced=synced)

        await builtin_agents._heal_host_llm_config_safe()

        synced.assert_awaited_once()

    async def test_noop_when_providers_present(self, monkeypatch):
        from unittest.mock import AsyncMock

        from app.models.instance import InstanceStatus

        host = SimpleNamespace(slug="builtin-host-1", status=InstanceStatus.running)
        synced = AsyncMock()
        self._patch(monkeypatch, [host], present=True, synced=synced)

        await builtin_agents._heal_host_llm_config_safe()

        synced.assert_not_awaited()

    async def test_skips_host_that_is_not_running(self, monkeypatch):
        from unittest.mock import AsyncMock

        from app.models.instance import InstanceStatus

        host = SimpleNamespace(slug="builtin-host-1", status=InstanceStatus.creating)
        synced = AsyncMock()
        self._patch(monkeypatch, [host], present=False, synced=synced)

        await builtin_agents._heal_host_llm_config_safe()

        synced.assert_not_awaited()

    async def test_never_raises(self, monkeypatch):
        """autoheal 在启动路径上，自愈失败只能记日志，不能拖垮后端启动。"""
        from unittest.mock import AsyncMock

        from app.models.instance import InstanceStatus

        host = SimpleNamespace(slug="builtin-host-1", status=InstanceStatus.running)
        synced = AsyncMock(side_effect=RuntimeError("远端不可写"))
        self._patch(monkeypatch, [host], present=False, synced=synced)

        await builtin_agents._heal_host_llm_config_safe()
