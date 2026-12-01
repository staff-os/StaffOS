"""Instance-related schemas."""

from datetime import datetime

from pydantic import BaseModel, Field, model_validator

from app.utils.display_status import compute_display_status


class WorkspaceBrief(BaseModel):
    id: str
    name: str


class InstanceInfo(BaseModel):
    id: str
    name: str
    slug: str = ""
    cluster_id: str
    namespace: str
    image_version: str
    replicas: int
    available_replicas: int = 0
    status: str
    health_status: str = "unknown"
    display_status: str = ""
    service_type: str
    ingress_domain: str | None = None
    compute_provider: str = "k8s"
    runtime: str = "openclaw"
    # 绑定的托管环境。空 = 未绑定，规格与出口策略沿用全局配置 + 本实例的
    # advanced_config。前端据此在详情页显示环境名与其 networking 生效范围。
    environment_id: str | None = None
    endpoint_url: str | None = None
    storage_class: str | None = None
    storage_size: str = "80Gi"
    advanced_config: str | None = None
    pending_config: str | None = None
    created_by: str
    created_at: datetime
    updated_at: datetime
    my_role: str | None = None
    # private=仅成员可见；org=组织内共享（其他成员只读可对话）
    agent_visibility: str = "private"
    # 平台下发的内置智能体：前端据此打「官方」徽标并隐藏编辑入口。
    # 用户按同一模板自建的实例 template_slug 相同，但这一位是 false。
    is_builtin: bool = False
    workspaces: list[WorkspaceBrief] = []
    terminal_supported: bool = False
    # 客居实例：进程跑在共享宿主的容器里，自己没有容器 / 端口 / PVC。
    # 前端据此收掉容器级的操作入口（重建、切引擎版本、改规格）——那些动作要么
    # 会波及同容器的邻居，要么写进 DB 也不会生效。
    host_instance_id: str | None = None
    is_guest: bool = False

    model_config = {"from_attributes": True}

    @model_validator(mode="after")
    def _fill_display_status(self) -> "InstanceInfo":
        if not self.display_status:
            self.display_status = compute_display_status(self.status, self.health_status)
        # Docker 编排方式支持容器终端（bash），K8s 暂不支持
        self.terminal_supported = self.compute_provider == "docker"
        self.is_guest = bool(self.host_instance_id)
        return self


class UpdateConfigRequest(BaseModel):
    """实例配置修改请求（滚动更新）。"""
    image_version: str | None = Field(default=None, max_length=100)
    cpu_request: str | None = Field(default=None, max_length=20)
    cpu_limit: str | None = Field(default=None, max_length=20)
    mem_request: str | None = Field(default=None, max_length=20)
    mem_limit: str | None = Field(default=None, max_length=20)
    env_vars: dict[str, str] | None = Field(default=None, max_length=200)
    replicas: int | None = Field(default=None, ge=0, le=10)
    advanced_config: dict | None = None


class RenameInstanceRequest(BaseModel):
    """实例重命名请求。"""
    name: str = Field(..., min_length=1, max_length=100)


class ContainerInfo(BaseModel):
    name: str
    image: str
    ready: bool
    restart_count: int
    state: str  # running / waiting / terminated


class PodInfo(BaseModel):
    name: str
    status: str
    node: str | None = None
    ip: str | None = None
    cpu_used: str | None = None
    memory_used: str | None = None
    restart_count: int = 0
    started_at: datetime | None = None
    containers: list[ContainerInfo] = []


class ServiceInfo(BaseModel):
    name: str
    type: str
    cluster_ip: str | None = None
    external_ip: str | None = None
    ports: list[dict] = []


class K8sEvent(BaseModel):
    type: str  # Normal / Warning
    reason: str
    message: str
    first_seen: datetime | None = None
    last_seen: datetime | None = None
    count: int = 1


class InstanceDetail(InstanceInfo):
    cpu_request: str
    cpu_limit: str
    mem_request: str
    mem_limit: str
    env_vars: dict[str, str] = {}
    pods: list[PodInfo] = []
    service_info: ServiceInfo | None = None
    events: list[K8sEvent] = []
