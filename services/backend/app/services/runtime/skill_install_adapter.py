"""SkillInstallAdapter -- abstract interface for runtime-specific skill installation logic.

Each AI runtime (e.g. OpenClaw) implements its own adapter to handle:
- Skill file deployment
- Tool availability (e.g. OpenClaw's tool_allow whitelist)
- Python script deployment
- Cache invalidation / hot-reload triggers
- Skill removal on uninstall
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.services.nfs_mount import RemoteFS

logger = logging.getLogger(__name__)


class SkillInstallAdapter(ABC):
    """Runtime-specific skill installation adapter."""

    def for_agent(self, agent_key: str | None) -> SkillInstallAdapter:
        """Return an adapter bound to *agent_key*'s workspace.

        Adapters are registered as singletons on ``RuntimeSpec``, so anything
        agent-scoped has to be derived per call rather than fixed at
        construction. Runtimes without a multi-agent notion (OpenClaw, Hermes)
        keep the default and return themselves.
        """
        return self

    @abstractmethod
    async def deploy_skill_files(
        self, fs: RemoteFS, skill_name: str, files: list[dict],
    ) -> None:
        """Deploy multiple files to the runtime's skill directory.

        Args:
            fs: Remote filesystem handle.
            skill_name: Skill directory name under skills_dir.
            files: List of {path, content} dicts.
        """

    async def deploy_skill(
        self, fs: RemoteFS, skill_name: str, content: str, description: str = "",
    ) -> None:
        """Deploy a single skill file (backward compat wrapper for deploy_skill_files)."""
        if not content.lstrip().startswith("---"):
            desc = description or f"Skill: {skill_name}"
            content = f"---\nname: {skill_name}\ndescription: {desc}\n---\n\n{content}"
        await self.deploy_skill_files(fs, skill_name, [{"path": "SKILL.md", "content": content}])

    async def deploy_skill_dir(
        self, fs: RemoteFS, skill_name: str, local_dir: Path,
    ) -> None:
        """Copy a skill directory from local disk to the runtime, files verbatim.

        Used for builtin skills, whose source of truth is the backend's own
        ``app/data/builtin_skills/<slug>/`` rather than a DB manifest. Runtimes
        override this to add their own post-processing (manifest entry,
        discovery config); the default falls back to reading the directory into
        the ``deploy_skill_files`` contract so adapters need not implement it.
        """
        files: list[dict] = []
        for path in sorted(local_dir.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(local_dir).as_posix()
            try:
                files.append({"path": rel, "content": path.read_text(encoding="utf-8")})
            except (UnicodeDecodeError, ValueError):
                import base64
                files.append({
                    "path": rel,
                    "content": base64.b64encode(path.read_bytes()).decode("ascii"),
                    "encoding": "base64",
                })
        await self.deploy_skill_files(fs, skill_name, files)

    @abstractmethod
    async def allow_tools(self, fs: RemoteFS, tool_names: list[str]) -> None:
        """Make tools immediately available in the runtime (no-op for runtimes without whitelisting)."""

    @abstractmethod
    async def deploy_scripts(self, fs: RemoteFS, scripts: dict[str, str]) -> None:
        """Deploy executable Python scripts to the instance.

        Args:
            fs: Remote filesystem handle.
            scripts: Mapping of filename -> script content.
        """

    @abstractmethod
    async def apply_config(self, fs: RemoteFS, config_patch: dict) -> None:
        """Apply runtime-specific configuration patches."""

    @abstractmethod
    async def invalidate_cache(self, fs: RemoteFS, skill_name: str, event: str = "installed") -> None:
        """Invalidate runtime caches after installation and notify the agent."""

    @abstractmethod
    async def remove_skill(self, fs: RemoteFS, skill_name: str) -> None:
        """Remove a skill on uninstall."""

    @abstractmethod
    async def post_remove_cleanup(self, fs: RemoteFS, skill_name: str) -> None:
        """Post-removal cleanup: cache invalidation and uninstall notification."""

    async def read_disabled_skills(self, fs: RemoteFS) -> list[str]:
        """Return the skill keys the runtime currently treats as disabled.

        Each runtime keeps this state in its own manifest (OpenClaw:
        ``openclaw.json`` skills.entries; QwenPaw: workspace ``skill.json``).
        Runtimes without an enable/disable manifest report none.
        """
        return []

    async def set_disabled_skills(self, fs: RemoteFS, disabled: list[str]) -> bool:
        """Make ``disabled`` the complete disabled set in the runtime manifest.

        Skills missing from the list are switched back on. Returns ``True`` when
        the manifest was written, ``False`` when the runtime keeps no such
        manifest or it does not exist yet (callers decide whether that is an
        error). Raises ``ValueError`` when the manifest exists but is corrupt.
        """
        return False


class _NoopSkillStateAdapter:
    """Skill-state stand-in for runtimes without a skill install adapter."""

    def for_agent(self, agent_key: str | None) -> _NoopSkillStateAdapter:
        return self

    async def read_disabled_skills(self, fs: RemoteFS) -> list[str]:
        return []

    async def set_disabled_skills(self, fs: RemoteFS, disabled: list[str]) -> bool:
        return False


_NOOP_SKILL_STATE_ADAPTER = _NoopSkillStateAdapter()


def skill_state_adapter_for(runtime: str | None, agent_key: str | None = None):
    """技能启停状态的读写入口：清单格式随引擎而异，交给对应适配器。

    ``agent_key`` 只对多 agent 引擎（qwenpaw）有意义，其余引擎忽略。
    """
    from app.services.runtime.registries.runtime_registry import RUNTIME_REGISTRY

    spec = RUNTIME_REGISTRY.get(runtime) if runtime else None
    adapter = spec.skill_install_adapter if spec else None
    if adapter is None:
        logger.warning("runtime=%s 无 skill_install_adapter，技能启停状态按空处理", runtime)
        return _NOOP_SKILL_STATE_ADAPTER
    return adapter.for_agent(agent_key)
