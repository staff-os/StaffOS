"""Pydantic schemas for Skill management."""

from datetime import datetime

from pydantic import BaseModel, Field

# ── Skill ─────────────────────────────────────────


class SkillInfo(BaseModel):
    id: str
    name: str
    slug: str
    description: str | None = None
    short_description: str | None = None
    category: str | None = None
    tags: list[str] = []
    source: str = "official"
    source_ref: str | None = None
    icon: str | None = None
    version: str = "1.0.0"
    manifest: dict | None = None
    dependencies: list[str] = []
    synergies: list[str] = []
    parent_skill_id: str | None = None
    created_by_instance_id: str | None = None
    install_count: int = 0
    avg_rating: float = 0.0
    is_featured: bool = False
    review_status: str | None = None
    is_published: bool = True
    created_by: str | None = None
    visibility: str = "public"
    source_registry: str | None = None
    source_registry_name: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    model_config = {"from_attributes": True}


class SkillListItem(BaseModel):
    id: str
    name: str
    slug: str
    short_description: str | None = None
    category: str | None = None
    tags: list[str] = []
    source: str = "official"
    icon: str | None = None
    version: str = "1.0.0"
    install_count: int = 0
    avg_rating: float = 0.0
    is_featured: bool = False
    parent_skill_id: str | None = None
    created_by_instance_id: str | None = None
    visibility: str = "public"
    source_registry: str | None = None
    source_registry_name: str | None = None

    model_config = {"from_attributes": True}


class SkillCreateRequest(BaseModel):
    name: str = Field(..., max_length=128)
    slug: str = Field(..., max_length=128)
    description: str | None = None
    short_description: str | None = Field(
        None, max_length=256,
        description="当 manifest 包含 skill 时必填，用于 OpenClaw SKILL.md YAML front matter",
    )
    category: str | None = Field(None, max_length=32)
    tags: list[str] = []
    source: str = "official"
    source_ref: str | None = None
    icon: str | None = Field(None, max_length=32)
    version: str = Field("1.0.0", max_length=16)
    manifest: dict | None = None
    dependencies: list[str] = []
    synergies: list[str] = []
    is_featured: bool = False
    is_published: bool = True


# ── Admin Update Requests ────────────────────────


class UpdateSkillRequest(BaseModel):
    name: str | None = None
    description: str | None = None
    short_description: str | None = None
    category: str | None = None
    tags: list[str] | None = None
    icon: str | None = None
    version: str | None = None
    manifest: dict | None = None
    is_featured: bool | None = None
    is_published: bool | None = None


# ── InstanceSkill ─────────────────────────────────


class InstanceSkillInfo(BaseModel):
    id: str
    instance_id: str
    skill_id: str
    status: str = "installing"
    installed_version: str | None = None
    learning_output: str | None = None
    config_snapshot: dict | None = None
    usage_count: int = 0
    installed_at: datetime | None = None
    created_at: datetime | None = None

    skill: SkillListItem | None = None

    model_config = {"from_attributes": True}


class InstallSkillRequest(BaseModel):
    skill_slug: str
    # 乐观锁：带上你读到的配置版本，之后配置有过改动则 409；省略则 last-write-wins。
    # 见 app/services/agent_config_version.py::ensure_version_match
    expected_config_version: int | None = None


class UninstallSkillRequest(BaseModel):
    skill_id: str
    expected_config_version: int | None = None


class UpdateInstanceSkillsRequest(BaseModel):
    skill_ids: list[str] | None = None


# ── Skill Creation ────────────────────────────────


class CreateSkillRequest(BaseModel):
    creation_prompt: str | None = None


class SkillFileItem(BaseModel):
    """Single file within a skill package."""
    path: str = Field(..., description="File relative path, e.g. SKILL.md, helpers/utils.py")
    content: str = Field(..., description="File content")
    encoding: str | None = Field(default=None, description="Optional encoding hint. 'base64' means content is base64-encoded binary data")


class ManualSkillCreate(BaseModel):
    name: str = Field(..., max_length=128)
    slug: str = Field(..., max_length=128)
    description: str | None = None
    short_description: str | None = Field(None, max_length=256)
    version: str = Field("1.0.0", max_length=16)
    skill_files: list[SkillFileItem] = []
    skill_content: str | None = None
    category: str | None = None
    instance_id: str | None = None


# ── Learning Callback ────────────────────────────


class LearningCallbackPayload(BaseModel):
    task_id: str
    instance_id: str
    mode: str  # "learn" | "create" | "forget"
    decision: str  # "direct_install" | "learned" | "failed" | "created" | "forgotten" | "simplified" | "forget_failed"
    content: str | None = None
    skill_files: list[dict] | None = None
    meta: dict | None = None
    reason: str | None = None


# ── Admin ────────────────────────────────────────


class SkillStatsResponse(BaseModel):
    total_skills: int = 0
    total_installs: int = 0
    learning_count: int = 0
    failed_count: int = 0
    agent_created_count: int = 0


class ReviewRequest(BaseModel):
    action: str  # "approve" | "reject"
    reason: str | None = None


class TagStats(BaseModel):
    tag: str
    count: int


class CoInstallPair(BaseModel):
    skill_a_slug: str
    skill_b_slug: str
    co_install_count: int
