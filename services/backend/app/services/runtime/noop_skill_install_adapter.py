"""No-op skill installation adapter for runtimes that don't yet have specific logic.

Used as a fallback for any runtimes that
haven't implemented their own SkillInstallAdapter yet. Deploys skills and
scripts to generic paths without runtime-specific config management.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from app.services.runtime.skill_install_adapter import SkillInstallAdapter

if TYPE_CHECKING:
    from app.services.nfs_mount import RemoteFS

logger = logging.getLogger(__name__)

SKILLS_DIR_REL = ".staffos/skills"
SCRIPTS_DIR_REL = ".staffos/tools"


class NoopSkillInstallAdapter(SkillInstallAdapter):

    async def deploy_skill_files(
        self, fs: RemoteFS, skill_name: str, files: list[dict],
    ) -> None:
        for file_item in files:
            rel_path = file_item["path"]
            content = file_item["content"]
            encoding = file_item.get("encoding")
            full_path = f"{SKILLS_DIR_REL}/{skill_name}/{rel_path}"
            if encoding == "base64":
                import base64
                await fs.write_binary(full_path, base64.b64decode(content))
            else:
                await fs.write_text(full_path, content)

    async def allow_tools(self, fs: RemoteFS, tool_names: list[str]) -> None:
        if tool_names:
            logger.warning(
                "NoopSkillInstallAdapter: allow_tools(%s) called but no runtime-specific "
                "implementation — tools may not be available to the agent",
                tool_names,
            )

    async def deploy_scripts(self, fs: RemoteFS, scripts: dict[str, str]) -> None:
        if not scripts:
            return
        await fs.mkdir(SCRIPTS_DIR_REL)
        for filename, content in scripts.items():
            await fs.write_text(f"{SCRIPTS_DIR_REL}/{filename}", content)

    async def apply_config(self, fs: RemoteFS, config_patch: dict) -> None:
        if config_patch:
            logger.warning(
                "NoopSkillInstallAdapter: apply_config called but no runtime-specific "
                "implementation — config patch dropped: %s",
                list(config_patch.keys()),
            )

    async def invalidate_cache(self, fs: RemoteFS, skill_name: str, event: str = "installed") -> None:
        logger.debug("NoopSkillInstallAdapter: cache invalidation not implemented for skill=%s", skill_name)

    async def remove_skill(self, fs: RemoteFS, skill_name: str) -> None:
        await fs.remove(f"{SKILLS_DIR_REL}/{skill_name}")

    async def post_remove_cleanup(self, fs: RemoteFS, skill_name: str) -> None:
        logger.debug(
            "NoopSkillInstallAdapter: post_remove_cleanup skipped for skill=%s "
            "(no runtime-specific cleanup logic)",
            skill_name,
        )
