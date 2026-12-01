"""StaffOS bridge plugin entry point for QwenPaw.

Loaded by QwenPaw's PluginLoader (``plugin.json`` -> ``entry.backend``).
Registers the ``staffos`` channel that connects the agent to the
StaffOS workspace tunnel.
"""

from __future__ import annotations

import logging
from typing import Any

from .channel import StaffOSChannel

logger = logging.getLogger("qwenpaw_staffos_bridge")

_CONFIG_FIELDS = [
    {
        "name": "api_url",
        "label": "StaffOS API URL",
        "type": "text",
        "required": False,
        "help": "Defaults to the STAFFOS_API_URL environment variable.",
    },
    {
        "name": "tunnel_url",
        "label": "Tunnel WebSocket URL",
        "type": "text",
        "required": False,
        "help": "Defaults to STAFFOS_TUNNEL_URL, derived from the API URL when empty.",
    },
    {
        "name": "instance_id",
        "label": "Instance ID",
        "type": "text",
        "required": False,
        "help": "Defaults to the STAFFOS_INSTANCE_ID environment variable.",
    },
    {
        "name": "token",
        "label": "Instance Token",
        "type": "password",
        "required": False,
        "help": "Defaults to the STAFFOS_TOKEN environment variable.",
    },
]


class StaffOSBridgePlugin:
    """Plugin definition consumed by QwenPaw's loader (``register(api)``)."""

    def register(self, api: Any) -> None:
        api.register_channel(
            channel_class=StaffOSChannel,
            label="StaffOS",
            description="StaffOS workspace tunnel channel for workbench chat and collaboration.",
            config_fields=_CONFIG_FIELDS,
        )
        logger.info("StaffOS bridge plugin registered channel 'staffos'")

        if hasattr(api, "register_tool"):
            from .tools import register_tools

            register_tools(api)
        else:
            logger.warning(
                "QwenPaw plugin API lacks register_tool; skipping StaffOS workspace tools",
            )


plugin = StaffOSBridgePlugin()
