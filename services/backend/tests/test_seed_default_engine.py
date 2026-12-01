"""默认引擎版本 seed 测试（全能员工引擎 openclaw，published + default）。"""

import pytest

from app.core.config import settings
from app.models.engine_version import EngineVersion
from app.startup.seed import seed_default_engine_version


class FakeResult:
    def __init__(self, *, scalar=None, scalars=None):
        self._scalar = scalar
        self._scalars = scalars or []

    def scalar_one_or_none(self):
        return self._scalar

    def scalar_one(self):
        return self._scalar

    def scalars(self):
        return self

    def all(self):
        return self._scalars


class FakeSession:
    def __init__(self, results):
        self.results = list(results)
        self.added = []
        self.commit_count = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc_info):
        return None

    async def execute(self, _statement):
        if not self.results:
            raise AssertionError("unexpected execute call")
        return self.results.pop(0)

    def add(self, row):
        self.added.append(row)

    async def commit(self):
        self.commit_count += 1


def test_default_engine_tag_setting_default():
    assert settings.DEFAULT_ENGINE_TAG == "v2026.5.20"


@pytest.mark.asyncio
async def test_seed_default_engine_inserts_once():
    # 首次：表中无该版本。execute 调用顺序：1) 存在性 SELECT 2) 清除旧默认 UPDATE
    session = FakeSession([FakeResult(scalar=None), FakeResult()])

    await seed_default_engine_version(lambda: session)

    assert len(session.added) == 1
    row = session.added[0]
    assert isinstance(row, EngineVersion)
    assert row.runtime == "openclaw"
    assert row.image_tag == settings.DEFAULT_ENGINE_TAG
    assert row.version == settings.DEFAULT_ENGINE_TAG.lstrip("v")
    assert row.status == "published"
    assert row.is_default is True
    assert session.commit_count == 1


@pytest.mark.asyncio
async def test_seed_default_engine_idempotent():
    # 幂等：版本已存在时不重复插入、不改默认
    existing = EngineVersion(
        runtime="openclaw",
        version=settings.DEFAULT_ENGINE_TAG.lstrip("v"),
        image_tag=settings.DEFAULT_ENGINE_TAG,
        status="published",
        is_default=True,
    )
    session = FakeSession([FakeResult(scalar=existing)])

    await seed_default_engine_version(lambda: session)

    assert session.added == []
    assert session.commit_count == 0
