"""QwenPaw-specific skill installation adapter.

QwenPaw discovers skills as directories containing ``SKILL.md`` (frontmatter
``name``/``description``) under the *agent workspace* skills directory
(``~/.qwenpaw/workspaces/<agent>/skills``). Discovery alone does **not**
activate a skill: ``resolve_effective_skills`` only surfaces skills whose entry
in the workspace manifest ``skill.json`` has ``enabled: true`` and a matching
channel. So every deploy must both drop the files and flip the manifest entry
on; every removal must delete the directory and drop the manifest entry.

Skill skills authored for the OpenClaw ecosystem reference ``~/.staffos/tools``
for helper scripts; those references are rewritten to the QwenPaw scripts dir,
matching the Hermes adapter.
"""

from __future__ import annotations

import base64
import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING

from app.services.runtime.skill_install_adapter import SkillInstallAdapter

if TYPE_CHECKING:
    from app.services.nfs_mount import RemoteFS

logger = logging.getLogger(__name__)

_MANIFEST_SCHEMA_VERSION = "workspace-skill-manifest.v1"


class QwenPawSkillInstallAdapter(SkillInstallAdapter):
    def __init__(
        self,
        workspace_rel: str | None = None,
        scripts_dir_rel: str = ".qwenpaw/scripts",
    ):
        from app.services.runtime.registries.runtime_registry import (
            QWENPAW_AGENT_WORKSPACE_REL_TPL,
            render_agent_path,
        )

        # None 时解析为默认 agent 的工作区（``qwenpaw init --defaults`` 建的
        # 那个），与存量单 agent 实例一致。走模板常量而非 agent_workspace_rel_for：
        # 本类的单例是 RuntimeSpec 的构造参数，此刻 qwenpaw 尚未注册，反查注册表
        # 只会静默拿到 openclaw 的回退路径。
        workspace_rel = workspace_rel or render_agent_path(
            QWENPAW_AGENT_WORKSPACE_REL_TPL, None,
        )
        self._workspace_rel = workspace_rel
        self._skills_dir = f"{workspace_rel}/skills"
        self._manifest_rel = f"{workspace_rel}/skill.json"
        self._scripts_dir = scripts_dir_rel

    def for_agent(self, agent_key: str | None) -> QwenPawSkillInstallAdapter:
        """技能目录与启停清单都在 per-agent 的工作区下，按 agent 派生一份。"""
        from app.services.runtime.registries.runtime_registry import (
            QWENPAW_AGENT_WORKSPACE_REL_TPL,
            render_agent_path,
        )

        workspace_rel = render_agent_path(
            QWENPAW_AGENT_WORKSPACE_REL_TPL, agent_key,
        )
        if workspace_rel == self._workspace_rel:
            return self
        return QwenPawSkillInstallAdapter(
            workspace_rel=workspace_rel, scripts_dir_rel=self._scripts_dir,
        )

    async def deploy_skill(
        self,
        fs: RemoteFS,
        skill_name: str,
        content: str,
        description: str = "",
    ) -> None:
        content = _normalize_skill_content(content)
        if not content.lstrip().startswith("---"):
            desc = description or f"Skill: {skill_name}"
            content = f"---\nname: {skill_name}\ndescription: {desc}\n---\n\n{content}"

        await fs.mkdir(f"{self._skills_dir}/{skill_name}")
        await fs.write_text(f"{self._skills_dir}/{skill_name}/SKILL.md", content)
        await self._enable_skill(fs, skill_name)

    async def deploy_skill_files(
        self, fs: RemoteFS, skill_name: str, files: list[dict],
    ) -> None:
        await fs.mkdir(f"{self._skills_dir}/{skill_name}")
        for file_item in files:
            rel_path = file_item["path"]
            content = file_item["content"]
            encoding = file_item.get("encoding")
            full_path = f"{self._skills_dir}/{skill_name}/{rel_path}"
            if encoding == "base64":
                await fs.write_binary(full_path, base64.b64decode(content))
            else:
                await fs.write_text(full_path, _normalize_skill_content(content))
        await self._enable_skill(fs, skill_name)

    async def deploy_skill_dir(
        self, fs: RemoteFS, skill_name: str, local_dir: Path,
    ) -> None:
        skill_root = f"{self._skills_dir}/{skill_name}"
        count = await fs.copy_tree(local_dir, skill_root)
        # Directory copy is verbatim, so the ~/.staffos/tools rewrite that
        # deploy_skill_files does per file is skipped. Builtin skills contain no
        # such reference, but apply it to SKILL.md anyway for OpenClaw-authored
        # skills — a no-op write is avoided by comparing first.
        skill_md = local_dir / "SKILL.md"
        if skill_md.is_file():
            original = skill_md.read_text(encoding="utf-8")
            normalized = _normalize_skill_content(original)
            if normalized != original:
                await fs.write_text(f"{skill_root}/SKILL.md", normalized)
        await self._enable_skill(fs, skill_name)
        logger.info("QwenPaw: 技能 %s 已整目录下发 %d 个文件", skill_name, count)

    async def allow_tools(self, fs: RemoteFS, tool_names: list[str]) -> None:
        if tool_names:
            logger.info("QwenPawSkillInstallAdapter: ignoring OpenClaw tool_allow entries: %s", tool_names)

    async def deploy_scripts(self, fs: RemoteFS, scripts: dict[str, str]) -> None:
        if not scripts:
            return
        await fs.mkdir(self._scripts_dir)
        for filename, content in scripts.items():
            await fs.write_text(f"{self._scripts_dir}/{filename}", content)

    async def apply_config(self, fs: RemoteFS, config_patch: dict) -> None:
        if config_patch:
            logger.info(
                "QwenPawSkillInstallAdapter: ignoring OpenClaw runtime config patch: %s",
                list(config_patch.keys()),
            )

    async def invalidate_cache(self, fs: RemoteFS, skill_name: str, event: str = "installed") -> None:
        # QwenPaw caches the manifest by mtime; deploy/remove already rewrote
        # skill.json, so its mtime changed and the next turn re-reads it.
        return

    async def remove_skill(self, fs: RemoteFS, skill_name: str) -> None:
        await fs.remove(f"{self._skills_dir}/{skill_name}")
        await self._drop_skill(fs, skill_name)

    async def post_remove_cleanup(self, fs: RemoteFS, skill_name: str) -> None:
        return

    async def read_disabled_skills(self, fs: RemoteFS) -> list[str]:
        """Skills present in ``skill.json`` that QwenPaw will not surface.

        ``resolve_effective_skills`` only activates entries with
        ``enabled: true``, so anything else in the manifest counts as disabled.
        """
        manifest = await self._read_manifest(fs)
        skills = manifest.get("skills")
        if not isinstance(skills, dict):
            return []
        return sorted(
            name for name, entry in skills.items()
            if not (isinstance(entry, dict) and entry.get("enabled") is True)
        )

    async def set_disabled_skills(self, fs: RemoteFS, disabled: list[str]) -> bool:
        """Flip ``enabled`` per manifest entry so exactly *disabled* stay off.

        Entries are the installed skills; names absent from the manifest are not
        installed on this instance, so no entry is created for them.
        """
        disabled_set = {d for d in disabled if isinstance(d, str) and d.strip()}
        if await fs.read_text(self._manifest_rel) is None:
            return False
        manifest = await self._read_manifest(fs)
        skills = manifest.get("skills")
        if not isinstance(skills, dict):
            return False
        for name, entry in skills.items():
            if not isinstance(entry, dict):
                continue
            entry["enabled"] = name not in disabled_set
            entry.setdefault("channels", ["all"])
            entry.setdefault("source", "customized")
        await self._write_manifest(fs, manifest)
        return True

    # -- manifest helpers --------------------------------------------------

    async def _read_manifest(self, fs: RemoteFS) -> dict:
        raw = await fs.read_text(self._manifest_rel)
        if raw:
            try:
                data = json.loads(raw)
                if isinstance(data, dict):
                    data.setdefault("skills", {})
                    return data
            except (ValueError, TypeError):
                logger.warning("QwenPaw skill.json unparseable; rebuilding from scratch")
        return {"schema_version": _MANIFEST_SCHEMA_VERSION, "version": 0, "skills": {}}

    async def _write_manifest(self, fs: RemoteFS, manifest: dict) -> None:
        await fs.write_text(
            self._manifest_rel,
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        )

    async def _enable_skill(self, fs: RemoteFS, skill_name: str) -> None:
        manifest = await self._read_manifest(fs)
        skills = manifest.setdefault("skills", {})
        entry = skills.get(skill_name)
        entry = entry if isinstance(entry, dict) else {}
        entry["enabled"] = True
        entry.setdefault("channels", ["all"])
        entry.setdefault("source", "customized")
        skills[skill_name] = entry
        await self._write_manifest(fs, manifest)

    async def _drop_skill(self, fs: RemoteFS, skill_name: str) -> None:
        manifest = await self._read_manifest(fs)
        skills = manifest.get("skills")
        if isinstance(skills, dict) and skill_name in skills:
            skills.pop(skill_name, None)
            await self._write_manifest(fs, manifest)


def _normalize_skill_content(content: str) -> str:
    replacements = (
        ("~/.staffos/tools", "~/.qwenpaw/scripts"),
        ("/root/.staffos/tools", "~/.qwenpaw/scripts"),
        (".staffos/tools", ".qwenpaw/scripts"),
    )
    normalized = content
    for old, new in replacements:
        normalized = normalized.replace(old, new)
    return normalized
