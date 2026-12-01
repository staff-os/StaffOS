"""OpenClaw-specific skill installation adapter.

Handles:
- Skill file deployment to .openclaw/skills/{name}/SKILL.md with YAML frontmatter
- tool_allow whitelist management in openclaw.json
- Python script deployment to ~/.staffos/tools/
- Config merging into openclaw.json
- Skill snapshot invalidation and skill change notifications
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING

from app.services.runtime.skill_install_adapter import SkillInstallAdapter
from app.utils.jsonc import (
    deep_merge_config,
    ensure_channel_plugin_integrity,
    ensure_exec_security,
    parse_config_json,
)

if TYPE_CHECKING:
    from app.services.nfs_mount import RemoteFS

logger = logging.getLogger(__name__)


class OpenClawSkillInstallAdapter(SkillInstallAdapter):

    def __init__(
        self,
        config_rel_path: str = ".openclaw/openclaw.json",
        skills_dir_rel: str = ".openclaw/skills",
        skills_extra_dir: str = "/root/.openclaw/skills",
        scripts_dir_rel: str = ".staffos/tools",
    ):
        self._config_path = config_rel_path
        self._skills_dir = skills_dir_rel
        self._skills_extra_dir = skills_extra_dir
        self._scripts_dir = scripts_dir_rel

    async def deploy_skill_files(
        self, fs: RemoteFS, skill_name: str, files: list[dict],
    ) -> None:
        for file_item in files:
            rel_path = file_item["path"]
            content = file_item["content"]
            encoding = file_item.get("encoding")
            full_path = f"{self._skills_dir}/{skill_name}/{rel_path}"
            if encoding == "base64":
                import base64
                await fs.write_binary(full_path, base64.b64decode(content))
            else:
                await fs.write_text(full_path, content)
        await self._ensure_skills_discovery(fs)

    async def deploy_skill_dir(
        self, fs: RemoteFS, skill_name: str, local_dir: Path,
    ) -> None:
        count = await fs.copy_tree(local_dir, f"{self._skills_dir}/{skill_name}")
        await self._ensure_skills_discovery(fs)
        logger.info("OpenClaw: 技能 %s 已整目录下发 %d 个文件", skill_name, count)

    async def allow_tools(self, fs: RemoteFS, tool_names: list[str]) -> None:
        if not tool_names:
            return
        try:
            config = await self._read_config(fs)
        except ValueError:
            logger.warning("allow_tools: openclaw.json 解析失败，跳过 tool_allow 写入")
            return
        tools = config.setdefault("tools", {})
        allow = tools.get("allow", [])
        if not isinstance(allow, list):
            allow = []
        existing_set = set(allow)
        for name in tool_names:
            if name not in existing_set:
                allow.append(name)
                existing_set.add(name)
        tools["allow"] = allow
        await self._write_config(fs, config)

    async def deploy_scripts(self, fs: RemoteFS, scripts: dict[str, str]) -> None:
        if not scripts:
            return
        await fs.mkdir(self._scripts_dir)
        for filename, content in scripts.items():
            await fs.write_text(f"{self._scripts_dir}/{filename}", content)

    async def apply_config(self, fs: RemoteFS, config_patch: dict) -> None:
        if not config_patch:
            return
        try:
            config = await self._read_config(fs)
        except ValueError:
            logger.warning("apply_config: openclaw.json 解析失败，跳过配置合并写入")
            return
        deep_merge_config(config, config_patch)
        await self._write_config(fs, config)

    async def invalidate_cache(self, fs: RemoteFS, skill_name: str, event: str = "installed") -> None:
        from app.services.openclaw_session import (
            inject_skill_change_notification,
            invalidate_skill_snapshots,
        )
        await invalidate_skill_snapshots(fs)
        await inject_skill_change_notification(fs, skill_name, event)

    async def remove_skill(self, fs: RemoteFS, skill_name: str) -> None:
        await fs.remove(f"{self._skills_dir}/{skill_name}")

    async def post_remove_cleanup(self, fs: RemoteFS, skill_name: str) -> None:
        from app.services.openclaw_session import (
            ensure_skills_discovery,
            inject_skill_change_notification,
            invalidate_skill_snapshots,
        )
        await ensure_skills_discovery(fs)
        await invalidate_skill_snapshots(fs)
        await inject_skill_change_notification(fs, skill_name, "uninstalled")

    async def read_disabled_skills(self, fs: RemoteFS) -> list[str]:
        """Skills explicitly switched off via ``skills.entries.<key>.enabled=false``."""
        try:
            config = await self._read_config(fs)
        except ValueError:
            return []
        entries = config.get("skills", {}).get("entries") if isinstance(config, dict) else None
        if not isinstance(entries, dict):
            return []
        return sorted(
            k for k, v in entries.items()
            if isinstance(v, dict) and v.get("enabled") is False
        )

    async def set_disabled_skills(self, fs: RemoteFS, disabled: list[str]) -> bool:
        """Rewrite ``skills.entries`` so exactly *disabled* carry ``enabled=false``.

        Keys dropped from the set lose the ``enabled`` flag (the entry itself is
        removed when nothing else is left), so apiKey/env/config survive a
        toggle. Only writes when openclaw.json already exists.
        """
        disabled_set = {d for d in disabled if isinstance(d, str) and d.strip()}
        raw = await fs.read_text(self._config_path)
        if raw is None:
            return False
        config = parse_config_json(raw) if raw.strip() else {}
        if not isinstance(config, dict):
            raise ValueError("openclaw.json 根节点不是对象")

        skills = config.get("skills") if isinstance(config.get("skills"), dict) else {}
        entries = skills.get("entries") if isinstance(skills.get("entries"), dict) else {}
        for key in list(entries.keys()):
            entry = entries[key]
            if not isinstance(entry, dict) or key in disabled_set:
                continue
            entry.pop("enabled", None)
            if not entry:
                entries.pop(key, None)
        for key in disabled_set:
            entry = entries.get(key)
            if not isinstance(entry, dict):
                entry = {}
            entry["enabled"] = False
            entries[key] = entry

        if entries:
            skills["entries"] = entries
        else:
            skills.pop("entries", None)
        if skills:
            config["skills"] = skills
        else:
            config.pop("skills", None)
        await self._write_config(fs, config)
        return True

    async def _ensure_skills_discovery(self, fs: RemoteFS) -> None:
        try:
            config = await self._read_config(fs)
        except ValueError:
            logger.warning("_ensure_skills_discovery: openclaw.json 解析失败，跳过写入")
            return
        skills = config.setdefault("skills", {})
        load = skills.setdefault("load", {})
        extra_dirs = load.setdefault("extraDirs", [])
        if self._skills_extra_dir not in extra_dirs:
            extra_dirs.append(self._skills_extra_dir)
            await self._write_config(fs, config)

    async def _read_config(self, fs: RemoteFS) -> dict:
        """Read and parse openclaw.json with JSONC fallback.

        Raises ValueError if the file is truly corrupt (not just JSONC).
        """
        raw = await fs.read_text(self._config_path)
        if raw is None:
            return {}
        return parse_config_json(raw)

    async def _write_config(self, fs: RemoteFS, config: dict) -> None:
        ensure_exec_security(config)
        ensure_channel_plugin_integrity(config)
        await fs.write_text(
            self._config_path,
            json.dumps(config, indent=2, ensure_ascii=False),
        )
