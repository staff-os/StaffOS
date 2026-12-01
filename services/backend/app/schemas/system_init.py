"""首启初始化向导 schemas。"""

from pydantic import BaseModel, Field


class SystemInitRequest(BaseModel):
    """登录前向导提交的默认 LLM 配置。"""

    provider: str = Field(..., max_length=32)
    api_key: str = Field(..., min_length=1)
    label: str | None = Field(None, max_length=128)
    base_url: str | None = None
    api_type: str | None = None
    model: str | None = None  # 选定的默认模型，作为 AI 员工默认模型下发


class SystemInitModelsRequest(BaseModel):
    """登录前向导拉取模型列表的请求。"""

    provider: str = Field(..., max_length=32)
    api_key: str = Field(..., min_length=1)
    base_url: str | None = None
    api_type: str | None = None


class ModelOption(BaseModel):
    id: str
    name: str


class SystemInitStatus(BaseModel):
    initialized: bool
    docker_available: bool


class SystemInitResult(BaseModel):
    ok: bool
    warnings: list[str] = []
    llm_saved: bool = False
    cluster_created: bool = False
    # 内置智能体下发已启动（宿主拉镜像 + 逐个 attach，分钟级，向导不等它）
    builtin_agents_deploying: bool = False
