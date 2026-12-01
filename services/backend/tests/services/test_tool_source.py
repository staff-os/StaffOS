"""工具来源分类：工作台的工具卡片按这个结果分别展示。

分类只影响展示，认不出来一律落 BUILTIN —— 但「Shell 命令」这一类必须分得出来：
用户要能一眼看出智能体在机器上执行了什么，混进「内置工具」里就看不见了。
"""

from app.schemas.agent_event import ToolSource
from app.services.tool_source import map_tool_source


def test_kind_wins_over_name():
    """引擎给了 kind 就按 kind 走 —— 它知道工具是怎么注册的，不用靠名字猜。"""
    assert map_tool_source("whatever", "mcp") is ToolSource.MCP
    assert map_tool_source("whatever", "mcp_tool_call") is ToolSource.MCP
    assert map_tool_source("whatever", "skill") is ToolSource.SKILL


def test_plugin_call_kind_falls_through_to_the_name():
    """qwenpaw 把内建工具也走 plugin_call，直接映射成「插件」是错的。"""
    assert map_tool_source("shell", "plugin_call") is ToolSource.SHELL
    assert map_tool_source("read_file", "plugin_call") is ToolSource.BUILTIN


def test_shell_tools_are_their_own_category():
    for name in ("shell", "Bash", "run_shell_command", "shell_wait", "exec"):
        assert map_tool_source(name) is ToolSource.SHELL, name


def test_name_heuristics():
    assert map_tool_source("mcp__github__list_prs") is ToolSource.MCP
    assert map_tool_source("use_skill") is ToolSource.SKILL
    assert map_tool_source("web_search") is ToolSource.BUILTIN
    assert map_tool_source("") is ToolSource.BUILTIN
