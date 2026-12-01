"""Project schemas — request/response models for project API."""

from datetime import datetime

from pydantic import BaseModel, Field

# ── Request schemas ──────────────────────────────────────


class ProjectCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=256)
    description: str = ""
    objective: str = ""
    workspace_id: str | None = None
    owner_id: str | None = None


class ProjectUpdate(BaseModel):
    title: str | None = Field(None, min_length=1, max_length=256)
    description: str | None = None
    objective: str | None = None
    status: str | None = Field(None, pattern="^(active|completed|archived)$")
    owner_id: str | None = None
    workspace_id: str | None = None


class ProjectDecisionCreate(BaseModel):
    content: str = Field(..., min_length=1)
    decided_by: str
    decided_by_type: str = Field("user", pattern="^(user|agent)$")
    source_session_id: str | None = None
    source_message_id: str | None = None


class ProjectDeliverableCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=256)
    kind: str = Field("note", pattern="^(file|note|link)$")
    storage_key: str | None = None
    content: str | None = None
    url: str | None = None
    source_session_id: str | None = None


# ── Response schemas ─────────────────────────────────────


class ProjectInfo(BaseModel):
    id: str
    title: str
    description: str
    objective: str
    status: str
    is_default: bool = False
    created_by: str
    owner_id: str | None = None
    workspace_id: str | None = None
    created_at: datetime
    updated_at: datetime
    instance_count: int = 0
    kb_count: int = 0
    session_count: int = 0
    case_count: int = 0
    member_count: int = 0
    decision_count: int = 0
    deliverable_count: int = 0


class ProjectDecisionInfo(BaseModel):
    id: str
    project_id: str
    content: str
    decided_by: str
    decided_by_type: str
    source_session_id: str | None = None
    source_message_id: str | None = None
    created_at: datetime


class ProjectDeliverableInfo(BaseModel):
    id: str
    project_id: str
    name: str
    kind: str
    storage_key: str | None = None
    content: str | None = None
    url: str | None = None
    source_session_id: str | None = None
    created_at: datetime


class ProjectMemberCreate(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=36)
    role: str = Field("member", pattern="^(admin|member|viewer)$")


class ProjectMemberUpdate(BaseModel):
    role: str = Field(..., pattern="^(admin|member|viewer)$")
