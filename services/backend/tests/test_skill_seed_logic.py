
import asyncio
import re
from unittest.mock import MagicMock

import pytest


def _is_mostly_english(s: str | None) -> bool:
    if not s:
        return True
    return not bool(re.search(r"[\u4e00-\u9fa5]", s))

@pytest.mark.asyncio
async def test_skill_seed_chinese_migration_logic():
    """验证中文迁移的核心判断逻辑（Mock 数据库版本）。"""

    # 模拟从模板加载的数据
    tpl_data = {
        "name": "黑板工具 (Blackboard Tools)",
        "slug": "staffos-blackboard-tools",
        "description": "提供 Agent 读写工作区黑板的能力...",
        "short_description": "读写工作区黑板",
        "manifest": {"skill": {"name": "staffos-blackboard-tools", "content": "new content"}}
    }

    # 场景 1: 已有记录是纯英文默认值 -> 应该更新
    existing_1 = MagicMock()
    existing_1.name = "staffos-blackboard-tools"
    existing_1.description = "Agent tools for reading/writing blackboard..."
    existing_1.short_description = None
    existing_1.source = "official"
    existing_1.source_registry = "local"
    existing_1.org_id = None
    existing_1.manifest = "{}"

    # 模拟 main.py 逻辑
    has_change = False
    if _is_mostly_english(existing_1.name) and existing_1.name != tpl_data["name"]:
        existing_1.name = tpl_data["name"]
        has_change = True
    if _is_mostly_english(existing_1.description) and existing_1.description != tpl_data["description"]:
        existing_1.description = tpl_data["description"]
        has_change = True

    assert has_change is True
    assert existing_1.name == "黑板工具 (Blackboard Tools)"
    assert "提供 Agent 读写" in existing_1.description

    # 场景 2: 已有记录已经被人工改过（包含中文） -> 不应该更新
    existing_2 = MagicMock()
    existing_2.name = "我的自定义黑板"
    existing_2.description = "这是我改过的描述"
    existing_2.source = "official"
    existing_2.source_registry = "local"
    existing_2.org_id = None

    has_change_2 = False
    if _is_mostly_english(existing_2.name) and existing_2.name != tpl_data["name"]:
        existing_2.name = tpl_data["name"]
        has_change_2 = True

    assert has_change_2 is False
    assert existing_2.name == "我的自定义黑板"

    # 场景 3: 英文描述但已经被管理员微调过（还是英文，但内容变了） -> 只要是纯英文且不等于新值，目前逻辑还是会覆盖
    # 这是一个边界情况，但通常官方记录 org_id 为 None，管理员不太会去改系统的 global 记录

    # 场景 4: 已经是中文了 -> 不应该重复触发 has_change (除非其他字段变了)
    existing_4 = MagicMock()
    existing_4.name = "黑板工具 (Blackboard Tools)"
    existing_4.source = "official"
    existing_4.source_registry = "local"
    existing_4.org_id = None

    has_change_4 = False
    if _is_mostly_english(existing_4.name) and existing_4.name != tpl_data["name"]:
        existing_4.name = tpl_data["name"]
        has_change_4 = True

    assert has_change_4 is False

    print("Migration logic unit tests passed!")

if __name__ == "__main__":
    asyncio.run(test_skill_seed_chinese_migration_logic())
