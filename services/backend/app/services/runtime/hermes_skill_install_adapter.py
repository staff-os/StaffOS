"""Hermes-specific skill installation adapter."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from app.services.runtime.skill_install_adapter import SkillInstallAdapter

if TYPE_CHECKING:
    from app.services.nfs_mount import RemoteFS

logger = logging.getLogger(__name__)


class HermesSkillInstallAdapter(SkillInstallAdapter):
    def __init__(
        self,
        skills_dir_rel: str = ".hermes/skills",
        scripts_dir_rel: str = ".hermes/scripts",
        snapshot_rel: str = ".hermes/.skills_prompt_snapshot.json",
        legacy_skills_dir_rel: str = ".staffos/skills",
    ):
        self._skills_dir = skills_dir_rel
        self._scripts_dir = scripts_dir_rel
        self._snapshot_rel = snapshot_rel
        self._legacy_skills_dir = legacy_skills_dir_rel

    async def deploy_skill(
        self,
        fs: RemoteFS,
        skill_name: str,
        content: str,
        description: str = "",
    ) -> None:
        await fs.remove(f"{self._legacy_skills_dir}/{skill_name}")
        content = _normalize_skill_content(content)
        if not content.lstrip().startswith("---"):
            desc = description or f"Skill: {skill_name}"
            content = f"---\nname: {skill_name}\ndescription: {desc}\n---\n\n{content}"

        await fs.mkdir(f"{self._skills_dir}/{skill_name}")
        await fs.write_text(f"{self._skills_dir}/{skill_name}/SKILL.md", content)

    async def deploy_skill_files(
        self, fs: RemoteFS, skill_name: str, files: list[dict],
    ) -> None:
        await fs.remove(f"{self._legacy_skills_dir}/{skill_name}")
        await fs.mkdir(f"{self._skills_dir}/{skill_name}")
        for file_item in files:
            rel_path = file_item["path"]
            content = file_item["content"]
            encoding = file_item.get("encoding")
            full_path = f"{self._skills_dir}/{skill_name}/{rel_path}"
            if encoding == "base64":
                import base64
                await fs.write_binary(full_path, base64.b64decode(content))
            else:
                await fs.write_text(full_path, _normalize_skill_content(content))

    async def allow_tools(self, fs: RemoteFS, tool_names: list[str]) -> None:
        if tool_names:
            logger.info("HermesSkillInstallAdapter: ignoring OpenClaw tool_allow entries: %s", tool_names)

    async def deploy_scripts(self, fs: RemoteFS, scripts: dict[str, str]) -> None:
        if not scripts:
            return
        await fs.mkdir(self._scripts_dir)
        for filename, content in scripts.items():
            await fs.write_text(f"{self._scripts_dir}/{filename}", content)

    async def apply_config(self, fs: RemoteFS, config_patch: dict) -> None:
        if config_patch:
            logger.info(
                "HermesSkillInstallAdapter: ignoring OpenClaw runtime config patch: %s",
                list(config_patch.keys()),
            )

    async def invalidate_cache(self, fs: RemoteFS, skill_name: str, event: str = "installed") -> None:
        await fs.remove(self._snapshot_rel)

    async def remove_skill(self, fs: RemoteFS, skill_name: str) -> None:
        await fs.remove(f"{self._skills_dir}/{skill_name}")
        await fs.remove(f"{self._legacy_skills_dir}/{skill_name}")

    async def post_remove_cleanup(self, fs: RemoteFS, skill_name: str) -> None:
        await fs.remove(self._snapshot_rel)


def _normalize_skill_content(content: str) -> str:
    replacements = (
        ("~/.staffos/tools", "~/.hermes/scripts"),
        ("/root/.staffos/tools", "~/.hermes/scripts"),
        (".staffos/tools", ".hermes/scripts"),
    )
    normalized = content
    for old, new in replacements:
        normalized = normalized.replace(old, new)
    return normalized
