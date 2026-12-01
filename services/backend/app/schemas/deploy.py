"""Deploy-related schemas."""

from datetime import datetime

from pydantic import BaseModel, Field, field_validator

from app.schemas.llm import LlmConfigItem


class DeployRequest(BaseModel):
    cluster_id: str
    name: str
    slug: str | None = Field(None, max_length=63)
    namespace: str | None = None  # auto-generated if not provided
    image_version: str | None = None
    replicas: int = 1
    cpu_request: str = "500m"
    cpu_limit: str = "2000m"
    mem_request: str = "2Gi"
    mem_limit: str = "2Gi"
    env_vars: dict[str, str] = {}
    quota_cpu: str = "4"
    quota_mem: str = "8Gi"
    storage_class: str | None = None
    storage_size: str = "80Gi"
    pvc_access_mode: str | None = None
    advanced_config: dict | None = None  # Volume/Sidecar/Init/Network
    llm_configs: list[LlmConfigItem] | None = None
    template_id: str | None = None
    runtime: str = "qwenpaw"
    # 托管环境。非空时环境声明的算力规格与出口策略**覆盖**本请求里的对应字段
    # ——环境是可复用、可审计的声明，请求里那些是一次性入参。
    # 例外是 dedicated：调用方显式传了就以它为准，见 _apply_environment_to_request。
    environment_id: str | None = None
    # 共享宿主：非空表示不新建容器，而是挂进该宿主容器当一个 agent。此时
    # replicas / cpu / mem / storage / namespace 等容器参数全部不生效。
    host_instance_id: str | None = None
    # 客居实例在宿主引擎里的 agent 名，留空则由 slug 推导。仅 attach 模式有意义。
    agent_key: str | None = Field(None, max_length=64)
    # 要不要独占一个容器。留空 = 交给平台按 SHARED_HOST_DEFAULT_ATTACH 决定
    # （默认挂进共享宿主，秒级起）；True = 一定新建自己的容器，分钟级但资源与
    # 引擎版本独立；False = 一定挂进宿主，挂不上直接报错而不是悄悄起个容器。
    # 显式传了 host_instance_id 时本字段不参与判断——那已经是指名道姓的 attach。
    dedicated: bool | None = None

    @field_validator("storage_size")
    @classmethod
    def validate_min_storage(cls, v: str) -> str:
        val = v.strip()
        gi = 0.0
        if val.endswith("Ti"):
            gi = float(val[:-2]) * 1024
        elif val.endswith("Gi"):
            gi = float(val[:-2])
        elif val.endswith("Mi"):
            gi = float(val[:-2]) / 1024
        else:
            gi = float(val) if val else 0.0
        if gi < 20:
            raise ValueError("存储空间最低为 20Gi")
        return v


class PrecheckItem(BaseModel):
    name: str
    status: str  # pass / fail / warning
    message: str


class PrecheckResult(BaseModel):
    passed: bool
    items: list[PrecheckItem] = []


class DeployProgress(BaseModel):
    deploy_id: str
    step: int
    total_steps: int
    current_step: str
    status: str  # in_progress / success / failed
    message: str | None = None
    percent: float = 0.0
    logs: list[str] | None = None  # 当前步骤的诊断日志行
    step_names: list[str] | None = None  # 仅首次事件携带完整步骤名列表


class DeployRecordInfo(BaseModel):
    id: str
    instance_id: str
    revision: int
    action: str
    image_version: str | None = None
    replicas: int | None = None
    config_snapshot: str | None = None
    status: str
    message: str | None = None
    triggered_by: str
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


class ImageTag(BaseModel):
    tag: str
    digest: str | None = None
    created_at: str | None = None
