"""智能体模板应用服务 —— 把 AgentTemplate Spec 落到一个具体实例上。

两个入口：

- ``preflight``：创建前的就绪检查。只有「引擎不兼容」「required 技能缺失」两类判 fail，
  其余一律 warning 并继续 —— 缺一个可选技能不该拦住用户建智能体。
  配额与集群连通性由 ``deploy_service`` 既有的部署预检负责，这里不重复做。
- ``apply_spec_to_instance``：部署流水线在实例就绪、技能装完、重启之后调用，
  写人设字段、人设 markdown、内置工具禁用集、MCP、知识库关联。

Spec 定义见 ``app/schemas/agent_template_spec.py``，设计文档 ``docs/智能体模板系统设计.md``。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import not_deleted
from app.schemas.agent_template_spec import AgentTemplateSpec
from app.schemas.deploy import PrecheckItem

logger = logging.getLogger(__name__)

# 人设字段只填空、不覆盖：向导已用 spec 预填过表单，用户在表单里改成什么就是什么，
# 应用阶段再覆盖一遍等于把用户的修改冲掉。人设 markdown 则必须覆盖，见下方注释。
_IDENTITY_FIELDS = (
    ("name", "agent_display_name"),
    ("label", "agent_label"),
    ("description", "agent_description"),
    ("style", "agent_style"),
    ("theme_color", "agent_theme_color"),
    ("avatar_url", "agent_avatar_url"),
)


def load_spec(tpl: Any) -> AgentTemplateSpec | None:
    """解析 ``instance_templates.spec``。旧版模板（spec 为空）返回 None。"""
    raw = getattr(tpl, "spec", None)
    if not raw:
        return None
    try:
        return AgentTemplateSpec.model_validate(raw)
    except Exception as e:
        logger.warning("模板 spec 解析失败 template=%s：%s", getattr(tpl, "slug", "?"), e)
        return None


async def load_spec_by_template_id(
    db: AsyncSession, template_id: str,
) -> AgentTemplateSpec | None:
    from app.models.instance_template import InstanceTemplate

    tpl = (
        await db.execute(
            select(InstanceTemplate).where(
                InstanceTemplate.id == template_id,
                not_deleted(InstanceTemplate),
            ).limit(1)
        )
    ).scalar_one_or_none()
    if tpl is None:
        return None
    return load_spec(tpl)


# ── 预检 ────────────────────────────────────────────


async def _existing_skill_slugs(db: AsyncSession, spec: AgentTemplateSpec) -> set[str]:
    """一次查询模板引用的技能是否存在。"""
    from app.models.skill import Skill

    skill_slugs = {s.slug for s in spec.skills if s.type == "skill"}

    found: set[str] = set()
    if skill_slugs:
        rows = await db.execute(
            select(Skill.slug).where(Skill.slug.in_(skill_slugs), not_deleted(Skill))
        )
        found |= {r[0] for r in rows.all()}
    return found


async def preflight(
    db: AsyncSession,
    spec: AgentTemplateSpec,
    *,
    runtime: str | None = None,
    spec_key: str | None = None,
) -> list[PrecheckItem]:
    """模板就绪检查。``runtime`` / ``spec_key`` 传用户在向导里已选的值，未选则按 spec 推荐值。"""
    items: list[PrecheckItem] = []

    chosen_runtime = runtime or spec.runtime.preferred
    if chosen_runtime not in spec.runtime.compatible:
        items.append(PrecheckItem(
            name="工作引擎",
            status="fail",
            message=f"模板不支持 {chosen_runtime}，可用引擎：{', '.join(spec.runtime.compatible)}",
        ))
    else:
        items.append(PrecheckItem(
            name="工作引擎", status="pass", message=f"{chosen_runtime} 兼容",
        ))

    if not spec.persona_files_for(chosen_runtime):
        items.append(PrecheckItem(
            name="人设",
            status="warning",
            message=f"模板未为 {chosen_runtime} 提供人设文件，将只写入身份字段",
        ))

    found = await _existing_skill_slugs(db, spec)
    missing_required = [s for s in spec.skills if s.required and s.slug not in found]
    missing_optional = [s for s in spec.skills if not s.required and s.slug not in found]
    ready_count = len(spec.skills) - len(missing_required) - len(missing_optional)

    if missing_required:
        items.append(PrecheckItem(
            name="必备技能",
            status="fail",
            message="技能库中缺少：" + "、".join(s.slug for s in missing_required),
        ))
    else:
        items.append(PrecheckItem(
            name="必备技能",
            status="pass",
            message=f"{len(spec.required_skill_slugs())} 个必备技能就绪",
        ))

    for skill in missing_optional:
        items.append(PrecheckItem(
            name=f"可选技能 {skill.slug}",
            status="warning",
            message=(skill.reason or "技能库中暂无此技能") + "，创建后将降级运行",
        ))
    if ready_count:
        logger.debug("模板 %s 预检：%d 个技能就绪", spec.slug, ready_count)

    from app.schemas.spec_preset import DEFAULT_SPEC_PRESETS
    target_key = spec_key or spec.resources.spec_key
    if target_key not in {p["key"] for p in DEFAULT_SPEC_PRESETS}:
        items.append(PrecheckItem(
            name="资源规格",
            status="warning",
            message=f"未知规格 {target_key}，将按集群默认值创建",
        ))
    elif spec_key and spec_key != spec.resources.spec_key:
        items.append(PrecheckItem(
            name="资源规格",
            status="warning",
            message=(
                f"模板推荐 {spec.resources.spec_key}，当前选择 {spec_key}"
                + (f"（{spec.resources.rationale}）" if spec.resources.rationale else "")
            ),
        ))

    # 平台目前没有组织级凭据保管库，模板声明的凭据一律视为待用户补录。
    for mcp in spec.mcp_servers:
        keys = [c.key for c in mcp.required_credentials if not c.optional]
        if not keys:
            continue
        items.append(PrecheckItem(
            name=f"MCP {mcp.name}",
            status="warning",
            message=(
                "需要在创建后补录凭据：" + "、".join(keys)
                + ("，未配置前将保持停用" if mcp.on_missing == "disable" else "")
            ),
        ))

    for kb_name in spec.knowledge.attach_org_kbs:
        matched = await _find_kb_by_name(db, kb_name)
        items.append(PrecheckItem(
            name=f"知识库 {kb_name}",
            status="pass" if matched else "warning",
            message="已找到同名知识库" if matched else "组织内没有同名知识库，将跳过关联",
        ))

    if spec.model_policy.min_context_tokens:
        items.append(PrecheckItem(
            name="模型要求",
            status="warning",
            message=(
                f"建议使用上下文不低于 {spec.model_policy.min_context_tokens} tokens 的模型"
                + (f"：{spec.model_policy.notes}" if spec.model_policy.notes else "")
            ),
        ))

    return items


async def _find_kb_by_name(db: AsyncSession, name: str):
    from app.models.knowledge import KnowledgeBase

    return (
        await db.execute(
            select(KnowledgeBase)
            .where(KnowledgeBase.name == name, not_deleted(KnowledgeBase))
            .limit(1)
        )
    ).scalar_one_or_none()


# ── 应用 ────────────────────────────────────────────


def apply_identity(instance: Any, spec: AgentTemplateSpec) -> list[str]:
    """把 spec 的人设字段填进实例，返回填了哪几列。

    公开的另一个原因见 ``builtin_agents``：内置智能体在**建行的那一刻**就要有
    人设字段，能力画像才能在容器起来之前算出来（选人不必等容器）。这里只填空
    不覆盖，因此提前填与部署末尾的 ``apply_spec_to_instance`` 不冲突。
    """
    filled: list[str] = []
    for src_key, attr in _IDENTITY_FIELDS:
        value = getattr(spec.identity, src_key, None)
        if value is None or getattr(instance, attr, None):
            continue
        setattr(instance, attr, value)
        filled.append(attr)
    return filled


async def _write_persona_files(
    instance: Any, spec: AgentTemplateSpec, db: AsyncSession,
) -> dict[str, Any]:
    """把人设 markdown 写进智能体工作区根目录。

    **必须覆盖写**：引擎初始化时会把自带的默认 AGENTS.md / SOUL.md / PROFILE.md
    拷进工作区（QwenPaw ``agents/utils/setup_utils.py::copy_md_files``），
    「已存在则跳过」等于模板人设永远写不进去。覆盖掉的是引擎通用默认文案，
    不是用户改动 —— 本函数只在新建实例的部署流水线里调用。
    """
    from app.services.agent_bundle_service import _workspace_root_for
    from app.services.nfs_mount import remote_fs

    runtime = getattr(instance, "runtime", "openclaw")
    files = spec.persona_files_for(runtime)
    result: dict[str, Any] = {"written": [], "failed": {}}
    if not files:
        return result

    workspace_root = _workspace_root_for(runtime)
    async with remote_fs(instance, db) as fs:
        for filename, content in files.items():
            try:
                await fs.write_text(f"{workspace_root}/{filename}", content)
                result["written"].append(filename)
            except Exception as e:
                # 单个文件写失败不该拖垮其余文件，更不该让整个部署判失败
                logger.warning(
                    "写入人设文件失败 instance=%s file=%s：%s", instance.id, filename, e,
                )
                result["failed"][filename] = str(e)[:200]
        from app.services.runtime.registries.runtime_registry import spec_of
        if result["written"] and spec_of(runtime).needs_bootstrap_suppression:
            result["bootstrap"] = await _suppress_qwenpaw_bootstrap(
                fs, workspace_root, instance,
            )
    return result


async def _suppress_qwenpaw_bootstrap(
    fs: Any, workspace_root: str, instance: Any,
) -> str:
    """关掉 qwenpaw 的首次引导流程，返回 ``done`` 或失败原因。

    ``BootstrapHook`` 只要在工作区看到 ``BOOTSTRAP.md`` 且没有 ``.bootstrap_completed``
    标记，就会把「引导模式」话术前置注入第一条用户消息（QwenPaw
    ``hooks/bootstrap/bootstrap_hook.py:36-63``），指示智能体「帮助用户定义你的身份」。
    模板已经把身份写死了，再走引导只会让它自称「刚上线的新助手，连名字都还没定」，
    把人设整个盖过去。

    qwenpaw 自己用 md 模板覆盖人设时同样会删掉这个文件
    （``agents/utils/setup_utils.py::_remove_bootstrap_from_workspace``），这里做同一件事。
    标记文件是第二道闸：引擎若在之后重新 ``copy_md_files`` 把 BOOTSTRAP.md 拷回来，
    有标记就不会再触发引导。
    """
    try:
        await fs.remove(f"{workspace_root}/BOOTSTRAP.md")
        await fs.write_text(f"{workspace_root}/.bootstrap_completed", "")
        return "done"
    except Exception as e:
        logger.warning("关闭 qwenpaw 引导流程失败 instance=%s：%s", instance.id, e)
        return str(e)[:200]


async def _apply_tools(
    instance: Any, spec: AgentTemplateSpec, db: AsyncSession,
) -> dict[str, Any]:
    """按模板声明关掉一批引擎内置工具，并把审批策略下发给引擎。

    两件事是同一个维度的两面，共用一次 ``remote_fs``：``deny`` 管「能不能用」，
    策略管「用之前要不要问人」。

    ``deny`` 为空时**不写文件** —— ``adapter.write`` 的语义是「把 deny 作为完整
    禁用集写回，不在其中的一律恢复启用」，拿一个空集去写等于把用户或技能此前关掉的
    工具全部打开。没声明就是不管，不是「都开着」。策略那半边没有这个顾虑：它是平台
    的事前声明，全量覆盖就是本意，清单为空就该把引擎里的旧规则清掉。

    与人设文件同理放在 DB 事务外：走 kubectl exec / 宿主机路径，耗时且可能失败。
    失败只记降级 —— 少关几个工具是能力边界不够严，不该让整个部署判失败。
    qwenpaw 写的是 agent.json 的 ``tools.builtin_tools``，下一轮对话即生效；
    dataagent 写 settings.json，对**新建的会话**生效（CLI 子进程启动时读）。
    """
    from app.services.nfs_mount import remote_fs
    from app.services.runtime.tool_state_adapter import tool_state_adapter_for
    from app.services.tool_permissions import (
        engine_enforces_policy,
        sync_policy_to_engine,
    )

    deny = sorted({d for d in spec.tools.deny if isinstance(d, str) and d.strip()})
    result: dict[str, Any] = {"denied": [], "error": None, "policy_pushed": False}
    push_policy = engine_enforces_policy(instance)
    if not deny and not push_policy:
        return result

    adapter = tool_state_adapter_for(
        getattr(instance, "runtime", None), getattr(instance, "agent_key", None),
    )
    try:
        async with remote_fs(instance, db) as fs:
            written = await adapter.write(fs, deny) if deny else True
            if push_policy:
                result["policy_pushed"] = await sync_policy_to_engine(
                    db, instance, fs,
                )
    except Exception as e:  # noqa: BLE001 — 工具收口失败不该拖垮部署
        logger.warning("按模板收口工具失败 instance=%s：%s", instance.id, e)
        result["error"] = str(e)[:200]
        return result

    if not written:
        # 引擎没有可写的工具配置文件（openclaw 的 openclaw.json 尚未生成，或引擎
        # 未接入工具管理）。这时候那些工具仍然开着，得让人知道。
        result["error"] = "引擎没有可写的工具配置文件"
        return result

    result["denied"] = deny
    return result


async def _apply_mcp_servers(
    instance: Any, spec: AgentTemplateSpec, db: AsyncSession,
) -> dict[str, Any]:
    from app.models.instance_mcp_server import InstanceMcpServer

    result: dict[str, Any] = {"created": [], "skipped": [], "pending_credentials": {}}
    for mcp in spec.mcp_servers:
        exists = (
            await db.execute(
                select(InstanceMcpServer).where(
                    InstanceMcpServer.instance_id == instance.id,
                    InstanceMcpServer.name == mcp.name,
                    not_deleted(InstanceMcpServer),
                ).limit(1)
            )
        ).scalar_one_or_none()
        if exists:
            # 按名去重：用户或技能已配过同名 server，模板不覆盖
            result["skipped"].append(mcp.name)
            continue

        # 平台没有组织级凭据保管库，必填凭据一律按缺失处理，交给用户创建后补录
        missing = [c.key for c in mcp.required_credentials if not c.optional]
        if missing and mcp.on_missing == "skip":
            result["skipped"].append(mcp.name)
            result["pending_credentials"][mcp.name] = missing
            continue

        db.add(InstanceMcpServer(
            id=str(uuid.uuid4()),
            instance_id=instance.id,
            name=mcp.name,
            transport=mcp.transport,
            command=mcp.command,
            url=mcp.url,
            args=mcp.args or {},
            env={},
            is_active=not missing,
            source="template",
        ))
        result["created"].append(mcp.name)
        if missing:
            result["pending_credentials"][mcp.name] = missing
    return result


async def _apply_knowledge(
    instance: Any, spec: AgentTemplateSpec, db: AsyncSession,
) -> dict[str, Any]:
    """按名称把组织知识库并入实例的关联列表。

    并入而非全量替换：向导可能已经在这之前写过用户手选的知识库，
    模板不该把用户的选择挤掉。私人知识库的创建留到 P1。
    """
    from app.models.knowledge import KnowledgeBaseAgent

    result: dict[str, Any] = {"attached": [], "missing": []}
    if not spec.knowledge.attach_org_kbs:
        return result

    linked = (
        await db.execute(
            select(KnowledgeBaseAgent.kb_id).where(
                KnowledgeBaseAgent.instance_id == instance.id,
                not_deleted(KnowledgeBaseAgent),
            )
        )
    ).all()
    linked_ids = {r[0] for r in linked}

    for kb_name in spec.knowledge.attach_org_kbs:
        kb = await _find_kb_by_name(db, kb_name)
        if kb is None:
            result["missing"].append(kb_name)
            continue
        if kb.id in linked_ids:
            continue
        db.add(KnowledgeBaseAgent(
            id=str(uuid.uuid4()), kb_id=kb.id, instance_id=instance.id,
        ))
        linked_ids.add(kb.id)
        result["attached"].append(kb_name)
    return result


def _collect_degraded(result: dict[str, Any]) -> list[str]:
    """把各段的降级/失败项汇总成一句一条，供部署完成提示与详情页展示。"""
    degraded: list[str] = []
    for filename, err in (result["persona_files"].get("failed") or {}).items():
        degraded.append(f"人设文件 {filename} 写入失败：{err}")
    bootstrap = result["persona_files"].get("bootstrap")
    if bootstrap and bootstrap != "done":
        # 引导流程没关掉，智能体首轮会按引导话术自称新助手而不是模板角色
        degraded.append(f"未能关闭引擎的首次引导流程：{bootstrap}")
    tools_error = (result.get("tools") or {}).get("error")
    if tools_error:
        # 该关的工具没关掉：能力边界比模板声明的宽，得让人知道去管理端补一刀
        degraded.append(f"模板声明要禁用的工具未能写入：{tools_error}")
    for name, keys in (result["mcp_servers"].get("pending_credentials") or {}).items():
        degraded.append(f"MCP {name} 待补录凭据：{'、'.join(keys)}")
    for kb_name in result["knowledge"].get("missing") or []:
        degraded.append(f"未找到知识库「{kb_name}」，已跳过关联")
    for slug in result.get("missing_skills") or []:
        degraded.append(f"技能 {slug} 不在技能库中，已降级运行")
    return degraded


async def apply_spec_to_instance(
    instance: Any, spec: AgentTemplateSpec, db: AsyncSession,
) -> dict[str, Any]:
    """把 Spec 落到实例上，返回逐项明细（写进 ``instances.template_apply_result``）。

    调用时机：部署流水线在实例就绪 + 技能安装 + 重启**之后**。提前调用会被引擎
    初始化拷贝的默认 markdown 覆盖掉。
    """
    result: dict[str, Any] = {
        "template_slug": spec.slug,
        "template_version": spec.version,
        "identity_filled": apply_identity(instance, spec),
    }

    found = await _existing_skill_slugs(db, spec)
    result["missing_skills"] = [s.slug for s in spec.skills if s.slug not in found]

    result["mcp_servers"] = await _apply_mcp_servers(instance, spec, db)
    result["knowledge"] = await _apply_knowledge(instance, spec, db)

    instance.template_slug = spec.slug
    instance.template_version = spec.version

    # 人设与知识库都是能力画像的输入，改了就得让分诊链路重算（必须在 commit 之前）
    from app.services.triage import capability_profile
    await capability_profile.mark_stale(db, instance.id)
    await db.commit()

    # 写文件走 kubectl exec / 宿主机路径，耗时且可能失败，放在 DB 事务外
    result["persona_files"] = await _write_persona_files(instance, spec, db)
    result["tools"] = await _apply_tools(instance, spec, db)
    result["degraded"] = _collect_degraded(result)

    instance.template_apply_result = result
    await db.commit()
    return result
