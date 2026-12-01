"""Pydantic schemas for SOP management."""

from datetime import datetime

from pydantic import BaseModel, Field

# -- SOP Node / Edge create payloads --


class SopNodeCreate(BaseModel):
    node_id: str = Field(..., max_length=64)
    type: str = Field("collect_info", max_length=32)
    name: str = Field(..., max_length=256)
    instruction: str | None = None
    optional: bool = False
    condition: str | None = None
    expected_user_info: list[str] = []
    allowed_actions: list[str] = []
    knowledge_scope: dict = {}
    retry_policy: dict = {}
    extra_metadata: dict = {}


class SopEdgeCreate(BaseModel):
    source_node_id: str = Field(..., max_length=64)
    next_node_id: str = Field(..., max_length=64)
    condition: str | None = None
    priority: int = 0
    label: str | None = Field(None, max_length=128)


# -- SOP create / update --


class SopCreateRequest(BaseModel):
    name: str = Field(..., max_length=128)
    slug: str = Field(..., max_length=128)
    description: str | None = None
    trigger_intents: list[str] = []
    goal: list[str] = []
    required_info: list[str] = []
    nodes: list[SopNodeCreate] = []
    edges: list[SopEdgeCreate] = []
    start_node_id: str | None = None
    terminal_node_ids: list[str] = []


class SopUpdateRequest(BaseModel):
    name: str | None = None
    description: str | None = None
    trigger_intents: list[str] | None = None
    goal: list[str] | None = None
    required_info: list[str] | None = None
    nodes: list[SopNodeCreate] | None = None
    edges: list[SopEdgeCreate] | None = None
    start_node_id: str | None = None
    terminal_node_ids: list[str] | None = None


# -- SOP response schemas --


class SopNodeInfo(BaseModel):
    id: str
    sop_id: str
    node_id: str
    type: str
    name: str
    instruction: str | None
    optional: bool
    condition: str | None
    expected_user_info: list[str]
    allowed_actions: list[str]
    knowledge_scope: dict
    retry_policy: dict
    extra_metadata: dict
    sort_order: int

    model_config = {"from_attributes": True}


class SopEdgeInfo(BaseModel):
    id: str
    sop_id: str
    source_node_id: str
    next_node_id: str
    condition: str | None
    priority: int
    label: str | None

    model_config = {"from_attributes": True}


class SopInfo(BaseModel):
    """SOP full info (with nodes and edges)."""

    id: str
    name: str
    slug: str
    description: str | None
    org_id: str | None
    status: str
    version: str
    created_by: str | None
    compiled_skill_id: str | None
    trigger_intents: list[str]
    goal: list[str]
    required_info: list[str]
    start_node_id: str | None
    terminal_node_ids: list[str]
    nodes: list[SopNodeInfo]
    edges: list[SopEdgeInfo]
    created_at: datetime | None
    updated_at: datetime | None

    model_config = {"from_attributes": True}


class SopListItem(BaseModel):
    id: str
    name: str
    slug: str
    description: str | None
    status: str
    version: str
    compiled_skill_id: str | None
    node_count: int
    created_at: datetime | None
    updated_at: datetime | None

    model_config = {"from_attributes": True}


# -- Action payloads --


class SopInstallRequest(BaseModel):
    instance_id: str


class SopPreviewResponse(BaseModel):
    skill_md: str
    short_description: str


class InstanceSopItem(BaseModel):
    """An installed SOP on an instance."""

    instance_skill_id: str
    skill_id: str
    sop_id: str | None
    sop_name: str
    sop_slug: str
    sop_description: str | None
    version: str
    status: str
    installed_at: datetime | None

    model_config = {"from_attributes": True}
