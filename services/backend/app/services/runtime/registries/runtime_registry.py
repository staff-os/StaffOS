"""RuntimeRegistry — maps runtime identifiers to RuntimeAdapter factories."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RuntimeSpec:
    runtime_id: str
    adapter: Any = None
    skill_install_adapter: Any = None
    # 工具启停的读写方式（清单来源与落盘位置随引擎而异）；None 表示该引擎未接入
    tool_state_adapter: Any = None
    description: str | None = None
    requires_companion: bool = False
    config_schema: dict | None = None
    display_name: str = ""
    display_description: str = ""
    display_tags: tuple[str, ...] = ()
    display_powered_by: str = ""
    gateway_port: int = 18789
    health_probe_path: str | None = "/healthz"
    readiness_probe_path: str | None = None
    # Docker 部署等容器就绪的上限（秒）。K8s 那边由 Deployment 的 readiness
    # 门控，这里没有，只能按引擎冷启动的实际耗时给。给短了的代价不是「等久
    # 一点」——超时会判部署失败，重建路径下用户看到的就是智能体不可用。
    docker_ready_timeout_s: int = 60
    order: int = 0
    image_registry_key: str = "image_registry"
    config_rel_path: str = ".openclaw/openclaw.json"
    config_format: str = "json"
    channels_section_key: str = "channels"
    field_naming: str = "camelCase"
    supports_channel_plugins: bool = True
    data_dir_container_path: str = "/root/.openclaw"
    # 以下两个是**模板**，可能含 `{agent}` 占位符，不要直接使用——一律走
    # skills_dir_rel_for() / agent_workspace_rel_for() 渲染。字段名带 `_tpl`
    # 后缀正是为此：漏改的直接访问会当场 AttributeError，而不是静默拿到一个
    # 字面量含 `{agent}` 的错误路径。
    skills_dir_rel_tpl: str = ".openclaw/skills"
    # 智能体工作区目录（人设 md、长期记忆、技能都挂在它下面）。openclaw/hermes
    # 与数据根目录重合，qwenpaw 是 per-agent 的 workspaces/<agent> 子目录。
    agent_workspace_rel_tpl: str = ".openclaw"
    # 引擎自带工具沙箱且依赖 user namespace（QwenPaw 的 bubblewrap 后端）。
    # 置 True 时容器需放开默认 seccomp，否则 unshare(CLONE_NEWUSER) 被拦，
    # 沙箱探测失败，命令类工具会退化成逐条人工审批。
    needs_userns_sandbox: bool = False
    scripts_dir_rel: str = ".staffos/tools"
    has_web_ui: bool = True
    has_init_script: bool = True
    available: bool = True
    docker_command: tuple[str, ...] | None = None
    docker_seed_template_rel: str | None = None
    backup_dirs: tuple[str, ...] = ()
    backup_exclude_patterns: tuple[str, ...] = (
        "node_modules", "dist", "__pycache__", ".git", "cache", "*.pyc",
    )
    #: 平台写进实例、内容含密钥的文件（相对 pod ``/root/``）。
    #:
    #: 这些文件**以 0600 写入，且不进备份包**——它们是平台配置的派生物，真值在
    #: 平台的加密存储里，备份包多带一份明文只是多一个泄漏面。恢复时由
    #: ``sync_runtime_llm_config`` 重新下发，见 backup_service 的恢复流程。
    #:
    #: 只登记「纯密钥载体」。像 openclaw 的 ``openclaw.json``、hermes 的
    #: ``.hermes/.env`` 那样密钥与其它运行配置混在同一份文件里的，整份排除会连
    #: 配置一起丢，得先把密钥拆到单独的文件里才能登记（见 P1-E-4）。
    #:
    #: 允许写通配（``custom/*.json``）：这里的取值只喂给
    #: ``backup_service._secret_file_excludes``，最终变成 tar 的 ``--exclude``
    #: pattern，本来就是通配语义。
    secret_files: tuple[str, ...] = ()

    # ── 单点能力位（P2-E-2）──────────────────────────────────────
    #
    # 判断从 `runtime == "qwenpaw"` 变成 `spec_of(...).has_native_memory`。
    # 这些位一律**默认 False**：接新引擎时它先出现在实例上、后补声明，那段时间
    # 什么都不做才是安全的——与原先落在 `if runtime == "xxx"` 之外的行为一致。

    #: 引擎自带记忆系统（QwenPaw 的 ReMe / auto_dream）。
    #:
    #: 置 True 时平台**不做**轻量记忆抽取——引擎自己在记，平台再存一份就是两套
    #: 互不知情的记忆。反过来，digest/interests 这类文件也只有它才产得出来，
    #: 依赖它们的主动触发（stale interests）同样只对这类引擎有意义。
    has_native_memory: bool = False

    #: 部署人设文件后要压掉引擎自带的开场引导（QwenPaw 的 bootstrap）。
    #:
    #: 不压的话，人设已经写进去了，引擎还会再走一遍「你是谁、要做什么」的问答。
    needs_bootstrap_suppression: bool = False

    #: 有 canvas 脚手架目录。其它引擎没有对应目录，工作台不该给出入口。
    has_canvas: bool = False

    #: 引擎自带的默认头像（工作台 public/ 下的静态路径）。
    #:
    #: 只在实例既没上传头像、模板也没给头像时兜底展示，不落库——用户后来自己传了
    #: 头像，或引擎换了默认图，都不用回头改存量数据。
    default_avatar_url: str = ""

    #: 实例自己没配 provider 时，组织级 provider 也足以触发一次配置下发。
    #:
    #: OpenClaw 不吃这一套：它只在实例自己配了 provider 时才下发。这是历史行为，
    #: P2-E-3 只是把判断从 `runtime in {...}` 搬到声明上，没有改它。
    inherits_org_providers: bool = False

    #: 引擎容器的默认环境变量，部署与重建时按 setdefault 语义补进 env_vars。
    #:
    #: 只放**引擎自身默认值不适合平台场景**的开关——平台上的任务动辄跑几十分钟，
    #: 引擎面向桌面单机调的默认值往往偏紧。实例 env_vars 里显式配过的一律不覆盖，
    #: 管理员改单个实例的值仍然说了算。
    #:
    #: 用 tuple 而非 dict：RuntimeSpec 是 frozen dataclass，可变默认值会被所有
    #: spec 共享。
    default_env: tuple[tuple[str, str], ...] = ()


class RuntimeRegistry:
    def __init__(self) -> None:
        self._runtimes: dict[str, RuntimeSpec] = {}

    def register(self, spec: RuntimeSpec) -> None:
        self._runtimes[spec.runtime_id] = spec
        logger.debug("Registered runtime: %s", spec.runtime_id)

    def get(self, runtime_id: str) -> RuntimeSpec | None:
        return self._runtimes.get(runtime_id)

    def all_runtimes(self) -> list[RuntimeSpec]:
        return list(self._runtimes.values())


RUNTIME_REGISTRY = RuntimeRegistry()

#: 未注册引擎的兜底声明：什么能力都没有。
#:
#: ``supports_channel_plugins`` 的字段默认是 True（历史原因：它出现时只有
#: openclaw 一家），兜底这里必须显式关掉——否则一个没注册的 runtime 会凭空
#: 拿到「支持渠道插件」，比原先的 `runtime == "openclaw"` 更宽。
_FALLBACK_SPEC = RuntimeSpec(runtime_id="", supports_channel_plugins=False)


def spec_of(runtime: str | None) -> RuntimeSpec:
    """取引擎声明；未注册的返回一份「什么都没有」的兜底。

    能力位问的是「有没有」，问不到就是没有，调用方不该为此再写一层 None 判断。
    需要区分「没注册」与「注册了但没这项能力」时，仍用 ``RUNTIME_REGISTRY.get``。
    """
    return RUNTIME_REGISTRY.get(runtime or "") or _FALLBACK_SPEC


def default_avatar_of(runtime: str | None) -> str | None:
    """引擎自带的默认头像路径；没声明的返回 None。"""
    return spec_of(runtime).default_avatar_url or None


# QwenPaw 单 agent 部署的工作区名，也是 ``qwenpaw init --defaults`` 建的那个。
# 存量实例与所有非 qwenpaw 引擎都用它，故 Instance.agent_key 的默认值与之一致。
DEFAULT_AGENT_KEY = "default"

# QwenPaw 的 per-agent 工作区模板。适配器也要用它算自己的默认工作区，而适配器
# 是在 RuntimeSpec 注册**之前**构造的（它是 spec 的构造参数），那时查注册表还
# 拿不到 qwenpaw，只会静默回退到 openclaw 的路径。所以这份模板必须是独立常量，
# 不能让谁在注册完成前反查注册表。
QWENPAW_AGENT_WORKSPACE_REL_TPL = ".qwenpaw/workspaces/{agent}"


def render_agent_path(tpl: str, agent_key: str | None) -> str:
    """把模板里的 ``{agent}`` 换成 agent_key。

    用 replace 而非 str.format：路径模板里若出现其它花括号（未来的引擎完全
    可能有），format 会抛 KeyError，replace 只管自己认识的那一个占位符。
    """
    return tpl.replace("{agent}", agent_key or DEFAULT_AGENT_KEY)


def _register_builtins() -> None:
    from app.services.runtime.dataagent_skill_install_adapter import (
        DataAgentSkillInstallAdapter,
    )
    from app.services.runtime.hermes_skill_install_adapter import HermesSkillInstallAdapter
    from app.services.runtime.openclaw_skill_install_adapter import OpenClawSkillInstallAdapter
    from app.services.runtime.qwenpaw_skill_install_adapter import QwenPawSkillInstallAdapter
    from app.services.runtime.tool_state_adapter import (
        DataAgentToolStateAdapter,
        OpenClawToolStateAdapter,
        QwenPawToolStateAdapter,
    )

    _openclaw_skill_adapter = OpenClawSkillInstallAdapter(
        config_rel_path=".openclaw/openclaw.json",
        skills_dir_rel=".openclaw/skills",
        skills_extra_dir="/root/.openclaw/skills",
        scripts_dir_rel=".staffos/tools",
    )
    _hermes_skill_adapter = HermesSkillInstallAdapter()
    _qwenpaw_skill_adapter = QwenPawSkillInstallAdapter()
    _dataagent_skill_adapter = DataAgentSkillInstallAdapter()

    RUNTIME_REGISTRY.register(RuntimeSpec(
        runtime_id="openclaw",
        adapter=None,
        skill_install_adapter=_openclaw_skill_adapter,
        tool_state_adapter=OpenClawToolStateAdapter(),
        description="OpenClaw runtime -- primary StaffOS agent kernel.",
        requires_companion=False,
        display_name="全能员工引擎",
        display_description="支持工具调用与技能管理",
        display_tags=(),
        display_powered_by="OpenClaw",
        readiness_probe_path="/readyz",
        order=1,
        docker_seed_template_rel="openclaw.json.template",
        backup_dirs=(".openclaw", ".staffos/tools"),
        has_canvas=True,
    ))
    RUNTIME_REGISTRY.register(RuntimeSpec(
        runtime_id="hermes",
        adapter=None,
        skill_install_adapter=_hermes_skill_adapter,
        description="Hermes runtime -- general-purpose long-running agent.",
        requires_companion=False,
        display_name="Hermes 员工引擎",
        display_description="面向长期运行 Agent 的通用执行引擎",
        display_tags=("实验",),
        display_powered_by="Hermes Agent",
        gateway_port=8642,
        health_probe_path="/health",
        order=2,
        image_registry_key="image_registry_hermes",
        config_rel_path=".hermes/config.yaml",
        # 平台写的 STAFFOS_WP_API_KEY 单独一份文件（P1-E-4）。.hermes/.env
        # 本身登记不了——它混着用户与引擎自己的变量，整份排除会在恢复时把它们丢掉。
        secret_files=(".hermes/.env.staffos",),
        config_format="yaml",
        channels_section_key="platforms",
        field_naming="camelCase",
        supports_channel_plugins=False,
        inherits_org_providers=True,
        data_dir_container_path="/root/.hermes",
        skills_dir_rel_tpl=".hermes/skills",
        agent_workspace_rel_tpl=".hermes",
        scripts_dir_rel=".hermes/scripts",
        has_web_ui=False,
        has_init_script=False,
        available=True,
        backup_dirs=(".hermes",),
    ))
    RUNTIME_REGISTRY.register(RuntimeSpec(
        runtime_id="qwenpaw",
        adapter=None,
        skill_install_adapter=_qwenpaw_skill_adapter,
        tool_state_adapter=QwenPawToolStateAdapter(),
        description="QwenPaw runtime -- AgentScope-based agent with web console.",
        requires_companion=False,
        display_name="千问智能体引擎",
        display_description="基于 AgentScope 的多渠道智能体运行时",
        display_tags=("默认",),
        display_powered_by="QwenPaw",
        gateway_port=8088,
        # /api/version 为免认证公开端点，适合存活探测
        health_probe_path="/api/version",
        order=0,
        image_registry_key="image_registry_qwenpaw",
        config_rel_path=".qwenpaw/config.json",
        config_format="json",
        channels_section_key="channels",
        field_naming="snake_case",
        supports_channel_plugins=False,
        inherits_org_providers=True,
        data_dir_container_path="/root/.qwenpaw",
        skills_dir_rel_tpl=f"{QWENPAW_AGENT_WORKSPACE_REL_TPL}/skills",
        agent_workspace_rel_tpl=QWENPAW_AGENT_WORKSPACE_REL_TPL,
        needs_userns_sandbox=True,
        has_web_ui=True,
        has_init_script=False,
        available=True,
        has_native_memory=True,
        needs_bootstrap_suppression=True,
        backup_dirs=(".qwenpaw",),
        # QwenPaw 的 provider 凭证是一 provider 一个文件，且整个目录都由平台写
        # （``_write_qwenpaw_runtime_config``），里面是明文 ``api_key``（=实例的
        # wp_api_key），是干净的「纯密钥载体」。
        #
        # 同目录下的 ``active_model.json`` 与 ``.staffos_managed.json`` 不含密钥，
        # 留在备份包里 —— 排除它们没有收益，反而让恢复更依赖重新下发。
        # ``.master_key`` 是引擎自己生成的，不属于「平台写进实例的密钥文件」，
        # 更不能排除：排掉它引擎就解不开自己以前加密过的东西了。
        secret_files=(".qwenpaw/.secret/providers/custom/*.json",),
    ))
    RUNTIME_REGISTRY.register(RuntimeSpec(
        runtime_id="dataagent",
        adapter=None,
        skill_install_adapter=_dataagent_skill_adapter,
        tool_state_adapter=DataAgentToolStateAdapter(),
        description="DataAgent runtime -- TypeScript/Bun agent for enterprise data analysis.",
        requires_companion=False,
        display_name="DataAgent",
        display_description="面向企业数据分析与业务研判的智能体运行时",
        display_tags=("实验",),
        display_powered_by="DataAgent",
        default_avatar_url="/avatars/dataagent.svg",
        # 上游默认端口，与 18789 / 8642 / 8088 无冲突，没有改的理由——改了还要同时
        # 覆盖上游镜像里硬编码 3456 的 EXPOSE 与 HEALTHCHECK。
        gateway_port=3456,
        # /health 与 /health/ready 由 RuntimeHealthController 在鉴权中间件**之前**
        # 处理（DataAgent src/server/index.ts），开了产品鉴权也照样免票。不要换成
        # /api/status：它不在 PUBLIC_AUTH_ROUTES 里，会 401，探针会误判实例已死。
        health_probe_path="/health",
        readiness_probe_path="/health/ready",
        # 冷启动最慢的一档：容器起来先抢数据目录的独占租约
        # （instance-lease.json，30s stale 窗口内不等待、直接退出），再跑
        # bootstrap 迁移，之后才 listen。重建时旧容器刚退出，新容器往往要连着
        # 重启几轮才拿得到租约，60s 不够。
        docker_ready_timeout_s=240,
        order=3,
        image_registry_key="image_registry_dataagent",
        # 平台身份写在 adapters.json 的 staffos 节，与 IM adapter 同一份配置。
        config_rel_path=".data-agent/adapters.json",
        config_format="json",
        channels_section_key="adapters",
        field_naming="camelCase",
        supports_channel_plugins=False,
        inherits_org_providers=True,
        # 上游目录由所选镜像决定，平台镜像覆盖为 /root/ 下——RemoteFS
        # 的相对路径都以 /root/ 为根，详见 artifacts/dataagent-image/README.md。
        data_dir_container_path="/root/.data-agent",
        # 单实例独占数据目录（InstanceLeaseConflictError），没有 per-agent 工作区，
        # 与 openclaw / hermes 一样数据根即工作区，模板不含 {agent} 占位符。
        agent_workspace_rel_tpl=".data-agent",
        # 用户级技能目录是 ${AGENT_CONFIG_DIR}/skills（DataAgent
        # src/skills/loadSkillsDir.ts 的 getSkillDirCommands）。
        skills_dir_rel_tpl=".data-agent/skills",
        scripts_dir_rel=".data-agent/scripts",
        # 当前版本是 Null Sandbox Runtime（src/utils/sandbox/sandbox-adapter.ts 的
        # isSupportedPlatform 恒为 false），没有 user namespace 需求，容器不必放开
        # 默认 seccomp。上游接上真实沙箱后端时要重新评估。
        needs_userns_sandbox=False,
        has_web_ui=True,
        has_init_script=False,
        available=True,
        backup_dirs=(".data-agent",),
        # provider 意图文件里就一份 apiKey 加几个模型名，没有别的运行状态，
        # 整份排除不丢东西。与 llm_config_service.DATAAGENT_PROVIDER_INTENT_REL
        # 是同一个路径，改一处就要改另一处。
        secret_files=(".data-agent/staffos/provider.json",),
        # 引擎的 ActiveTurnWatchdog（src/server/ws/activeTurnWatchdog.ts）默认 300s
        # 没有新事件就判定本轮停滞，v1.4.8 判定后直接 sendInterrupt + stopSession，
        # 前端收到 TURN_STALLED 报「运行失败」。而「有进度」只认 CLI 流回的消息，
        # **工具执行期间一条都不产生**——TaskOutput 等后台任务、长时间的 Bash 一旦
        # 超过 5 分钟就必被误杀。平台上的评测、批量分析这类任务这个时长很常见。
        #
        # 上游 develop 的 35d267fa（1.4.9）已把强杀改成只提示，但那笔提交没进
        # master 也没打 tag，线上镜像仍是 1.4.8 的强杀版，先用超时值兜住。换到
        # 含该提交的镜像后这条可以去掉。设 0 是彻底关掉看门狗，这里不取——真卡死
        # 时还需要它兜底。
        default_env=(("DATA_AGENT_TURN_STALL_TIMEOUT_MS", "3600000"),),
    ))


# agent_key 的取值约束照抄 QwenPaw（config/config.py:127-132）：2–64 字符，
# 首尾为字母数字，中间允许 `_` 与 `-`。平台侧提前挡住非法值，免得写进
# agent.json 之后引擎才拒绝，留下一个建到一半的工作区。
_AGENT_KEY_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}[a-zA-Z0-9]$")


def is_valid_agent_key(agent_key: str) -> bool:
    """agent_key 是否符合 QwenPaw 的命名约束。"""
    return bool(_AGENT_KEY_RE.match(agent_key or ""))


def agent_workspace_rel_for(runtime: str | None, agent_key: str | None = None) -> str:
    """按 runtime + agent_key 返回 agent 工作区目录（相对 pod ``/root/``）。

    openclaw/hermes 无 agent 概念，``agent_key`` 被忽略，得到 ``.openclaw`` /
    ``.hermes``；qwenpaw 得到 ``.qwenpaw/workspaces/<agent_key>``。
    未知/None 回退到 openclaw 默认值。
    """
    if runtime:
        spec = RUNTIME_REGISTRY.get(runtime)
        if spec:
            return render_agent_path(spec.agent_workspace_rel_tpl, agent_key)
    return ".openclaw"


def skills_dir_rel_for(runtime: str | None, agent_key: str | None = None) -> str:
    """按 runtime + agent_key 返回技能目录（相对 pod ``/root/``）。"""
    if runtime:
        spec = RUNTIME_REGISTRY.get(runtime)
        if spec:
            return render_agent_path(spec.skills_dir_rel_tpl, agent_key)
    return ".openclaw/skills"


def workspace_rel_for_runtime(
    runtime: str | None, agent_key: str | None = None,
) -> str:
    """按 runtime + agent_key 返回**产物工作目录**（相对 pod ``/root/``）。

    必须挂在 agent 工作区之下：引擎的工具治理策略以 agent 工作区为界放行文件
    读写（QwenPaw 的内置规则是 ``Write(WORKSPACE_DIR/**)`` 一类），落在工作区
    之外的目录一条都命中不了，agent 每次读写会话文件都要人工审批。

    得到 ``.openclaw/workspace``、``.hermes/workspace``、
    ``.qwenpaw/workspaces/<agent_key>/workspace``。工作台会话目录与群聊产物
    目录都以此为根。
    """
    return f"{agent_workspace_rel_for(runtime, agent_key)}/workspace"


# 放在最后：适配器构造时会回头 import 本模块的 render_agent_path 与模板常量来
# 算自己的默认工作区，注册必须等它们定义完，否则是部分初始化的循环导入。
_register_builtins()
