"""DockerFS.copy_tree 必须把技能目录一字不差地搬到实例上。

技能目录里的 README.md、design/、scripts/ 都属于技能内容，早前按清单排除
的做法会让实例上的技能不完整。这里用真实文件验证「原样」这一点。
PodFS.copy_tree 走 tar + kubectl exec，需要集群，不在单测覆盖。
"""

import hashlib
from pathlib import Path

import pytest

# app.core.security 与 app.core.deps 互相 import，谁先进栈谁成环。整套测试跑起来时
# conftest 先加载 app.main 把顺序定住了，这里显式补一行以便单文件运行本测试。
import app.core.deps  # noqa: F401
from app.services.nfs_mount import DockerFS


def _tree_digest(root: Path) -> dict[str, str]:
    """{相对路径: 内容 sha256}，用于逐字节比对两棵目录树。"""
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in root.rglob("*")
        if p.is_file()
    }


@pytest.fixture
def docker_fs(tmp_path, monkeypatch):
    import app.services.docker_constants as dc

    monkeypatch.setattr(dc, "DOCKER_DATA_DIR", tmp_path / "instances")
    return DockerFS("inst-1", home_prefix=".qwenpaw")


@pytest.fixture
def skill_src(tmp_path):
    """仿照 minimax-pdf 的真实结构：根级 README、design/、scripts/、二进制。"""
    src = tmp_path / "minimax-pdf"
    (src / "scripts").mkdir(parents=True)
    (src / "design").mkdir()
    (src / "SKILL.md").write_text("---\nname: minimax-pdf\n---\n", encoding="utf-8")
    (src / "README.md").write_text("# minimax-pdf\n", encoding="utf-8")
    (src / "design" / "design.md").write_text("# design tokens\n", encoding="utf-8")
    (src / "scripts" / "make.sh").write_text("#!/usr/bin/env bash\necho ok\n", encoding="utf-8")
    (src / "scripts" / "cover.py").write_text("print('cover')\n", encoding="utf-8")
    (src / "scripts" / "logo.bin").write_bytes(bytes(range(256)))
    return src


async def test_copy_tree_reproduces_source_exactly(docker_fs, skill_src):
    dest_rel = ".qwenpaw/workspaces/default/skills/minimax-pdf"

    count = await docker_fs.copy_tree(skill_src, dest_rel)

    dest = docker_fs._resolve(dest_rel)
    assert _tree_digest(dest) == _tree_digest(skill_src)
    assert count == 6


async def test_copy_tree_keeps_previously_excluded_files(docker_fs, skill_src):
    """README.md 与 design/ 曾被排除清单过滤掉，现在必须到位。"""
    dest_rel = ".qwenpaw/workspaces/default/skills/minimax-pdf"

    await docker_fs.copy_tree(skill_src, dest_rel)

    dest = docker_fs._resolve(dest_rel)
    assert (dest / "README.md").is_file()
    assert (dest / "design" / "design.md").is_file()
    assert (dest / "scripts" / "make.sh").is_file()


async def test_copy_tree_preserves_binary_content(docker_fs, skill_src):
    dest_rel = ".qwenpaw/workspaces/default/skills/minimax-pdf"

    await docker_fs.copy_tree(skill_src, dest_rel)

    dest = docker_fs._resolve(dest_rel)
    assert (dest / "scripts" / "logo.bin").read_bytes() == bytes(range(256))


async def test_copy_tree_drops_stale_files(docker_fs, skill_src):
    """源里删掉的文件不能在实例上残留，否则技能目录与源不再一致。"""
    dest_rel = ".qwenpaw/workspaces/default/skills/minimax-pdf"
    dest = docker_fs._resolve(dest_rel)
    dest.mkdir(parents=True)
    (dest / "old_script.py").write_text("stale\n", encoding="utf-8")

    await docker_fs.copy_tree(skill_src, dest_rel)

    assert not (dest / "old_script.py").exists()
    assert _tree_digest(dest) == _tree_digest(skill_src)


async def test_copy_tree_is_idempotent(docker_fs, skill_src):
    dest_rel = ".qwenpaw/workspaces/default/skills/minimax-pdf"

    await docker_fs.copy_tree(skill_src, dest_rel)
    await docker_fs.copy_tree(skill_src, dest_rel)

    assert _tree_digest(docker_fs._resolve(dest_rel)) == _tree_digest(skill_src)
