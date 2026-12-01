"""AgentTemplate Spec v1 —— 智能体模板的声明式规格。

一份 Spec 描述「一个称职的智能体长什么样」：人设、技能、MCP、知识库、模型策略、
资源规格。实例化时由 ``agent_template_service`` 逐段落地。

字段命名刻意与既有结构对齐，避免第三套结构：

- ``identity``    ↔ ``agent_bundle_service._PERSONA_FIELDS``（.dca 迁移包的 agent 对象）
- ``runtime`` / ``resources`` / ``mcp_servers``
                  ↔ ``workspace_template_collect`` 产出的 ``agent_specs``
- ``resources.spec_key`` ↔ ``app/schemas/spec_preset.py`` 的 ``DEFAULT_SPEC_PRESETS`` key

设计文档：``docs/智能体模板系统设计.md`` §4.2
"""

from typing import Literal

from pydantic import BaseModel, Field, field_validator

SPEC_VERSION = 1

# 人设只允许写 markdown。引擎的配置文件（agent.json 含渠道密钥与模型指向、
# skill.json 是技能启停清单）一律不许模板覆写，否则会冲掉平台下发的运行时配置。
_PERSONA_FILE_SUFFIX = ".md"


class TemplateIdentity(BaseModel):
    """智能体的身份与外观，落到 ``instances.agent_*`` 字段。"""

    name: str = Field(..., max_length=128)
    label: str | None = Field(None, max_length=128)
    short_description: str | None = Field(None, max_length=256)
    description: str | None = None
    style: str | None = Field(None, max_length=32)
    icon: str | None = Field(None, max_length=32)
    theme_color: str | None = Field(None, max_length=7)
    avatar_url: str | None = Field(None, max_length=512)


class TemplateRuntime(BaseModel):
    preferred: str = "qwenpaw"
    compatible: list[str] = Field(default_factory=lambda: ["qwenpaw"])
    compute_provider: str = "k8s"


class TemplateResources(BaseModel):
    spec_key: str = "medium"
    storage_gi: int = 40
    rationale: str | None = None


class TemplateModelPolicy(BaseModel):
    """对模型的能力要求。不绑定具体 provider，实例化时与用户所选模型比对。"""

    recommended_tier: Literal["flagship", "balanced", "fast"] = "balanced"
    min_context_tokens: int | None = None
    requires_vision: bool = False
    requires_tool_use: bool = True
    notes: str | None = None


class TemplateSkill(BaseModel):
    """技能引用。缺少必需技能时停止创建，缺少可选技能时允许继续。"""

    slug: str
    type: Literal["skill", "genome"] = "skill"
    required: bool = False
    reason: str | None = None


class TemplateCredential(BaseModel):
    key: str
    label: str | None = None
    scope: Literal["org", "user"] = "org"
    optional: bool = True


class TemplateMcpServer(BaseModel):
    name: str = Field(..., max_length=100)
    transport: Literal["stdio", "sse", "http"] = "stdio"
    command: str | None = None
    url: str | None = None
    args: dict | None = None
    required_credentials: list[TemplateCredential] = Field(default_factory=list)
    # 凭据缺失时的处置：disable=仍写入但停用，skip=不写入，fail=阻断创建
    on_missing: Literal["disable", "skip", "fail"] = "disable"


class ToolPermissionRule(BaseModel):
    """单个工具的审批策略覆盖。"""

    tool_name: str
    config: Literal["always_allow", "always_ask"]


class ToolPermissionPolicy(BaseModel):
    """**事前**声明「这个智能体被允许做什么」。

    与 ``TrustPolicy`` 的分工：那张表是**授予记录**（用户当时点了「一直允许」），
    只答得出「历史上被授予过什么」；这里是策略，答得出「现在允许做什么」。审计与
    合规要的是后者。两者配合：策略说 ``always_ask``，``TrustPolicy`` 记住用户选了
    一直允许，下次就不再问。

    ``default_config`` 是**按来源**分档的，不是一个全局默认 —— 见
    :class:`TemplateTools` 的 ``permission_policy`` 字段说明。
    """

    builtin_default: Literal["always_allow", "always_ask"] = "always_allow"
    # MCP 工具默认要问。这条是这个特性真正的收益，别顺手改成 always_allow：
    # MCP server 是外部进程，它单方面在 tools/list 里多报一个工具，就等于自己给
    # 自己发了执行权。内置工具集不一样 —— 它随引擎版本走，是我们审过的。
    mcp_default: Literal["always_allow", "always_ask"] = "always_ask"
    # 按工具名的逐条覆盖，压过上面两个默认值。
    configs: list[ToolPermissionRule] = Field(default_factory=list)


class TemplateTools(BaseModel):
    """模板对引擎内置工具的启停声明 + 审批策略。

    只声明 ``deny``（要关掉的），不声明白名单：内置工具清单随引擎版本增长，
    白名单会让模板每升一次引擎就漏掉新工具。落地时按
    ``ToolStateAdapter.write`` 的语义写成完整禁用集，不在 ``deny`` 里的一律启用。

    存在的理由是**能力边界要与人设一致**：人设里写「专业的活交给专业智能体」，
    但只要引擎还把 ``submit_to_agent`` / ``spawn_subagent`` 摆在手边，模型就会
    在自己的沙箱里造一个临时 agent 把活干了 —— 那些 agent 不是平台上的 AI 员工，
    绕开了群聊、共享文件区与交付核查。提示词劝不住工具，得把工具收走。

    ``permission_policy`` 是**另一个维度**：``deny`` 管「能不能用」，策略管「用之
    前要不要问人」。两者不该合并 —— 一个被 deny 的工具压根不存在，而一个
    ``always_ask`` 的工具是存在的、可用的，只是每次要人点头。
    """

    deny: list[str] = Field(default_factory=list)
    reason: str | None = None
    permission_policy: ToolPermissionPolicy = Field(
        default_factory=ToolPermissionPolicy,
    )


class TemplateEngineSkills(BaseModel):
    """模板对**引擎自带技能**（skill_pool 里那些）的禁用声明。

    与 :class:`TemplateTools` 是同一件事的两个面：一个关工具，一个关技能。工具在
    引擎的 builtin_tools 里，技能是 skill_pool 里的一份 SKILL.md —— 后者照样能把
    模型引到不该走的路上（``multi_agent_collaboration`` 那份就明写「用户明确要求
    调用其他 agent 时优先按要求执行」，紧接着教它去调 ``qwenpaw agents chat``）。
    只关不开：落地时读回实例当前的禁用集，与这里的 ``deny`` 取并集再写。

    **边界要说清**：禁用集只对**已装进 workspace 的技能**有效（引擎的
    ``resolve_effective_skills`` 只认 workspace manifest）。平台建 agent 时传的是
    空技能列表，所以多数部署里这些技能根本没装 —— 这一档是面向未来的防御（引擎
    改成默认装、或用户手动装了，能自动关掉），当下真正拦住行为的是人设红线与
    ``dispatch/orchestrator._SELF_PLATFORM_RULES`` 那段每轮注入。
    """

    deny: list[str] = Field(default_factory=list)
    reason: str | None = None


class TemplatePrivateKb(BaseModel):
    name: str
    enabled: bool = True


class TemplateKnowledge(BaseModel):
    # 按名称匹配组织已有 KB，匹配不到则跳过并提示
    attach_org_kbs: list[str] = Field(default_factory=list)
    create_private_kb: TemplatePrivateKb | None = None


class TemplateSchedule(BaseModel):
    """Spec 预留字段，P0 不下发（见 docs/智能体模板系统设计.md 的分期计划）。"""

    name: str
    schedule_type: Literal["cron", "once"] = "cron"
    cron_expr: str | None = None
    prompt: str
    enabled_by_default: bool = False


class TemplateAcceptance(BaseModel):
    """Spec 预留字段，P0 只存不跑。"""

    id: str
    prompt: str
    expect_contains: list[str] = Field(default_factory=list)
    timeout_s: int = 120


class TemplateMeta(BaseModel):
    author: Literal["platform", "org", "user"] = "user"
    tags: list[str] = Field(default_factory=list)
    maturity: Literal["preview", "stable", "deprecated"] = "stable"
    changelog: str | None = None


class AgentTemplateSpec(BaseModel):
    spec_version: int = SPEC_VERSION
    slug: str = Field(..., max_length=128)
    version: str = Field("1.0.0", max_length=32)
    category: str | None = Field(None, max_length=32)

    identity: TemplateIdentity
    # {engine: {filename: content}}，engine 取 RuntimeSpec.runtime_id
    persona_files: dict[str, dict[str, str]] = Field(default_factory=dict)
    runtime: TemplateRuntime = Field(default_factory=TemplateRuntime)
    resources: TemplateResources = Field(default_factory=TemplateResources)
    model_policy: TemplateModelPolicy = Field(default_factory=TemplateModelPolicy)
    skills: list[TemplateSkill] = Field(default_factory=list)
    tools: TemplateTools = Field(default_factory=TemplateTools)
    engine_skills: TemplateEngineSkills = Field(default_factory=TemplateEngineSkills)
    mcp_servers: list[TemplateMcpServer] = Field(default_factory=list)
    knowledge: TemplateKnowledge = Field(default_factory=TemplateKnowledge)
    schedules: list[TemplateSchedule] = Field(default_factory=list)
    starters: list[str] = Field(default_factory=list)
    acceptance: list[TemplateAcceptance] = Field(default_factory=list)
    meta: TemplateMeta = Field(default_factory=TemplateMeta)

    @field_validator("persona_files")
    @classmethod
    def validate_persona_filenames(
        cls, value: dict[str, dict[str, str]],
    ) -> dict[str, dict[str, str]]:
        for engine, files in value.items():
            for filename in files:
                if not filename.endswith(_PERSONA_FILE_SUFFIX):
                    raise ValueError(
                        f"人设文件只允许 markdown，{engine} 下的 '{filename}' 非法"
                    )
                if "/" in filename or "\\" in filename or filename.startswith("."):
                    raise ValueError(f"人设文件名不能含路径分隔符：'{filename}'")
        return value

    def required_skill_slugs(self) -> list[str]:
        return [s.slug for s in self.skills if s.required]

    def all_skill_slugs(self) -> list[str]:
        """保序去重，供部署流水线安装。"""
        seen: set[str] = set()
        out: list[str] = []
        for s in self.skills:
            if s.slug not in seen:
                seen.add(s.slug)
                out.append(s.slug)
        return out

    def persona_files_for(self, runtime: str) -> dict[str, str]:
        return self.persona_files.get(runtime, {})


class TemplateSpecSummary(BaseModel):
    """列表页用的轻量摘要，避免把整份 spec 塞进列表响应。"""

    category: str | None = None
    version: str | None = None
    author: str = "user"
    maturity: str = "stable"
    tags: list[str] = Field(default_factory=list)
    runtime: str | None = None
    spec_key: str | None = None
    skill_count: int = 0
    required_skill_count: int = 0
    credential_count: int = 0
    starters: list[str] = Field(default_factory=list)


def summarize_spec(spec: AgentTemplateSpec) -> TemplateSpecSummary:
    credentials = sum(len(m.required_credentials) for m in spec.mcp_servers)
    return TemplateSpecSummary(
        category=spec.category,
        version=spec.version,
        author=spec.meta.author,
        maturity=spec.meta.maturity,
        tags=spec.meta.tags,
        runtime=spec.runtime.preferred,
        spec_key=spec.resources.spec_key,
        skill_count=len(spec.skills),
        required_skill_count=len(spec.required_skill_slugs()),
        credential_count=credentials,
        starters=spec.starters,
    )
