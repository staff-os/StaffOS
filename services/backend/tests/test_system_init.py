"""首启初始化接口与编排测试。"""

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app.core.config import settings
from app.models.org_llm_key import OrgModelProvider
from app.models.system_config import SystemConfig
from app.models.user import User, UserRole
from app.schemas.system_init import SystemInitRequest
from app.services import config_service, system_init_service


def test_system_init_request_requires_provider_and_key():
    req = SystemInitRequest(provider="openai", api_key="sk-xxx")
    assert req.provider == "openai"
    assert req.api_key == "sk-xxx"
    assert req.base_url is None

    with pytest.raises(ValidationError):
        SystemInitRequest(provider="openai")  # 缺 api_key


# ---------------------------------------------------------------------------
# is_initialized / get_init_status 测试
# 使用 FakeSession（fake-session 模式）绕过 setup_db autouse 与 db_session
# fixture 之间的 asyncpg 连接冲突（参见 tests/test_registry_seed_defaults.py）。
# 行为覆盖真实：config_service 的读写逻辑原样执行，仅 DB 层换成内存 dict。
# ---------------------------------------------------------------------------


class _FakeScalar:
    def __init__(self, row):
        self._row = row

    def scalar_one_or_none(self):
        return self._row


class FakeConfigSession:
    """内存版 SystemConfig 存储，兼容 config_service.get_config/set_config。"""

    def __init__(self):
        self._store: dict[str, SystemConfig] = {}
        self.commit_count = 0

    async def execute(self, statement):
        # config_service 按 key 过滤查询，从 where 子句提取 key 后查内存 dict
        key = self._extract_key(statement)
        return _FakeScalar(self._store.get(key))

    def _extract_key(self, statement):
        """从 where 子句提取 key 值，依赖 config_service 形态 SystemConfig.key == key AND deleted_at IS NULL。"""
        try:
            for clause in statement.whereclause.clauses:
                # clause 形如 system_configs.key == 'xxx'
                if hasattr(clause, "right") and hasattr(clause.right, "value"):
                    return clause.right.value
        except Exception:
            pass
        return None

    def add(self, row: SystemConfig):
        self._store[row.key] = row

    async def commit(self):
        self.commit_count += 1

    async def refresh(self, row: SystemConfig):
        pass  # 内存中已是最新值，无需刷新


@pytest.mark.asyncio
async def test_is_initialized_false_by_default():
    db = FakeConfigSession()
    assert await system_init_service.is_initialized(db) is False


@pytest.mark.asyncio
async def test_is_initialized_true_after_flag_set():
    db = FakeConfigSession()
    await config_service.set_config("system_initialized", "true", db)
    assert await system_init_service.is_initialized(db) is True


# ---------------------------------------------------------------------------
# run_initialization 集成测试（真实 DB）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_run_initialization_saves_llm_and_sets_flag_without_docker(db_session, monkeypatch):
    import uuid
    # 准备 seed 超管
    # 先查已有数据（DB 可能有残留），不存在才创建，确保与服务查到的对象一致
    suffix = uuid.uuid4().hex[:8]

    admin = (await db_session.execute(
        select(User).where(
            User.username == settings.INIT_ADMIN_ACCOUNT,
            User.deleted_at.is_(None),
        ).limit(1)
    )).scalar_one_or_none()
    if admin is None:
        admin = User(
            name="Admin", username=settings.INIT_ADMIN_ACCOUNT,
            email=f"admin-{suffix}@example.com", role=UserRole.admin,
            is_super_admin=True, is_active=True,
        )
        db_session.add(admin)
    await db_session.commit()

    # docker 不可用 → 集群/部署跳过
    async def _no_docker():
        return False
    monkeypatch.setattr(system_init_service, "_docker_available", _no_docker)

    req = SystemInitRequest(provider="openai", api_key="sk-test", model="gpt-4o")
    result = await system_init_service.run_initialization(req, db_session)

    assert result.ok is True
    assert result.llm_saved is True
    assert result.cluster_created is False
    assert any("docker" in w.lower() for w in result.warnings)

    # LLM key 已写入（全站按 provider 唯一）；标志已置位
    keys = (await db_session.execute(
        select(OrgModelProvider).where(
            OrgModelProvider.provider == "openai",
            OrgModelProvider.deleted_at.is_(None),
        )
    )).scalars().all()
    assert len(keys) == 1 and keys[0].provider == "openai"
    # 选定模型写入 allowed_models，供 AgentOS/工作台模型列表展示
    assert keys[0].allowed_models == ["gpt-4o"]
    assert await system_init_service.is_initialized(db_session) is True


# ---------------------------------------------------------------------------
# HTTP 集成测试（client fixture，真实 DB，无鉴权端点）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_init_status_and_gated_post(client, db_session, monkeypatch):
    import uuid
    suffix = uuid.uuid4().hex[:8]

    # 确保「未初始化」前置：清掉残留标志
    await config_service.set_config("system_initialized", None, db_session)

    # 准备超管（查已有，不存在才建）
    admin = (await db_session.execute(
        select(User).where(
            User.username == settings.INIT_ADMIN_ACCOUNT,
            User.deleted_at.is_(None),
        ).limit(1)
    )).scalar_one_or_none()
    if admin is None:
        admin = User(
            name="Admin", username=settings.INIT_ADMIN_ACCOUNT,
            email=f"admin-{suffix}@example.com", role=UserRole.admin,
            is_super_admin=True, is_active=True,
        )
        db_session.add(admin)
    await db_session.commit()

    async def _no_docker():
        return False
    monkeypatch.setattr(system_init_service, "_docker_available", _no_docker)

    # status: 未初始化
    r = await client.get("/api/v1/system/init/status")
    assert r.status_code == 200
    assert r.json()["data"]["initialized"] is False

    # 首次提交：成功
    r = await client.post("/api/v1/system/init", json={"provider": "openai", "api_key": "sk-x"})
    assert r.status_code == 200
    assert r.json()["data"]["ok"] is True

    # 再次提交：409 自锁
    r = await client.post("/api/v1/system/init", json={"provider": "openai", "api_key": "sk-x"})
    assert r.status_code == 409

    # 已初始化后，模型列表接口也自锁返回 409
    r = await client.post(
        "/api/v1/system/init/models",
        json={"provider": "openai", "api_key": "sk-x"},
    )
    assert r.status_code == 409
