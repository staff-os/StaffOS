"""工具调用来源分类：把引擎给的工具名/类型归到工作台的四类展示标签。

工作台的工具卡片按来源分别展示（内置工具 / 技能 / MCP / Shell 命令 / 插件），
三条引擎链路的原始信息各不相同：

- openclaw 直传 agent-event，事件里带 ``kind``；
- qwenpaw bridge 的 ``chat.response.tool`` 帧带 ``kind``（由引擎消息类型
  ``plugin_call`` / ``mcp_tool_call`` / ``function_call`` 推出）；
- hermes 与老版本 bridge 什么都不带。

所以这里以 ``kind`` 为准、工具名为兜底，任何一条链路都别再各写一份启发式：
分类只影响卡片上的标签，认不出来时统一落到 ``BUILTIN``，不影响功能。
"""

from __future__ import annotations

from typing import Any

from app.schemas.agent_event import ToolSource

# Shell/终端类工具：各引擎叫法不同，统一识别成「Shell 命令」。执行命令这件事
# 用户最需要一眼认出来（要判断智能体到底动了什么），不能和普通内置工具混在一起。
SHELL_TOOL_NAMES = frozenset({
    "shell", "bash", "sh", "zsh", "powershell", "cmd",
    "exec", "execute", "execute_command", "run_command", "run_shell_command",
    "terminal", "shell_command", "shell_exec", "local_shell",
})

# 名称片段兜底：带这些词的工具名按 Shell 处理（如 ``shell_wait``）。
_SHELL_NAME_HINTS = ("shell", "bash", "terminal")

# 引擎侧消息类型 / 事件 kind -> 展示来源。
_KIND_MAP = {
    "mcp": ToolSource.MCP,
    "mcp_tool_call": ToolSource.MCP,
    "skill": ToolSource.SKILL,
    "plugin": ToolSource.PLUGIN,
    "shell": ToolSource.SHELL,
    "builtin": ToolSource.BUILTIN,
    "function_call": ToolSource.BUILTIN,
    # qwenpaw 把内建工具也走 plugin_call 消息，真正的插件由名字再区分，
    # 所以这里不能直接映射到 PLUGIN。
    "plugin_call": None,
}


def map_tool_source(name: str, kind: Any = None) -> ToolSource:
    """按工具名与引擎给的 ``kind`` 判定来源标签。

    ``kind`` 优先（引擎自己知道工具是怎么注册的），拿不到时退回工具名启发式。
    """
    lname = (name or "").lower()
    kname = str(kind or "").lower()

    mapped = _KIND_MAP.get(kname)
    if mapped is not None:
        return mapped

    if lname in SHELL_TOOL_NAMES or any(h in lname for h in _SHELL_NAME_HINTS):
        return ToolSource.SHELL
    if lname.startswith("mcp__") or "mcp" in lname:
        return ToolSource.MCP
    if "skill" in lname:
        return ToolSource.SKILL
    if "plugin" in lname:
        return ToolSource.PLUGIN
    return ToolSource.BUILTIN


__all__ = ["map_tool_source", "SHELL_TOOL_NAMES"]
