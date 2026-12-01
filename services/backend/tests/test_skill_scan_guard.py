"""数据目录不可用时 scan_skills 必须抛错，不能返回空列表。

宿主机数据目录与容器 bind mount 指向不同路径时（存量部署改了 STAFFOS_DATA_DIR
而容器没重建），扫描看到的是一个空目录。早前这里返回 ``[]``，get_instance_skills
就把 installed 的 InstanceSkill 当 stale 软删 —— 技能列表一次访问就被清空，而且
因为 docker compose restart 不重写 compose，这个状态永远不会自愈。
"""

import pytest

# app.core.security 与 app.core.deps 互相 import，谁先进栈谁成环。
import app.core.deps  # noqa: F401
from app.services.nfs_mount import DockerFS, SkillScanError

SKILLS_REL = ".data-agent/skills"


@pytest.fixture
def data_root(tmp_path, monkeypatch):
    """返回实例数据根在宿主机上的路径，此时尚未创建。"""
    import app.services.docker_constants as dc

    monkeypatch.setattr(dc, "DOCKER_DATA_DIR", tmp_path / "instances")
    return tmp_path / "instances" / "inst-1" / "data"


def _fs() -> DockerFS:
    return DockerFS("inst-1", home_prefix=".data-agent")


async def test_missing_data_root_raises(data_root):
    """数据根压根不存在 —— 挂载配错的典型形态。"""
    with pytest.raises(SkillScanError):
        await _fs().scan_skills(SKILLS_REL)


async def test_empty_data_root_raises(data_root):
    """数据根存在但整个是空的 —— 后端曾经在这里 makedirs 出一个空壳。"""
    data_root.mkdir(parents=True)
    with pytest.raises(SkillScanError):
        await _fs().scan_skills(SKILLS_REL)


async def test_populated_root_without_skills_dir_is_empty(data_root):
    """引擎跑过（数据根有配置）但没装过技能 —— 这才是正常的空结果。"""
    data_root.mkdir(parents=True)
    (data_root / "dataagent.json").write_text("{}", encoding="utf-8")

    assert await _fs().scan_skills(SKILLS_REL) == []


async def test_populated_root_scans_skills(data_root):
    skill = data_root / "skills" / "minimax-pdf"
    skill.mkdir(parents=True)
    (data_root / "dataagent.json").write_text("{}", encoding="utf-8")
    (skill / "SKILL.md").write_text("---\nname: minimax-pdf\n---\n", encoding="utf-8")

    items = await _fs().scan_skills(SKILLS_REL)

    assert [i["name"] for i in items] == ["minimax-pdf"]
    assert items[0]["file_count"] == 1


async def test_data_root_is_not_created_by_scanning(data_root):
    """扫描不能把数据目录建出来 —— 那会把挂载错位掩盖成「真的没技能」。"""
    with pytest.raises(SkillScanError):
        await _fs().scan_skills(SKILLS_REL)

    assert not data_root.exists()
