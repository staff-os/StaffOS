"""Application settings loaded from environment variables."""

import json
import logging
import re
import socket
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit, urlunsplit

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

_logger = logging.getLogger(__name__)

_K8S_NS_FILE = Path("/var/run/secrets/kubernetes.io/serviceaccount/namespace")


def _detect_platform_namespace() -> str:
    try:
        return _K8S_NS_FILE.read_text().strip()
    except (FileNotFoundError, PermissionError):
        return "staffos-system"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # ── App ──────────────────────────────────────────────
    APP_NAME: str = "StaffOS"
    APP_VERSION: str = "dev"
    DEBUG: bool = False
    LOG_SQL: bool = False
    LOG_HEALTH_CHECK: bool = False

    # ── Database ─────────────────────────────────────────
    DATABASE_URL: str = ""  # PostgreSQL，从 .env 读取
    DATABASE_NAME_SUFFIX: str = ""  # auto = 用本机 hostname，留空 = 使用 DATABASE_URL 原始库名
    DB_POOL_SIZE: int = 10
    DB_POOL_MAX_OVERFLOW: int = 20

    @model_validator(mode="after")
    def _resolve_database_url(self) -> "Settings":
        if not self.DATABASE_NAME_SUFFIX:
            return self
        suffix = self.DATABASE_NAME_SUFFIX
        if suffix == "auto":
            raw = socket.gethostname()
            suffix = re.sub(r"[^a-z0-9]", "_", raw.lower()).strip("_")
            suffix = re.sub(r"_local$", "", suffix)
            suffix = re.sub(r"_+", "_", suffix)
            suffix = suffix[:40]
        base_url, sep, db_name = self.DATABASE_URL.rpartition("/")
        if sep:
            self.DATABASE_URL = f"{base_url}/{db_name}_{suffix}"
        return self

    _INSECURE_DEFAULTS = frozenset({
        "change-me-in-production",
        "change-me-32-bytes-base64-key__=",
    })

    @model_validator(mode="after")
    def _check_insecure_defaults(self) -> "Settings":
        if self.DEBUG:
            return self
        issues: list[str] = []
        if self.JWT_SECRET in self._INSECURE_DEFAULTS:
            issues.append("JWT_SECRET")
        if self.ENCRYPTION_KEY in self._INSECURE_DEFAULTS:
            issues.append("ENCRYPTION_KEY")
        if issues:
            msg = (
                f"{', '.join(issues)} 仍为默认值，生产环境存在严重安全风险。"
                " 请在 .env 中设置安全的随机值。"
            )
            raise ValueError(msg)
        return self

    # ── JWT ──────────────────────────────────────────────
    JWT_SECRET: str = "change-me-in-production"
    JWT_ALGORITHM: str = "HS256"
    JWT_EXPIRE_HOURS: int = 24

    # ── 登录安全 ─────────────────────────────────────────
    LOGIN_EMAIL_WHITELIST: str = ""  # 逗号分隔的域名列表，为空则不限制

    # ── CE 超管 ──────────────────────────────────────────
    INIT_ADMIN_ACCOUNT: str = "admin"  # 默认超管 username，留空则跳过自动创建
    RESET_ADMIN_PASSWORD: bool = False  # 设为 True 后重启强制重置超管密码

    # ── 外部身份源（机构 / 用户同步）─────────────────────
    # local 为本地自行维护；接 ebp-gateway 后改为 ebp，见 services/identity_sync.py
    IDENTITY_PROVIDER: str = "local"

    # 首启 seed 的默认引擎版本（全能员工引擎 openclaw），发布并设为默认
    DEFAULT_ENGINE_TAG: str = "v2026.5.20"

    # ── Encryption (AES-256-GCM for KubeConfig) ─────────
    ENCRYPTION_KEY: str = "change-me-32-bytes-base64-key__="

    # ── 飞书 SSO（Portal 应用，可选） ─────────────────────
    FEISHU_APP_ID_PORTAL: str = ""
    FEISHU_APP_SECRET_PORTAL: str = ""

    # ── Portal ────────────────────────────────────────────
    PORTAL_BASE_URL: str = ""  # 用户门户基础 URL，如 https://portal.example.com

    # ── 云平台 ──────────────────────────────────────────
    VKE_SUBNET_ID: str = ""

    # ── LLM Proxy ─────────────────────────────────────────
    STAFFOS_WEBHOOK_BASE_URL: str = ""  # AI 员工回调后端的基础地址，如 http://staffos-backend:4510
    STAFFOS_HOST: str = ""  # 外部访问域名，如 https://staffos.example.com（废弃，保留兼容）
    LLM_PROXY_URL: str = ""  # 独立 LLM Proxy 服务外部地址，如 https://llm-proxy.example.com
    LLM_PROXY_INTERNAL_URL: str = ""  # K8s 集群内网地址，用于 openclaw.json 中的 baseUrl（绕过 ALB）
    # 平台自身推理（会话标题、智能体分诊、全局调度）的 LLM Proxy 凭证。
    # 与 llm-proxy 的 PLATFORM_API_KEY 同值，是平台推理的唯一凭证来源。
    LLM_PROXY_PLATFORM_KEY: str = ""
    # 平台内部推理的超时基准（秒）。**所有**内部推理的超时都从这两个值派生
    # （见 llm_internal 的 DEFAULT / INTERACTIVE / LONG 三档），因为它们等的是同一个
    # 系统默认模型 —— 换一套慢模型部署时该一起变。
    #
    # 默认模型是带思考的开源模型（qwen3 一类）时，一次几百 token 的决策实测要 30s+，
    # 值给小了会稳定超时——而超时的表现是**静默降级**（分诊退回规则匹配、标题退回
    # 截断首问），不报错，所以调这个值前先看 llm_internal 的 warning。
    LLM_INTERNAL_TIMEOUT_S: float = 45.0
    # 用户正在等结果的那些推理（分诊决策、交付核查、首条群消息）单独一档、比上面短：
    # 宁可早一点降级也不让人对着转圈干等。
    LLM_INTERNAL_INTERACTIVE_TIMEOUT_S: float = 25.0

    # ── Agent API（AI 员工 Pod 回调后端的内网地址）────────
    AGENT_API_BASE_URL: str = "http://localhost:4510/api/v1"
    SKILL_CALLBACK_SECRET: str = ""
    ALLOW_LEGACY_SKILL_CALLBACKS: bool = False

    # ── Agent Tunnel（实例通过 WebSocket 主动连接后端的地址）────
    TUNNEL_BASE_URL: str = ""

    # ── Skill Webhook（技能创建回调地址）──────────────────
    STAFFOS_WEBHOOK_BASE_URL: str = ""  # 技能创建 webhook 回调基础 URL，如 https://staffos.example.com

    # ── Docker 实例访问地址（替代 localhost）────────────
    DOCKER_INSTANCE_HOST: str = ""  # Docker 部署时 AI 员工的访问域名，留空则使用 localhost

    # ── 容器终端（Docker exec bash）─────────────────────
    TERMINAL_ENABLED: bool = True  # 是否启用容器终端入口
    TERMINAL_MAX_SESSIONS_PER_INSTANCE: int = 3  # 单实例并发终端会话上限
    TERMINAL_MAX_SESSION_SECONDS: int = 7200  # 单会话最长时长（秒），超时强制关闭
    TERMINAL_TOKEN_TTL_SECONDS: int = 60  # 终端 WS token 有效期（秒）

    # ── 出站代理（用于访问 OpenAI/Anthropic 等外部 API）────
    HTTPS_PROXY: str = ""

    # ── Platform Namespace（AI 员工 Pod NetworkPolicy 允许访问的后端命名空间）──
    PLATFORM_NAMESPACE: str = _detect_platform_namespace()

    # ── Skill Seed ───────────────────────────────────────
    SEED_SKILLS: bool = True

    # ── 内置智能体（开箱即用的那批 AI 员工）──────────────
    # 首启初始化与后端启动时，把 app/presets/agent_templates 里的平台模板下发成
    # 真正跑起来的实例：全部客居在共享宿主容器里（attach 模式，秒级上线）。
    # 已下发过的模板记在 system_config，用户删掉的不会复活；以后新增模板会补发。
    # 不想要开箱即用体验（例如按需自建的私有化部署）可以整体关掉。
    BUILTIN_AGENTS_AUTO_DEPLOY: bool = True
    # 共享宿主的个数。9 个内置智能体跑在同一个 Python 进程里，per-agent 边际内存
    # 实测在噪声内（见 docs/内置智能体开箱即用方案.md §7.2），所以默认 1 个就够；
    # 真出现资源或可用性压力（宿主挂了内置员工一起下线）时改成 2。
    BUILTIN_AGENTS_HOST_COUNT: int = 1
    # 宿主容器的规格档位，取值对应 /spec-presets 的 key（small / medium / large）。
    # 规格按**并发对话数**定而非按智能体个数定：吃资源的是执行中的工具子进程。
    BUILTIN_AGENTS_HOST_SPEC: str = "large"

    # ── 共享宿主 ─────────────────────────────────────────
    # 用户自建的智能体默认也挂进共享宿主，而不是各自起一个容器：创建从分钟级
    # （拉镜像 + 起容器 + 等就绪）降到秒级，N 个容器收敛成 1 个。方案与取舍见
    # docs/统一宿主承载全部智能体方案.md。
    #
    # 关掉它就回到「一个智能体一个容器」，**存量实例不受影响**——本开关只决定
    # 新建实例的默认载体。想单独给某个实例要独占容器，建实例时传 dedicated=true，
    # 不需要动这里。
    #
    # 打开它意味着接受两件事：宿主挂了全平台智能体一起下线（不再有「自建的不受
    # 影响」兜底），以及引擎版本全局绑定（升级 = 全部一起重启）。上线前应按目标
    # 规模做一次并发压测——现有实测只到 11 个 agent。
    SHARED_HOST_DEFAULT_ATTACH: bool = True

    # 宿主容器由 docker-compose.yml 起，后端只**认领**它在 instances 表里的那一行，
    # 不再自己 docker compose up（方案 §5）。容器归 compose、记录归后端，两边各管
    # 一半，避免「容器在但记录没了」或反过来的孤儿状态。
    #
    # 认领不到（compose 里没这个服务、容器没起、或容器名被改过）会**回落成自己建**，
    # 行为与静态化之前完全一致，只在日志里留一条 warning。所以存量部署升级上来即使
    # 没更新 compose 文件也不会坏。
    #
    # 仅对 docker 形态生效：K8s 没有 compose，宿主仍由后端创建。
    SHARED_HOST_STATIC: bool = True

    # compose 托管的宿主，其引擎网关的**直连地址**（如 http://shared-host:8088）。
    # 配上之后，管 agent（建 / 删 / 启停 / 重载）不再走 `docker exec` 打容器内的
    # 环回口，而是直接请求这个地址 —— 后端与宿主同在一个 compose 网络里，服务名
    # 就是 DNS，比容器名稳，也不需要端口映射。
    #
    # 这是「把共享宿主当普通服务而不是后端建的容器」的第一步：配置一旦生效，
    # agent 管理这条最高频的路径就不再依赖容器名，也不再需要 docker.sock。
    #
    # 取值两种写法：
    #   - 单个 URL：`http://shared-host:8088`，仅在 BUILTIN_AGENTS_HOST_COUNT == 1
    #     时生效（多宿主下没法判断这个地址指的是哪一个，猜错就是 agent 建进了
    #     错误的容器，所以宁可整体回落到 exec）；
    #   - JSON 对象：`{"builtin-host-1":"http://shared-host:8088", ...}`，按宿主
    #     slug 逐个指定，多宿主必须用这种写法。
    #
    # 留空 = 全部走原来的 `docker exec`。K8s 形态、后端自建的独占容器不受影响：
    # 它们的 slug 不在这份配置里，永远走 exec。
    #
    # 注意：直连与环回口的唯一差别是 QwenPaw 的 AuthMiddleware ——
    # 它只在「启用了鉴权且注册过控制台用户」时才拦 /api/。真开了鉴权，直连会拿到
    # 401/403（错误信息里会点明），此时把这项留空退回 exec 即可。
    SHARED_HOST_URL: str = ""

    # 宿主发布到宿主机上的端口，与 compose 里 `${SHARED_HOST_PORT:-4519}:8088` 同值。
    # 只有两处用它，都跟探活无关：拼 ingress_domain 给人看，以及写进
    # env_vars.DOCKER_HOST_PORT 让新建独占实例的端口分配避开它。
    #
    # 以前这个值是 `docker inspect` 出来的。端口本来就是**部署时决定**的，向 docker
    # 反问一遍并没有让它更准，只是多了一条对容器名的依赖，所以改读部署方的声明。
    # 仅在该宿主按普通服务对待（配了 SHARED_HOST_URL）时生效。
    SHARED_HOST_PORT: int = 4519

    # ── 全局调度超时 ─────────────────────────────────────
    # 委派（把子任务交给一位 AI 员工执行）的**静默超时**（秒）。
    # 只要智能体还在产出数据（正文、工具事件、思考、心跳），就持续等待，
    # 不会因为总时长到了就杀掉一个正在干活的 Agent。
    # 只有流上连续无数据超过此值时才判定超时。
    # 智能体执行脚本、安装依赖等操作可能持续数小时，期间心跳保活不应被判超时。
    DISPATCH_DELEGATION_IDLE_TIMEOUT_S: float = 600.0
    # 调度编排中单次委派的静默超时（秒）。比委派默认值短一些：
    # 调度是用户等待路径，多人时还要留出汇总时间。
    DISPATCH_PER_DELEGATION_IDLE_TIMEOUT_S: float = 300.0
    # 一次编排中所有委派的总时长预算（秒）。超出后剩余成员标记 skipped，
    # 用已有结果汇总 —— 拿到部分交付好过整体超时。
    DISPATCH_TOTAL_BUDGET_S: float = 1800.0
    # 调度建出来的协作群多少天没有新消息就自动归档（从办公室列表里收起来，
    # 数据不删，仍可从任务会话回看）。建群不再需要用户手动「保存为群组」，
    # 代价是列表会长胖，靠这个兜。置 0 关闭自动归档。
    DISPATCH_GROUP_ARCHIVE_DAYS: int = 14
    # 归档扫描的间隔（秒）。归档是清理而不是实时性要求，半天一次足够。
    DISPATCH_GROUP_ARCHIVE_INTERVAL_S: float = 6 * 3600.0

    # ── 日志审计 ─────────────────────────────────────────
    # 模型请求/响应原文保留多少天。到期只清原文，token、耗时、状态码与
    # 原文 sha256 全部留着 —— 清理的是内容，不是记录。
    # 置 0 = 永久保留（合规要求长留存的场合），此时清理任务不启动。
    TRACE_BODY_RETENTION_DAYS: int = 30

    # ── Skill Registries ─────────────────────────────────
    # JSON array of registry configs（type: clawhub）。
    # clawhub 即 ClawHub 兼容 /api/v1 协议，SkillHub 采用此协议。
    # 配置后技能市场聚合各源，并支持已安装技能更新检查 + 一键更新。
    # 示例（对接 SkillHub，部署地址按实际填写）：
    # [{"type":"clawhub","id":"clawhub","url":"https://skills.example.com","api_key":"","name":"SkillHub"}]
    SKILL_REGISTRIES: str = ""

    # ── 安全插件链 ───────────────────────────────────────
    # JSON array，元素形如
    # {"id":"approval-channel","enabled":true,"priority":5,"config":{}}
    # 可用 id 见 app/services/security/plugins/。
    #
    # **默认空 = 一个插件都不加载 = 现有行为不变。** 这是刻意的：启用
    # approval-channel 会给每一次工具调用插一道人工闸，是运行时行为的重大改变，
    # 该由部署方显式打开，而不是随一次升级悄悄生效。
    #
    # 在此之前，工具审批策略（AgentTemplateSpec 的 permission_policy）只是一份
    # **声明**——能查、能审计，但不拦截实际调用。GET /instances/{id}/permissions
    # 的 enforced 字段会如实报告这一点。
    SECURITY_PLUGINS: str = ""


    # ── S3 兼容对象存储 ─────────────────────────────────
    S3_ENDPOINT: str = ""
    S3_REGION: str = ""
    S3_BUCKET: str = ""
    S3_ACCESS_KEY_ID: str = ""
    S3_SECRET_ACCESS_KEY: str = ""
    S3_KEY_PREFIX: str = ""

    # ── 本地文件存储（S3 未配置时自动启用）─────────────────
    LOCAL_STORAGE_DIR: str = ""

    # ── 匿名安装遥测（CE-only）─────────────────────────────
    TELEMETRY_ENABLED: bool = True
    POSTHOG_HOST: str = "https://us.i.posthog.com"
    POSTHOG_API_KEY: str = "phc_qdVoTVCcHEzgwhZVwtPuu6BeoTJPGNQskeUBcXVxnxuF"

    # ── CORS ─────────────────────────────────────────────
    # NoDecode 阻止 pydantic-settings 在 sources 层自动 json.loads，改由下面 validator 自己处理，
    # 这样如果 env 里的值被 shell/YAML 吃掉双引号变成非法 JSON 也不会启动崩溃
    CORS_ORIGINS: Annotated[list[str], NoDecode] = [
        "http://localhost:4517",
        "http://localhost:4518",
    ]

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def _parse_cors_origins(cls, v: object) -> object:
        # 兼容三种格式：
        # 1) JSON 数组：'["http://a","http://b"]' → json.loads
        # 2) 逗号分隔字符串：'http://a,http://b' → split
        # 3) 未引号的伪数组（shell/YAML 吃掉引号后）：'[http://a,http://b]' → 脱括号后 split
        if isinstance(v, str):
            stripped = v.strip()
            if not stripped:
                return []
            if stripped.startswith("["):
                try:
                    return json.loads(stripped)
                except json.JSONDecodeError:
                    inner = stripped.strip("[]").strip()
                    return [item.strip() for item in inner.split(",") if item.strip()]
            return [item.strip() for item in stripped.split(",") if item.strip()]
        return v


settings = Settings()


def _strip_api_path(base_url: str) -> str:
    parsed = urlsplit(base_url.rstrip("/"))
    if not parsed.scheme or not parsed.netloc:
        return base_url.rstrip("/")
    path = parsed.path.rstrip("/")
    for suffix in ("/api/v1", "/api"):
        if path.endswith(suffix):
            path = path[: -len(suffix)]
            break
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", "")).rstrip("/")


def get_staffos_webhook_base_url(cfg: Settings | None = None) -> str:
    active_settings = cfg or settings
    candidates = [
        getattr(active_settings, "STAFFOS_WEBHOOK_BASE_URL", ""),
        getattr(active_settings, "STAFFOS_HOST", ""),
        _strip_api_path(getattr(active_settings, "AGENT_API_BASE_URL", "")),
    ]
    for candidate in candidates:
        normalized = candidate.rstrip("/") if candidate else ""
        if normalized:
            return normalized
    return ""
