"""环境详情的组装。

``to_info`` 是环境接口的主返回路径，三个派生字段都在这里算出来。用假 db 跑，
因为它只需要一次「数一下有几个实例引用」的计数。
"""

from types import SimpleNamespace

import pytest

from app.models.environment import Environment
from app.services import environment_service as es


class _FakeDb:
    """只支持 count 查询，永远返回固定条数。"""

    def __init__(self, count: int = 0):
        self._count = count

    async def execute(self, _stmt):
        return SimpleNamespace(scalar_one=lambda: self._count)


def _env(config: dict, **kw) -> Environment:
    base = dict(
        id="env-1", name="标准环境", description=None,
        config=config, config_hash="hash", status="active",
        org_id=None, created_by="user-1",
    )
    base.update(kw)
    return Environment(**base)


@pytest.mark.asyncio
async def test_info_carries_enforcement_packages_and_ref_count():
    env = _env({
        "type": "cloud",
        "networking": {
            "type": "limited",
            "allowed_hosts": ["api.example.com", "198.51.100.0/24"],
            "allow_package_managers": True,
        },
        "packages": {"pip": ["pandas"]},
    })
    info = await es.to_info(env, _FakeDb(count=3))

    assert info.networking_enforcement is not None
    assert info.networking_enforcement.enforced_cidrs == ["198.51.100.0/24"]
    assert info.networking_enforcement.unenforced_hosts == ["api.example.com"]
    assert info.packages_manifest == [{"manager": "pip", "packages": ["pandas"]}]
    assert info.instance_count == 3


@pytest.mark.asyncio
async def test_self_hosted_info_has_no_packages_section():
    env = _env({"type": "self_hosted", "runtime": "dataagent"})
    info = await es.to_info(env, _FakeDb())
    assert info.packages_manifest == []
    assert info.networking_enforcement is not None
    assert info.networking_enforcement.mode == "unrestricted"


@pytest.mark.asyncio
async def test_unparseable_config_degrades_instead_of_raising():
    # 手改过的脏数据不该让整个列表接口挂掉——少几个派生字段，比 500 好。
    env = _env({"type": "not-a-real-type"})
    info = await es.to_info(env, _FakeDb())
    assert info.networking_enforcement is None
    assert info.packages_manifest == []
    assert info.name == "标准环境"
