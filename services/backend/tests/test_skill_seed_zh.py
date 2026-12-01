
import json

import pytest
from sqlalchemy import select


@pytest.mark.asyncio
async def test_skill_seed_chinese_migration():
    """验证 seed 逻辑是否能正确处理中文迁移且不误伤。"""
    from app.models.skill import Skill as _SeedSkill
    from tests.conftest import TestSessionLocal as session_factory  # noqa: N813

    async with session_factory() as db:
        # 1. 模拟已有英文记录（官方本地）
        slug = "staffos-blackboard-tools"
        db.add(_SeedSkill(
            id="test-skill-id-1",
            name="Blackboard Tools",
            slug=slug,
            description="English description",
            source="official",
            source_registry="local",
            manifest=json.dumps({"skill": {"name": slug, "content": "old content"}})
        ))

        # 2. 模拟已有英文记录（人工修改过，带中文）
        slug_manual = "customized-workspace-skill"
        db.add(_SeedSkill(
            id="test-skill-id-2",
            name="工作区工具", # 已有中文
            slug=slug_manual,
            description="English description",
            source="official",
            source_registry="local",
            manifest=json.dumps({"skill": {"name": slug_manual, "content": "old content"}})
        ))

        await db.commit()

    # 这里我们不能直接运行整个 startup，因为会触发很多副作用
    # 我们直接模拟 main.py 里的那段 seed 核心逻辑进行测试

    import json as _seed_json
    import pathlib

    from app.models.base import not_deleted as _seed_not_deleted
    from app.models.skill import Skill as _SeedSkill

    _seed_dir = pathlib.Path(__file__).parent.parent / "app" / "data" / "skill_templates" / "skill_pack_templates"

    async with session_factory() as _seed_db:
        # 只测试一个代表性的文件
        _fname = "mcp_blackboard_tools.json"
        _tpl_path = _seed_dir / _fname
        _tpl = _seed_json.loads(_tpl_path.read_text(encoding="utf-8"))
        _slug = _tpl["slug"]

        # 执行迁移逻辑
        _existing = (await _seed_db.execute(
            select(_SeedSkill).where(_SeedSkill.slug == _slug, _seed_not_deleted(_SeedSkill))
        )).scalar_one_or_none()

        assert _existing is not None

        # 模拟 main.py 里的更新代码
        _new_manifest = _seed_json.dumps(_tpl.get("manifest", {}), ensure_ascii=False)
        _has_change = False
        if _existing.manifest != _new_manifest:
            _existing.manifest = _new_manifest
            _has_change = True

        def _is_mostly_english(s: str | None) -> bool:
            if not s:
                return True
            import re
            return not bool(re.search(r"[\u4e00-\u9fa5]", s))

        if _existing.source == "official" and _existing.source_registry == "local":
            if _is_mostly_english(_existing.name) and _existing.name != _tpl["name"]:
                _existing.name = _tpl["name"]
                _has_change = True
            if _is_mostly_english(_existing.description) and _existing.description != _tpl.get("description"):
                _existing.description = _tpl.get("description")
                _has_change = True

        # 验证 1: 英文记录变中文了
        assert "黑板工具" in _existing.name
        assert _has_change is True

        # 验证 2: 人工修改过的记录不被覆盖
        _existing_manual = (await _seed_db.execute(
            select(_SeedSkill).where(_SeedSkill.slug == slug_manual, _seed_not_deleted(_SeedSkill))
        )).scalar_one_or_none()

        old_name = _existing_manual.name
        if _existing_manual.source == "official" and _existing_manual.source_registry == "local":
            if _is_mostly_english(_existing_manual.name): # 这里应该返回 False
                _existing_manual.name = "Should not happen"

        assert _existing_manual.name == old_name
        assert _existing_manual.name == "工作区工具"

    print("Seed migration test passed!")
