"""DataAgent-specific skill installation adapter.

DataAgent 按 Anthropic Agent Skills 规范发现技能：用户级技能目录是
``${AGENT_CONFIG_DIR}/skills/<name>/SKILL.md``（见 DataAgent
``src/skills/loadSkillsDir.ts`` 的 ``getSkillDirCommands``）。平台技能库与它同规范，
**SKILL.md 可以原样投放，不需要格式转换**——这是与 openclaw / qwenpaw 最大的差别。

与 qwenpaw 的另一个差别是**没有启停清单**：DataAgent 只按目录存在与否发现技能，
没有 ``skill.json`` 那样的 enabled 开关，所以 ``read_disabled_skills`` /
``set_disabled_skills`` 沿用基类的"无清单"语义，卸载靠删目录。
"""

from __future__ import annotations

import base64
import logging
from typing import TYPE_CHECKING

from app.services.runtime.skill_install_adapter import SkillInstallAdapter

if TYPE_CHECKING:
    from app.services.nfs_mount import RemoteFS

logger = logging.getLogger(__name__)


class DataAgentSkillInstallAdapter(SkillInstallAdapter):
    def __init__(
        self,
        skills_dir_rel: str = ".data-agent/skills",
        scripts_dir_rel: str = ".data-agent/scripts",
    ):
        self._skills_dir = skills_dir_rel
        self._scripts_dir = scripts_dir_rel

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

    async def allow_tools(self, fs: RemoteFS, tool_names: list[str]) -> None:
        if tool_names:
            logger.info(
                "DataAgentSkillInstallAdapter: ignoring OpenClaw tool_allow entries: %s",
                tool_names,
            )

    async def deploy_scripts(self, fs: RemoteFS, scripts: dict[str, str]) -> None:
        if not scripts:
            return
        await fs.mkdir(self._scripts_dir)
        for filename, content in scripts.items():
            await fs.write_text(f"{self._scripts_dir}/{filename}", content)

    async def apply_config(self, fs: RemoteFS, config_patch: dict) -> None:
        if config_patch:
            logger.info(
                "DataAgentSkillInstallAdapter: ignoring OpenClaw runtime config patch: %s",
                list(config_patch.keys()),
            )

    async def invalidate_cache(
        self, fs: RemoteFS, skill_name: str, event: str = "installed",
    ) -> None:
        # DataAgent 的技能发现结果按 cwd memoize 在进程内（loadSkillsDir 的
        # getSkillDirCommands），没有可清的落盘缓存文件——新会话重新发现即可，
        # 因此这里无事可做。
        return

    async def remove_skill(self, fs: RemoteFS, skill_name: str) -> None:
        await fs.remove(f"{self._skills_dir}/{skill_name}")

    async def post_remove_cleanup(self, fs: RemoteFS, skill_name: str) -> None:
        return


def _normalize_skill_content(content: str) -> str:
    """把 OpenClaw 生态技能里的辅助脚本路径改写到 DataAgent 的脚本目录。

    与 hermes / qwenpaw 适配器同样的改写，只是目标目录不同。
    """
    replacements = (
        ("~/.staffos/tools", "~/.data-agent/scripts"),
        ("/root/.staffos/tools", "~/.data-agent/scripts"),
        (".staffos/tools", ".data-agent/scripts"),
    )
    normalized = content
    for old, new in replacements:
        normalized = normalized.replace(old, new)
    return normalized
