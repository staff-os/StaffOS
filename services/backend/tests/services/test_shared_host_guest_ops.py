"""共享宿主下客居实例的若干纯逻辑 — agent_key 推导、配置路径、健康判定。

这些点单独看都很小，错了却都是静默的：agent_key 撞上保留字会让引擎拒建；
配置路径写偏一层会让「保存成功」但永远不生效（P2 之前就是这个状态）；
健康判定沿用容器探活会让客居实例一直红着。
"""

from __future__ import annotations

import uuid

import pytest

from app.models.instance import Instance, InstanceStatus
from app.services import deploy_service, instance_health_checker, instance_service
from app.services.runtime.config_adapter import QwenPawConfigAdapter, get_config_adapter


class TestAgentKeyFromSlug:
    def test_normal_slug_passes_through(self):
        assert deploy_service._agent_key_from_slug("sales-bot") == "sales-bot"

    def test_strips_leading_and_trailing_separators(self):
        # QwenPaw 要求首尾必须是字母数字
        assert deploy_service._agent_key_from_slug("-_abc_-") == "abc"

    def test_renames_reserved_default(self):
        """default 是宿主自己那个 agent 的名字，客居抢过去会直接覆盖宿主工作区。"""
        assert deploy_service._agent_key_from_slug("default") == "default-1"

    def test_truncates_to_64(self):
        assert len(deploy_service._agent_key_from_slug("x" * 200)) == 64

    def test_falls_back_when_nothing_valid_remains(self):
        key = deploy_service._agent_key_from_slug("---")
        assert key.startswith("a-")
        assert 2 <= len(key) <= 64

    def test_empty_slug_falls_back(self):
        key = deploy_service._agent_key_from_slug("")
        assert key.startswith("a-")


class TestQwenPawConfigPath:
    """P2 之前渠道配置写的是 .qwenpaw/config.json —— 而引擎只在 agent.json
    缺失时才回落到根配置，agent 启动过一次就一定有 agent.json，所以那些配置
    从未生效过。现在按 agent 落到各自的 agent.json。"""

    def test_config_path_is_per_agent(self):
        adapter = QwenPawConfigAdapter("sales-bot")
        assert adapter._config_rel == ".qwenpaw/workspaces/sales-bot/agent.json"

    def test_default_agent_when_key_absent(self):
        adapter = get_config_adapter("qwenpaw", None)
        assert adapter._config_rel == ".qwenpaw/workspaces/default/agent.json"

    def test_for_agent_derives_new_adapter(self):
        adapter = QwenPawConfigAdapter("sales-bot")
        assert adapter.for_agent("ops-bot")._config_rel.endswith("/ops-bot/agent.json")

    def test_for_agent_is_identity_for_same_key(self):
        adapter = QwenPawConfigAdapter("sales-bot")
        assert adapter.for_agent("sales-bot") is adapter

    def test_single_agent_runtimes_ignore_agent_key(self):
        """openclaw / hermes 一个容器一个 agent，传 agent_key 不该改变行为。"""
        for runtime in ("openclaw", "hermes"):
            assert get_config_adapter(runtime, "whatever") is get_config_adapter(runtime)


class TestGuestHealthCheck:
    """客居实例没有自己的容器：探容器会探到宿主（永远健康）或探空（永远不健康），
    唯一能反映「这个 agent 活着吗」的信号是隧道连接。"""

    @staticmethod
    def _checker():
        return instance_health_checker.InstanceHealthChecker.__new__(
            instance_health_checker.InstanceHealthChecker
        )

    @staticmethod
    def _guest():
        return Instance(
            id="guest-health-1", name="客居", slug="guest-slug",
            runtime="qwenpaw", compute_provider="docker",
            host_instance_id="host-1", agent_key="sales-bot",
            health_status="unknown",
        )

    @pytest.fixture
    def no_grace(self, monkeypatch):
        async def _false(_instance_id, _db):
            return False
        monkeypatch.setattr(
            "app.services.instance_service._in_deploy_grace", _false, raising=True,
        )

    @pytest.fixture
    def connected(self, monkeypatch):
        def _install(instance_ids: set[str]):
            from app.services.tunnel import tunnel_adapter
            monkeypatch.setattr(
                type(tunnel_adapter), "connected_instances",
                property(lambda self: instance_ids),
            )
        return _install

    @pytest.mark.asyncio
    async def test_connected_guest_is_healthy(self, no_grace, connected, db_session):
        guest = self._guest()
        connected({guest.id})
        await self._checker()._check_guest(guest, db_session)
        assert guest.health_status == "healthy"

    @pytest.mark.asyncio
    async def test_disconnected_guest_is_unhealthy(self, no_grace, connected, db_session):
        guest = self._guest()
        connected(set())
        await self._checker()._check_guest(guest, db_session)
        assert guest.health_status == "unhealthy"

    @pytest.mark.asyncio
    async def test_deploy_grace_softens_to_unknown(self, monkeypatch, connected, db_session):
        """刚部署完隧道还没连上来，别让实例先红一下再变绿。"""
        async def _true(_instance_id, _db):
            return True
        monkeypatch.setattr(
            "app.services.instance_service._in_deploy_grace", _true, raising=True,
        )
        guest = self._guest()
        connected(set())
        await self._checker()._check_guest(guest, db_session)
        assert guest.health_status == "unknown"


class TestGuestInstanceDetail:
    """详情页与后台巡检必须同口径，否则列表说绿、详情说红。"""

    @pytest.mark.asyncio
    async def test_detail_uses_tunnel_and_lists_no_pods(
        self, monkeypatch, db_session, test_user_fixture, test_cluster_fixture,
    ):
        host = Instance(
            name="宿主", slug=f"host-{uuid.uuid4().hex[:8]}",
            cluster_id=test_cluster_fixture.id, namespace="test-ns", image_version="v1",
            runtime="qwenpaw", compute_provider="docker",
            status=InstanceStatus.running, created_by=test_user_fixture.id,
        )
        db_session.add(host)
        await db_session.commit()
        await db_session.refresh(host)

        guest = Instance(
            name="客居", slug=f"guest-{uuid.uuid4().hex[:8]}",
            cluster_id=test_cluster_fixture.id, namespace="test-ns", image_version="v1",
            runtime="qwenpaw", compute_provider="docker",
            status=InstanceStatus.running, created_by=test_user_fixture.id,
            host_instance_id=host.id, agent_key="sales-bot", replicas=0,
        )
        db_session.add(guest)
        await db_session.commit()
        await db_session.refresh(guest)

        from app.services.tunnel import tunnel_adapter
        monkeypatch.setattr(
            type(tunnel_adapter), "connected_instances",
            property(lambda self: {guest.id}),
        )
        # 探到 docker 就说明走错了分支：客居的 slug 根本没有对应容器
        def _boom():
            raise AssertionError("客居实例不该去探 Docker 容器")
        monkeypatch.setattr(instance_service, "_get_docker_provider", _boom, raising=True)

        detail = await instance_service.get_instance_detail(guest.id, db_session)

        assert detail.health_status == "healthy"
        assert detail.pods == []
        # 宿主控制台会摊开同宿主所有租户的 agent，客居一律不给链接
        assert detail.endpoint_url is None
