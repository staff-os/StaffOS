"""Instance (OpenClaw deployment) model."""

from datetime import datetime
from enum import Enum

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel


class InstanceStatus(str, Enum):
    creating = "creating"
    pending = "pending"
    deploying = "deploying"
    running = "running"
    learning = "learning"
    restarting = "restarting"
    updating = "updating"
    rebuilding = "rebuilding"
    restoring = "restoring"
    failed = "failed"
    deleting = "deleting"


class ServiceType(str, Enum):
    cluster_ip = "ClusterIP"
    node_port = "NodePort"
    load_balancer = "LoadBalancer"


class Instance(BaseModel):
    __tablename__ = "instances"
    __table_args__ = (
        Index(
            "uq_instances_slug_active",
            "slug",
            unique=True,
            postgresql_where="deleted_at IS NULL",
        ),
    )

    name: Mapped[str] = mapped_column(String(128), nullable=False)
    slug: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    cluster_id: Mapped[str] = mapped_column(String(36), ForeignKey("clusters.id"), nullable=False)
    namespace: Mapped[str] = mapped_column(String(128), nullable=False)
    image_version: Mapped[str] = mapped_column(String(64), nullable=False)
    replicas: Mapped[int] = mapped_column(Integer, default=1, nullable=False)

    # Resource requests/limits
    cpu_request: Mapped[str] = mapped_column(String(16), default="500m", nullable=False)
    cpu_limit: Mapped[str] = mapped_column(String(16), default="2000m", nullable=False)
    mem_request: Mapped[str] = mapped_column(String(16), default="2Gi", nullable=False)
    mem_limit: Mapped[str] = mapped_column(String(16), default="2Gi", nullable=False)

    # Network
    service_type: Mapped[str] = mapped_column(String(16), default=ServiceType.cluster_ip, nullable=False)
    ingress_domain: Mapped[str | None] = mapped_column(String(256), nullable=True)

    # OpenClaw gateway token (Control UI / WebSocket 认证)
    proxy_token: Mapped[str | None] = mapped_column(
        String(64), nullable=True, unique=True, index=True
    )
    # Working Plan API Key (LLM Proxy 认证，格式 staffos-wp-{hex})
    #
    # 这是**平台自己签发的实例级网关 token**，不是上游供应商的密钥。实例配置里写的
    # 一律是它，真实凭据由 LLM Proxy 按 instance+provider 解析（见
    # ``llm_config_service`` 的四条 ``_build_*_provider_payload``）——上游密钥的真值
    # 从来不进实例。
    wp_api_key: Mapped[str | None] = mapped_column(
        String(96), nullable=True, unique=True, index=True
    )
    # 轮换时的上一把 token。新 token 写进实例配置后引擎要重启才会读到，这中间
    # 在途的请求还拿着旧的；留一个宽限窗口让它们跑完，过期即失效。
    # 见 ``services/instance_gateway_token.py`` 与网关的 ``_resolve_instance``。
    wp_api_key_previous: Mapped[str | None] = mapped_column(
        String(96), nullable=True, index=True
    )
    wp_api_key_rotated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # 明文不再入库（P1-E-5）。这把 token 有两种用法，一列存不下：
    #   *_hash —— sha256，网关拿收到的 token 算一遍来**查**是哪个实例；
    #   *_enc  —— AES-256-GCM 密文，平台每次配置同步要把原值**重新写进**实例文件。
    # 只有哈希就复现不出原值（那是 InstanceApiKey 的存法，它只需要校验）；只有密文
    # 就没法按 token 查（密文每次加密都不同，等值匹配不了）。
    #
    # 上面那两个明文列保留但不再写入，老数据由迁移就地转换后清空。彻底删列留到
    # 确认没有旧版 llm-proxy 在跑之后。
    wp_api_key_hash: Mapped[str | None] = mapped_column(
        String(64), nullable=True, index=True
    )
    wp_api_key_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    wp_api_key_previous_hash: Mapped[str | None] = mapped_column(
        String(64), nullable=True, index=True
    )
    wp_api_key_previous_enc: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Config
    env_vars: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON string

    # Namespace quota
    quota_cpu: Mapped[str] = mapped_column(String(16), default="4", nullable=False)
    quota_mem: Mapped[str] = mapped_column(String(16), default="8Gi", nullable=False)
    quota_max_pods: Mapped[int] = mapped_column(Integer, default=20, nullable=False)

    # Storage
    storage_class: Mapped[str | None] = mapped_column(String(64), nullable=True)
    storage_size: Mapped[str] = mapped_column(String(16), default="80Gi", nullable=False)

    # Advanced config (JSON)
    advanced_config: Mapped[str | None] = mapped_column(Text, nullable=True)

    # LLM provider 白名单 (实例级隔离)
    llm_providers: Mapped[list | None] = mapped_column(JSON, nullable=True)

    # Pending config (JSON) -- 两步操作模式: 保存到 DB 但尚未 apply 到 K8s
    pending_config: Mapped[str | None] = mapped_column(Text, nullable=True)

    # LLM 配置待应用标记: DB 已 commit 但 exec 写入 Pod 失败，restart 时需 force-reconfig + sync
    llm_config_pending: Mapped[bool] = mapped_column(Boolean, server_default="false", default=False)

    # Runtime
    available_replicas: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    # Status
    status: Mapped[str] = mapped_column(String(16), default=InstanceStatus.creating, nullable=False)
    health_status: Mapped[str] = mapped_column(String(16), default="unknown", nullable=False)
    current_revision: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    # Runtime platform v2
    compute_provider: Mapped[str] = mapped_column(String(32), default="k8s", nullable=False)
    # 托管环境（沙箱规格的可复用声明，见 models/environment.py）。
    # 空 = 未绑定环境，部署时沿用既有逻辑（全局网络配置 + advanced_config 覆盖
    # + 建实例时传的规格）。存量实例一律为空，行为一个字不变。
    # 下面那些 cpu_* / mem_* / storage_* / compute_provider 列**不因此作废**：
    # 环境是声明，这些列是本次部署解析出来的实际生效值。
    environment_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("environments.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )
    runtime: Mapped[str] = mapped_column(String(32), default="openclaw", nullable=False)
    # 该实例在引擎里对应的 agent 名。多 agent 引擎（qwenpaw）据此定位
    # ``.qwenpaw/workspaces/<agent_key>``；单 agent 引擎（openclaw/hermes）忽略。
    # 存量实例与独占容器一律是 ``default``，共享宿主里的客居实例才用模板 slug。
    # 取值约束见 runtime_registry.is_valid_agent_key。
    agent_key: Mapped[str] = mapped_column(
        String(64), server_default="default", default="default", nullable=False,
    )
    # 客居宿主。为空 = 自己独占一个容器；非空 = 本实例只是宿主容器里的一个
    # qwenpaw agent（见 agent_key），没有自己的容器 / 端口 / PVC。凡是「定位
    # 容器」的操作（文件读写、重启、控制台、备份）都必须先经 instance_carrier
    # 解析到宿主，直接用本行的 slug/namespace 会指向一个不存在的容器。
    # 不加外键：实例是软删的，外键在 soft_delete 面前形同虚设，约束改由
    # instance_carrier 与 delete_instance 的前置检查来守。
    host_instance_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True, index=True,
    )

    # FK
    created_by: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), nullable=False)
    # 所属项目（资源隔离边界）。
    project_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )

    # 旧版布局坐标，可空以兼容存量数据
    workspace_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("workspaces.id", ondelete="SET NULL"), nullable=True, index=True
    )
    hex_position_q: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    hex_position_r: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    agent_display_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    agent_label: Mapped[str | None] = mapped_column(String(128), nullable=True)
    agent_theme_color: Mapped[str | None] = mapped_column(String(7), nullable=True)
    agent_avatar_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    agent_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    agent_style: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # 智能体可见性：private=仅成员可见；global=全局可见
    agent_visibility: Mapped[str] = mapped_column(
        String(16), server_default="private", default="private", nullable=False,
    )
    # 是否参与自动路由（统一工作入口按目标自动派活）。关闭时不进候选池，
    # 但仍可被用户在工作台里手动选中对话。默认关闭 —— 派活给不合适的员工
    # 比不派更糟，接活得是显式意愿。
    auto_dispatch_enabled: Mapped[bool] = mapped_column(
        Boolean, server_default="false", default=False, nullable=False,
    )
    # 是否开启主动跟进（ProactiveScheduler 空闲触发）。默认关闭，仅通用助手
    # 在 builtin_agents 下发时置 True。关闭后调度器跳过此实例，不再因空闲
    # 而自动发起对话。
    proactive_enabled: Mapped[bool] = mapped_column(
        Boolean, server_default="false", default=False, nullable=False,
    )
    # 记忆只读：后端所有写记忆的路径一律拒绝。给处理不可信输入的员工用 ——
    # 官方对记忆注入的警告就是这个意思：让不可信内容写进长期记忆，等于把一次性
    # 的提示注入变成常驻的。
    #
    # **边界**：这拦的是后端写入。智能体在自己 Pod 里直接写 memory/ 目录后端拦
    # 不住，那要在 Pod spec 层把目录挂只读，且要重新部署才生效。见
    # docs/记忆写入版本化与只读.md。
    memory_read_only: Mapped[bool] = mapped_column(
        Boolean, server_default="false", default=False, nullable=False,
    )
    # 平台下发的内置智能体（``app/presets/agent_templates`` 那批）。
    # 与 ``template_slug`` 的区别是「谁建的」——用户按同一模板自建的实例
    # template_slug 相同但本列为 False。前端据此打官方徽标，
    # ``builtin_agents`` 据此判断哪些模板已经下发过。
    is_builtin: Mapped[bool] = mapped_column(
        Boolean, server_default="false", default=False, nullable=False,
    )
    # 内置智能体的共享宿主容器。它只是承载 agent 的一个壳，没有业务身份：
    # 不进任何选人列表、不参与自动路由。
    is_builtin_host: Mapped[bool] = mapped_column(
        Boolean, server_default="false", default=False, nullable=False,
    )

    # 来源模板（智能体模板系统）。记录 slug 而非 id：模板可能被删除，
    # slug + version 足以定位来源并在 P1 做升级 diff。
    template_slug: Mapped[str | None] = mapped_column(String(128), nullable=True)
    template_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # 模板各段落的应用结果（applied / degraded / failed 明细），供详情页展示降级项
    template_apply_result: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    # relationships
    cluster = relationship("Cluster", back_populates="instances")
    creator = relationship("User", back_populates="instances", foreign_keys=[created_by])
    deploy_records = relationship("DeployRecord", back_populates="instance", cascade="save-update, merge")
    workspace = relationship("Workspace", foreign_keys=[workspace_id])
    members = relationship("InstanceMember", back_populates="instance")
