"""Idempotent seed data & runtime补建 — runs on every startup."""

import json
import logging
import os
import secrets

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import settings

logger = logging.getLogger(__name__)


async def run_seed(
    session_factory: async_sessionmaker[AsyncSession],
) -> dict[str, dict[str, str] | None]:
    """Run all seed tasks. Returns dict with 'ce_admin' credentials."""
    await _seed_default_org_and_templates(session_factory)
    await seed_agent_templates(session_factory)
    await _seed_default_registry_configs(session_factory)
    ce_creds = await _seed_initial_admin(session_factory)
    await _ensure_workspace_schedules(session_factory)
    return {"ce_admin": ce_creds}


DEFAULT_REGISTRY_CONFIGS: dict[str, str] = {
    "image_registry": "registry.example.com/staffos/staffos-openclaw",
    "image_registry_hermes": "registry.example.com/staffos/staffos-hermes",
    "image_registry_qwenpaw": "registry.example.com/staffos/staffos-qwenpaw",
    "image_registry_dataagent": "registry.example.com/staffos/staffos-dataagent",
}

LEGACY_REGISTRY_CONFIGS: dict[str, tuple[str, ...]] = {
    "image_registry_hermes": (
        "nousresearch/hermes-agent",
        "legacy-registry.example.com/public/staffos-hermes",
    ),
}

DEFAULT_ENGINE_VERSION_SEEDS: tuple[dict[str, str | bool | None], ...] = (
    {
        "runtime": "hermes",
        "version": "2026.4.23-20260514",
        "image_tag": "v2026.4.23-20260514",
        "status": "published",
        "is_default": True,
        "release_notes": (
            "Hermes 官方 v2026.4.23 基线，StaffOS 于 2026-05-14 打包；"
            "构建 constraints 显式排除 mistralai==2.4.6。"
        ),
    },
    {
        "runtime": "qwenpaw",
        "version": "2.0.1",
        "image_tag": "v2.0.1",
        "status": "published",
        "is_default": True,
        "release_notes": (
            "QwenPaw 2.0.1 正式版基线，内置 staffos 目录插件对接平台 tunnel，"
            "作为平台执行器默认引擎版本。"
        ),
    },
    {
        "runtime": "dataagent",
        "version": "1.4.8",
        "image_tag": "v1.4.8",
        "status": "published",
        "is_default": True,
        "release_notes": (
            "DataAgent1.4.8 基线，派生自上游 data-agent 业务镜像，"
            "内置 staffos IM Adapter 对接平台 tunnel。"
        ),
    },
)


async def _seed_default_registry_configs(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Seed default image registry URLs so tag listing works out-of-the-box.

    Only inserts when a key does NOT exist at all.  If the admin deliberately
    cleared a value (row exists, value=None), we leave it untouched. Legacy
    placeholder values are upgraded to the current runtime-specific defaults.
    """
    from app.models.system_config import SystemConfig

    async with session_factory() as db:
        seeded = 0
        upgraded = 0
        for key, default_value in DEFAULT_REGISTRY_CONFIGS.items():
            row = (await db.execute(
                select(SystemConfig).where(
                    SystemConfig.key == key,
                    SystemConfig.deleted_at.is_(None),
                )
            )).scalar_one_or_none()
            if row is None:
                db.add(SystemConfig(key=key, value=default_value))
                seeded += 1
                continue

            legacy_values = LEGACY_REGISTRY_CONFIGS.get(key, ())
            if row.value in legacy_values:
                row.value = default_value
                upgraded += 1
        if seeded or upgraded:
            await db.commit()
            logger.info(
                "种子数据：已内置 %d 条默认镜像仓库配置，升级 %d 条遗留镜像仓库配置",
                seeded,
                upgraded,
            )


async def _seed_initial_admin(
    session_factory: async_sessionmaker[AsyncSession],
) -> dict[str, str] | None:
    account = settings.INIT_ADMIN_ACCOUNT.strip()
    if not account:
        return None

    from app.models.user import User, UserRole
    from app.services.auth_service import _hash_password

    async with session_factory() as db:
        result = await db.execute(
            select(User).where(User.username == account, User.deleted_at.is_(None))
        )
        admin = result.scalar_one_or_none()

        plain_password: str | None = None

        if admin is not None and not admin.email:
            admin.email = "admin@example.com"
            await db.commit()

        if admin is None:
            plain_password = secrets.token_urlsafe(9)
            admin = User(
                name="Admin",
                username=account,
                email="admin@example.com",
                role=UserRole.admin,
                is_super_admin=True,
                is_active=True,
                must_change_password=True,
                password_hash=_hash_password(plain_password),
            )
            db.add(admin)
            await db.flush()

            await db.commit()
            logger.info("种子数据：已创建 CE 超管用户 [%s]", account)

        elif settings.RESET_ADMIN_PASSWORD:
            plain_password = secrets.token_urlsafe(9)
            admin.password_hash = _hash_password(plain_password)
            admin.must_change_password = True
            await db.commit()
            logger.info("种子数据：已重置超管 [%s] 密码（RESET_ADMIN_PASSWORD=True）", account)

        # 这里曾有一个 ``elif admin.must_change_password`` 分支：只要超管还没改过
        # 初始密码，每次重启都重新随机生成一遍。结果是管理员拿到首启日志里的密码后，
        # 只要期间发生过任何一次重启（升级、扩缩容、宿主机重启），密码就已作废，
        # 表现为一条查不出原因的 401。重置密码改为只走显式的 RESET_ADMIN_PASSWORD。

        if plain_password:
            return {"account": account, "password": plain_password}
        return None


async def _seed_default_org_and_templates(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as db:

        # 确保管理员用户存在（不再创建组织）

        from app.models.workspace_template import WorkspaceTemplate
        preset_names = ["软件研发团队", "内容工作室", "研究实验室", "自媒体内容工作室"]
        preset_files = ["software_team.json", "content_studio.json", "research_lab.json", "content_media_studio.json"]
        for pname, pfile in zip(preset_names, preset_files):
            exists = await db.execute(
                select(WorkspaceTemplate).where(
                    WorkspaceTemplate.name == pname,
                    WorkspaceTemplate.is_preset.is_(True),
                    WorkspaceTemplate.deleted_at.is_(None),
                ).limit(1)
            )
            row = exists.scalar_one_or_none()
            if row is not None:
                # 修补旧版预设的技能关联数据，``agent_specs``
                # 里的技能清单还挂在 ``gene_slugs`` 上，而部署流水线读的是
                # ``skill_slugs`` —— 键对不上时技能装配会静默丢空。只订正键名，
                # 不覆盖用户可能改过的其他字段。
                specs = list(row.agent_specs or [])
                if any("gene_slugs" in (sp or {}) for sp in specs):
                    fixed = []
                    for sp in specs:
                        sp = dict(sp or {})
                        if "gene_slugs" in sp:
                            sp["skill_slugs"] = sp.pop("gene_slugs")
                        fixed.append(sp)
                    row.agent_specs = fixed
                continue
            path = os.path.join(os.path.dirname(__file__), "..", "presets", "workspace_templates", pfile)
            if os.path.exists(path):
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
                t = WorkspaceTemplate(
                    id=str(__import__("uuid").uuid4()),
                    name=data.get("name", pname),
                    description=data.get("description", ""),
                    is_preset=True,
                    topology_snapshot=data.get("topology_snapshot", {}),
                    blackboard_snapshot=data.get("blackboard_snapshot", {}),
                    skill_assignments=data.get("skill_assignments", []),
                    agent_specs=data.get("agent_specs", []),
                    human_specs=data.get("human_specs", []),
                    created_by=None,
                )
                db.add(t)
        await db.commit()
        logger.info("种子数据：预设办公室模板已就绪")


AGENT_TEMPLATE_PRESET_DIR = os.path.join(
    os.path.dirname(__file__), "..", "presets", "agent_templates"
)


def _parse_version(value: str) -> tuple[int, ...]:
    """"1.2.0" -> (1, 2, 0)。非数字段落按 0 处理，保证比较不抛异常。"""
    parts: list[int] = []
    for chunk in str(value or "").split("."):
        try:
            parts.append(int(chunk))
        except ValueError:
            parts.append(0)
    return tuple(parts) or (0,)


def _resolve_persona_refs(raw: dict, base_dir: str) -> dict:
    """把 persona_files 里以 ``@`` 开头的文件引用替换成文件正文。

    约定见 ``app/presets/agent_templates/README.md``：``"@deep_researcher/agents.md"``
    表示读取该 markdown 的内容，不以 ``@`` 开头则视为内容字面量。这样一份人设可以
    被多个引擎复用（qwenpaw 的 PROFILE.md 与 openclaw 的 IDENTITY.md 指向同一份）。
    """
    persona = raw.get("persona_files")
    if not isinstance(persona, dict):
        return raw
    for engine, files in persona.items():
        if not isinstance(files, dict):
            continue
        for filename, value in list(files.items()):
            if not isinstance(value, str) or not value.startswith("@"):
                continue
            rel = value[1:]
            path = os.path.normpath(os.path.join(base_dir, rel))
            if not path.startswith(os.path.normpath(base_dir)):
                raise ValueError(f"人设文件引用越界：{value}")
            with open(path, encoding="utf-8") as f:
                files[filename] = f.read()
            logger.debug("模板人设引用已展开：%s/%s <- %s", engine, filename, rel)
    return raw


def _load_agent_template_presets() -> list:
    """扫描 preset 目录，展开人设引用并按 Spec v1 校验。单个文件出错不影响其余。"""
    from app.schemas.agent_template_spec import AgentTemplateSpec

    base_dir = AGENT_TEMPLATE_PRESET_DIR
    if not os.path.isdir(base_dir):
        return []

    specs = []
    for filename in sorted(os.listdir(base_dir)):
        if not filename.endswith(".json"):
            continue
        path = os.path.join(base_dir, filename)
        try:
            with open(path, encoding="utf-8") as f:
                raw = json.load(f)
            specs.append(AgentTemplateSpec.model_validate(_resolve_persona_refs(raw, base_dir)))
        except Exception as e:
            logger.error("智能体模板预设解析失败，已跳过 %s：%s", filename, e)
    return specs


def _apply_spec_to_template_row(tpl, spec) -> None:
    """把 Spec 的可检索字段拍平到 instance_templates 的列上（列表页不必解 spec）。"""
    tpl.name = spec.identity.name
    tpl.description = spec.identity.description
    tpl.short_description = spec.identity.short_description
    tpl.icon = spec.identity.icon
    tpl.spec = spec.model_dump(mode="json")
    tpl.spec_version = spec.spec_version
    tpl.version = spec.version
    tpl.category = spec.category
    tpl.tags = spec.meta.tags
    tpl.author = spec.meta.author
    tpl.maturity = spec.meta.maturity


async def seed_agent_templates(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """下发平台内置智能体模板（AgentTemplate Spec v1）。

    幂等规则：按 slug 查 —— 不存在则插入；存在且 ``author == "platform"`` 且预设版本
    更高则覆盖；``author != "platform"``（用户已派生改写）一律跳过，不动用户的东西。
    """
    specs = _load_agent_template_presets()
    if not specs:
        return

    from app.models.instance_template import InstanceTemplate, TemplateItem

    async with session_factory() as db:
        inserted = updated = skipped = 0
        for idx, spec in enumerate(specs):
            existing = (
                await db.execute(
                    select(InstanceTemplate).where(
                        InstanceTemplate.slug == spec.slug,
                        InstanceTemplate.deleted_at.is_(None),
                    ).limit(1)
                )
            ).scalar_one_or_none()

            if existing is None:
                tpl = InstanceTemplate(
                    slug=spec.slug,
                    visibility="public",
                    is_published=True,
                    sort_order=idx,
                )
                _apply_spec_to_template_row(tpl, spec)
                db.add(tpl)
                await db.flush()
                inserted += 1
            elif existing.author != "platform":
                skipped += 1
                continue
            elif _parse_version(spec.version) <= _parse_version(existing.version):
                skipped += 1
                continue
            else:
                tpl = existing
                _apply_spec_to_template_row(tpl, spec)
                # 技能清单可能增删，整体重建；软删除旧行，保留审计痕迹
                await db.execute(
                    update(TemplateItem)
                    .where(
                        TemplateItem.template_id == tpl.id,
                        TemplateItem.deleted_at.is_(None),
                    )
                    .values(deleted_at=func.now())
                )
                updated += 1

            for order, skill in enumerate(spec.skills):
                db.add(
                    TemplateItem(
                        template_id=tpl.id,
                        item_type=skill.type,
                        item_slug=skill.slug,
                        sort_order=order,
                    )
                )

        await db.commit()
        logger.info(
            "种子数据：内置智能体模板已就绪（新增 %d / 更新 %d / 跳过 %d）",
            inserted, updated, skipped,
        )


DEFAULT_REQUIRED_SKILL_SLUGS: list[str] = [
    "staffos-blackboard-tools",
    "staffos-workbench-tasks",
    "staffos-performance-reader",
    "staffos-proposals",
    "staffos-skill-discovery",
    "staffos-shared-files",
    "akr-decomposer",
    "capability-evolver",
]


async def seed_default_required_skills(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """补建 ai-employee-basics 这组默认工作技能。

    保护逻辑：仅当 SystemRequiredSkill 一条都没有时才填充。管理员已手动配置过
    （即使只配了 1 个）就整体跳过，不覆盖人工选择。
    """
    from app.models.org_required_skill import SystemRequiredSkill
    from app.models.skill import Skill

    async with session_factory() as db:
        skill_rows = (await db.execute(
            select(Skill.id, Skill.slug).where(
                Skill.slug.in_(DEFAULT_REQUIRED_SKILL_SLUGS),
                Skill.deleted_at.is_(None),
            )
        )).all()
        slug_to_id = {row.slug: row.id for row in skill_rows}

        missing_slugs = set(DEFAULT_REQUIRED_SKILL_SLUGS) - slug_to_id.keys()
        if missing_slugs:
            logger.warning("默认工作技能 seed 跳过缺失的 slug: %s", missing_slugs)

        if not slug_to_id:
            logger.warning("默认工作技能 seed 跳过：skills 表中未找到任何目标技能")
            return

        count = (await db.execute(
            select(func.count()).select_from(SystemRequiredSkill).where(
                SystemRequiredSkill.deleted_at.is_(None),
            )
        )).scalar_one()

        if count > 0:
            logger.info("默认工作技能检查完成：已有 %d 条配置，跳过", count)
            return

        for skill_id in slug_to_id.values():
            db.add(SystemRequiredSkill(skill_id=skill_id))
        await db.commit()
        logger.info("默认工作技能 seed 完成：已添加 %d 个默认技能", len(slug_to_id))


async def _ensure_workspace_schedules(session_factory: async_sessionmaker[AsyncSession]) -> None:
    from app.services.workspace_defaults import (
        DEFAULT_WORKSPACE_SCHEDULE_MESSAGE,
        DEFAULT_WORKSPACE_SCHEDULE_NAME,
        LEGACY_WORKSPACE_SCHEDULE_NAMES,
    )

    async with session_factory() as db:
        from app.models.workspace import Workspace
        from app.models.workspace_schedule import WorkspaceSchedule

        all_ws = (await db.execute(
            select(Workspace).where(Workspace.deleted_at.is_(None))
        )).scalars().all()

        for ws in all_ws:
            existing = (await db.execute(
                select(WorkspaceSchedule).where(
                    WorkspaceSchedule.workspace_id == ws.id,
                    WorkspaceSchedule.name.in_(LEGACY_WORKSPACE_SCHEDULE_NAMES),
                    WorkspaceSchedule.deleted_at.is_(None),
                ).order_by(WorkspaceSchedule.created_at.desc())
            )).scalars().first()
            if existing is None:
                db.add(WorkspaceSchedule(
                    workspace_id=ws.id,
                    name=DEFAULT_WORKSPACE_SCHEDULE_NAME,
                    cron_expr="0 */4 * * *",
                    message_template=DEFAULT_WORKSPACE_SCHEDULE_MESSAGE,
                    is_active=False,
                ))
        await db.commit()
        logger.info("种子数据：已为 %d 个工作区检查/补建定时巡检定时器", len(all_ws))


async def seed_engine_versions(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Populate EngineVersion from built-ins and existing Instance records on first run.

    Only runs when the table is empty — does not overwrite admin choices.
    """
    from app.models.engine_version import EngineVersion
    from app.models.instance import Instance

    async with session_factory() as db:
        count = (await db.execute(
            select(func.count()).select_from(EngineVersion).where(
                EngineVersion.deleted_at.is_(None),
            )
        )).scalar_one()
        if count > 0:
            return

        seeded = 0
        imported = 0
        rows = (await db.execute(
            select(Instance.runtime, Instance.image_version)
            .where(
                Instance.image_version.isnot(None),
                Instance.image_version != "",
                Instance.deleted_at.is_(None),
            )
            .distinct()
        )).all()

        def _version_key(v: str) -> tuple[int, ...]:
            try:
                return tuple(int(x) for x in v.lstrip("v").split("."))
            except ValueError:
                return (0,)

        by_runtime: dict[str, list[tuple[str, str]]] = {}
        for runtime, image_version in rows:
            rt = runtime or "openclaw"
            by_runtime.setdefault(rt, []).append((image_version, image_version))

        for rt, versions in by_runtime.items():
            versions.sort(key=lambda x: _version_key(x[0]), reverse=True)
            for idx, (image_tag, _) in enumerate(versions):
                stripped = image_tag.lstrip("v") if image_tag.startswith("v") else image_tag
                db.add(EngineVersion(
                    runtime=rt,
                    version=stripped,
                    image_tag=image_tag,
                    status="published",
                    is_default=(idx == 0),
                ))
                imported += 1

        for seed in DEFAULT_ENGINE_VERSION_SEEDS:
            runtime = str(seed["runtime"])
            runtime_count = (await db.execute(
                select(func.count()).select_from(EngineVersion).where(
                    EngineVersion.runtime == runtime,
                    EngineVersion.deleted_at.is_(None),
                )
            )).scalar_one()
            if runtime_count > 0:
                continue
            db.add(EngineVersion(**seed))
            seeded += 1

        if imported or seeded:
            await db.commit()
            logger.info(
                "种子数据：导入 %d 个已有实例引擎版本，内置 %d 个默认引擎版本",
                imported,
                seeded,
            )


async def seed_default_engine_version(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """首启幂等内置一条 openclaw（全能员工引擎）默认引擎版本（status=published, is_default=True）。

    仅当该 (runtime, version) 不存在时插入；插入时将其设为该 runtime 唯一默认
    （清除其它 openclaw 默认）。已存在则不改动，不覆盖管理员后续选择。
    """
    from app.models.engine_version import EngineVersion

    image_tag = settings.DEFAULT_ENGINE_TAG.strip()
    if not image_tag:
        return
    version = image_tag.lstrip("v")

    async with session_factory() as db:
        exists = (await db.execute(
            select(EngineVersion).where(
                EngineVersion.runtime == "openclaw",
                EngineVersion.version == version,
                EngineVersion.deleted_at.is_(None),
            ).limit(1)
        )).scalar_one_or_none()
        if exists is not None:
            return

        # 设为唯一默认：先清除其它 openclaw 默认
        await db.execute(
            update(EngineVersion)
            .where(
                EngineVersion.runtime == "openclaw",
                EngineVersion.is_default.is_(True),
                EngineVersion.deleted_at.is_(None),
            )
            .values(is_default=False)
        )
        db.add(EngineVersion(
            runtime="openclaw",
            version=version,
            image_tag=image_tag,
            status="published",
            is_default=True,
            release_notes="首启内置的全能员工引擎默认版本，供初始化向导部署的 AI 员工默认使用。",
        ))
        await db.commit()
        logger.info("种子数据：已内置默认引擎版本 openclaw %s（published, default）", image_tag)
