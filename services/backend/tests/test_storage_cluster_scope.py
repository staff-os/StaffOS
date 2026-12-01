from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.api.storage import _resolve_storage_cluster
from app.core.exceptions import BadRequestError, NotFoundError
from app.models import Base
from app.models.cluster import Cluster
from app.models.user import User
from tests.conftest import TEST_DATABASE_URL  # 受 TEST_DATABASE_URL 环境变量覆盖

engine = create_async_engine(TEST_DATABASE_URL, echo=False)
TestSessionLocal = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


@pytest.fixture(scope="module", autouse=True)
async def setup_db():
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    except Exception:
        yield False
        return

    yield True

    # 不能用 drop_all：instances / projects / workspaces 之间的外键成环，SQLAlchemy
    # 排不出删除顺序。与 conftest 同口径，整个 schema 推倒重建。
    async with engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))


async def _seed_clusters(db: AsyncSession) -> tuple[str, str]:
    """种两个可用集群 —— 多于一个时 _resolve_storage_cluster 必须要求显式指定。"""
    suffix = uuid4().hex[:8]
    user = User(
        id=f"user-storage-scope-{suffix}",
        name="Storage Scope User",
        email=f"storage-scope-{suffix}@example.com",
        username=f"storage-scope-{suffix}",
        password_hash="x",
    )
    db.add(user)

    cluster_a = Cluster(
        id=f"cluster-storage-a-{suffix}",
        # 集群名唯一索引去掉组织维度后是全站唯一，同模块多个用例得错开名字。
        name=f"Cluster A {suffix}",
        created_by=user.id,
        compute_provider="k8s",
        status="connected",
    )
    cluster_b = Cluster(
        id=f"cluster-storage-b-{suffix}",
        name=f"Cluster B {suffix}",
        created_by=user.id,
        compute_provider="k8s",
        status="connected",
    )
    db.add_all([cluster_a, cluster_b])
    await db.commit()
    return cluster_a.id, f"cluster-storage-missing-{suffix}"


@pytest.mark.asyncio
async def test_resolve_storage_cluster_requires_explicit_cluster_when_multiple(setup_db):
    if not setup_db:
        pytest.skip("test database unavailable")

    async with TestSessionLocal() as db:
        await _seed_clusters(db)

        with pytest.raises(BadRequestError) as exc:
            await _resolve_storage_cluster(db, None)

        assert exc.value.message_key == "errors.cluster.id_required"


@pytest.mark.asyncio
async def test_resolve_storage_cluster_filters_by_cluster_id(setup_db):
    if not setup_db:
        pytest.skip("test database unavailable")

    async with TestSessionLocal() as db:
        cluster_id, missing_cluster_id = await _seed_clusters(db)

        cluster = await _resolve_storage_cluster(db, cluster_id)

        assert cluster is not None
        assert cluster.id == cluster_id

        with pytest.raises(NotFoundError) as exc:
            await _resolve_storage_cluster(db, missing_cluster_id)

        assert exc.value.message_key == "errors.cluster.not_found"
