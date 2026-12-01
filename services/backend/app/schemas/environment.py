"""Environment —— 托管环境（沙箱规格）的声明式配置。

对标 Managed Agents 的 ``environments`` 对象：字段名、取值域、校验规则一律照抄，
偏离处在 ``docs/托管环境Environment对象.md`` 逐条写明。三个要点：

- ``type`` 的两个分支对位官方的 ``cloud`` / ``self_hosted``：前者是平台托管的算力
  （k8s / docker / process），后者是经隧道旁挂接入的引擎（``bridges/*``）。
- ``networking`` 只有 **IP / CIDR 形态能强制**——K8s NetworkPolicy 匹配 IP，没有
  DNS 维度。域名形态照收照存，但归入 ``unenforced_hosts`` 明确回显，不假装生效。
- ``packages`` 只做声明与校验，不做运行时安装。我们走镜像烘焙，理由见设计文档 §四。
"""

import hashlib
import ipaddress
import json
import re
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

# 官方支持的六种包管理器，按字母序——官方明确「多个包管理器按字母顺序运行」，
# 这里的顺序就是 package-manifest 接口的输出顺序。
PACKAGE_MANAGERS: tuple[str, ...] = ("apt", "cargo", "gem", "go", "npm", "pip")

# 裸主机名或通配符主机名。刻意不收协议、端口与路径——官方原话是「请指定裸主机名
# 或通配符模式，不要包含 URL 协议、端口或路径」。
_HOSTNAME_RE = re.compile(
    r"^(\*\.)?"
    r"([a-zA-Z0-9]([a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?\.)*"
    r"[a-zA-Z0-9]([a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?$"
)

# 版本固定写法各包管理器不同（npm/cargo/go 用 @，pip 用 ==，gem 用 :），这里只
# 拦「含空白或路径分隔符」这种一定是写错了的，具体写法交给各包管理器自己判。
_PACKAGE_RE = re.compile(r"^[^\s/\\]+$")


def is_ip_or_cidr(value: str) -> bool:
    """判断一项 allowed_hosts 是不是 IP 或 CIDR（即能落进 NetworkPolicy 的那半）。"""
    try:
        ipaddress.ip_network(value, strict=False)
    except ValueError:
        return False
    return True


class PackagesSpec(BaseModel):
    """预装软件包声明。字段名与官方一致，六个包管理器各一个列表。"""

    apt: list[str] = Field(default_factory=list)
    cargo: list[str] = Field(default_factory=list)
    gem: list[str] = Field(default_factory=list)
    go: list[str] = Field(default_factory=list)
    npm: list[str] = Field(default_factory=list)
    pip: list[str] = Field(default_factory=list)

    @field_validator(*PACKAGE_MANAGERS)
    @classmethod
    def validate_package_names(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in value:
            name = item.strip()
            if not name:
                continue
            if not _PACKAGE_RE.match(name):
                raise ValueError(f"非法的包名：{item!r}，不允许含空白或路径分隔符")
            cleaned.append(name)
        return cleaned

    def is_empty(self) -> bool:
        return not any(getattr(self, mgr) for mgr in PACKAGE_MANAGERS)

    def as_manifest(self) -> list[dict]:
        """按包管理器分组的安装清单，字母序——与官方的执行顺序一致。"""
        return [
            {"manager": mgr, "packages": list(getattr(self, mgr))}
            for mgr in PACKAGE_MANAGERS
            if getattr(self, mgr)
        ]


class UnrestrictedNetwork(BaseModel):
    """完全出站，受平台通用黑名单（内网段）限制。官方的默认值。"""

    type: Literal["unrestricted"] = "unrestricted"


class LimitedNetwork(BaseModel):
    """只放行 ``allowed_hosts``。

    两个额外开关的默认值都是 False，与官方一致——最小权限的起点是什么都不开。
    """

    type: Literal["limited"] = "limited"
    allowed_hosts: list[str] = Field(default_factory=list)
    allow_mcp_servers: bool = False
    allow_package_managers: bool = False

    @field_validator("allowed_hosts")
    @classmethod
    def validate_hosts(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in value:
            host = item.strip()
            if not host:
                continue
            if "://" in host:
                raise ValueError(f"allowed_hosts 不能带协议：{item!r}")
            if "/" in host and not is_ip_or_cidr(host):
                raise ValueError(f"allowed_hosts 不能带路径：{item!r}")
            # 端口要在 CIDR 判定之后查：IPv6 地址里的冒号不是端口。
            if not is_ip_or_cidr(host) and ":" in host:
                raise ValueError(f"allowed_hosts 不能带端口：{item!r}")
            if not is_ip_or_cidr(host) and not _HOSTNAME_RE.match(host):
                raise ValueError(f"非法的主机名：{item!r}")
            cleaned.append(host)
        return cleaned

    @model_validator(mode="after")
    def reject_empty_allowlist(self) -> "LimitedNetwork":
        # 空白名单 = 沙箱断网。这是配置事故而不是意图，拦在创建时比让智能体
        # 起来之后一个请求都发不出去要好排查得多。
        if not self.allowed_hosts:
            raise ValueError("limited 模式必须至少声明一个 allowed_hosts")
        return self


NetworkingSpec = Annotated[
    UnrestrictedNetwork | LimitedNetwork,
    Field(discriminator="type"),
]


class ComputeSpec(BaseModel):
    """算力规格。这一段是我们的扩展——官方的沙箱规格不可选，我们的可以。

    刻意复用既有概念而不发明新的：``provider`` 取 ``COMPUTE_REGISTRY`` 的键，
    ``spec_key`` 取 ``spec_presets`` 的档位，``isolation`` 对位「独占容器」与
    「共享宿主客居」这两条既有部署路径。
    """

    provider: Literal["k8s", "docker", "process"] = "k8s"
    # 空 = 部署时按既有逻辑选集群，不在环境里写死。
    cluster_id: str | None = None
    spec_key: str = "medium"
    storage_gi: int = Field(default=40, ge=20, le=2000)
    # isolated —— 一实例一容器一卷；pooled —— 客居共享宿主，按 agent_key 分工作区。
    isolation: Literal["isolated", "pooled"] = "isolated"


class CloudConfig(BaseModel):
    """平台托管算力。对位官方的 ``type: cloud``。"""

    type: Literal["cloud"] = "cloud"
    compute: ComputeSpec = Field(default_factory=ComputeSpec)
    packages: PackagesSpec = Field(default_factory=PackagesSpec)
    networking: NetworkingSpec = Field(default_factory=UnrestrictedNetwork)

    @model_validator(mode="after")
    def packages_need_registry_access(self) -> "CloudConfig":
        # 官方原话：只要环境指定了 packages 就应把 allow_package_managers 设为
        # true，否则请求被拒绝并返回 400，即使注册源主机已列在 allowed_hosts 里
        # 也是如此。照抄——包注册源的实际下载域名远不止列表里那几个。
        if (
            not self.packages.is_empty()
            and isinstance(self.networking, LimitedNetwork)
            and not self.networking.allow_package_managers
        ):
            raise ValueError(
                "声明了 packages 时，limited 网络模式必须开启 allow_package_managers"
            )
        return self


class SelfHostedConfig(BaseModel):
    """经隧道旁挂接入的引擎。对位官方的 ``type: self_hosted``。

    **没有 compute 段**：算力在客户自己的机器上，平台既不申请也不回收。
    ``networking`` 保留是为了让声明完整，但它落不了地——见设计文档 §三末尾。
    """

    type: Literal["self_hosted"] = "self_hosted"
    runtime: str = Field(..., max_length=32)
    networking: NetworkingSpec = Field(default_factory=UnrestrictedNetwork)


EnvironmentConfig = Annotated[
    CloudConfig | SelfHostedConfig,
    Field(discriminator="type"),
]


class NetworkingEnforcement(BaseModel):
    """这份 networking 实际强制了什么。

    存在的理由是**不假装**：一个写了 ``allowed_hosts: ["api.example.com"]`` 却
    实际全放行的环境，比一个明说「这条没生效」的环境危险得多。
    """

    mode: Literal["unrestricted", "limited"]
    enforced_cidrs: list[str] = Field(default_factory=list)
    unenforced_hosts: list[str] = Field(default_factory=list)
    note: str | None = None


_DOMAIN_NOTE = "域名粒度需要出口代理，当前未提供；这些主机未落进 NetworkPolicy"
_SELF_HOSTED_NOTE = "自托管环境的出口由客户侧负责，平台不下发网络策略"


def describe_enforcement(config: CloudConfig | SelfHostedConfig) -> NetworkingEnforcement:
    """把 networking 声明拆成「真强制的」与「只是声明的」两半。"""
    net = config.networking
    if isinstance(net, UnrestrictedNetwork):
        return NetworkingEnforcement(
            mode="unrestricted",
            note=_SELF_HOSTED_NOTE if isinstance(config, SelfHostedConfig) else None,
        )

    if isinstance(config, SelfHostedConfig):
        # 自托管环境一条都强制不了，IP 形态也一样。
        return NetworkingEnforcement(
            mode="limited",
            unenforced_hosts=list(net.allowed_hosts),
            note=_SELF_HOSTED_NOTE,
        )

    enforced = [h for h in net.allowed_hosts if is_ip_or_cidr(h)]
    unenforced = [h for h in net.allowed_hosts if not is_ip_or_cidr(h)]
    return NetworkingEnforcement(
        mode="limited",
        enforced_cidrs=enforced,
        unenforced_hosts=unenforced,
        note=_DOMAIN_NOTE if unenforced else None,
    )


def compute_config_hash(config: dict) -> str:
    """规范化 config 的 sha256。

    环境不做版本化（官方如此，我们照做），但「实例部署之后环境改过没有」这个
    问题仍然要答得出——靠这个 hash，不靠版本表。
    """
    canonical = json.dumps(config, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def parse_config(raw: dict) -> CloudConfig | SelfHostedConfig:
    """把库里的 JSONB 还原成判别联合。存量/手改的脏数据在这里炸，不在下游炸。"""
    from pydantic import TypeAdapter

    return TypeAdapter(EnvironmentConfig).validate_python(raw)


# ── API 入参 / 出参 ────────────────────────────────────────


class EnvironmentCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    config: EnvironmentConfig


class EnvironmentUpdate(BaseModel):
    """全部可选。归档后的环境拒绝 update——归档即只读，与官方一致。"""

    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    config: EnvironmentConfig | None = None


class EnvironmentInfo(BaseModel):
    """环境详情。后三个字段是派生的，不入库。"""

    id: str
    name: str
    description: str | None = None
    config: dict
    config_hash: str
    status: str
    org_id: str | None = None
    created_by: str
    created_at: datetime | None = None
    updated_at: datetime | None = None
    archived_at: datetime | None = None

    networking_enforcement: NetworkingEnforcement | None = None
    packages_manifest: list[dict] = Field(default_factory=list)
    # 引用这份环境的实例数。删除前端要据此灰掉删除按钮。
    instance_count: int = 0

    model_config = {"from_attributes": True}
