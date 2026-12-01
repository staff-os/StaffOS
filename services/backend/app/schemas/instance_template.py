"""Instance template schemas."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.agent_template_spec import TemplateSpecSummary


class TemplateItemInput(BaseModel):
    type: Literal["skill", "genome"]
    slug: str


class TemplateItemRef(BaseModel):
    type: Literal["skill", "genome"]
    slug: str
    name: str
    short_description: str | None = None
    icon: str | None = None
    skill_count: int | None = None


class InstanceTemplateCreate(BaseModel):
    name: str = Field(..., max_length=128)
    slug: str = Field(..., max_length=128)
    description: str | None = None
    short_description: str | None = Field(None, max_length=256)
    icon: str | None = Field(None, max_length=32)
    items: list[TemplateItemInput] = Field(default_factory=list)
    skill_slugs: list[str] | None = None


class InstanceTemplateFromInstance(BaseModel):
    name: str = Field(..., max_length=128)
    slug: str = Field(..., max_length=128)
    description: str | None = None
    short_description: str | None = Field(None, max_length=256)
    icon: str | None = Field(None, max_length=32)


class InstanceTemplateUpdate(BaseModel):
    name: str | None = Field(None, max_length=128)
    description: str | None = None
    short_description: str | None = Field(None, max_length=256)
    icon: str | None = Field(None, max_length=32)
    items: list[TemplateItemInput] | None = None
    skill_slugs: list[str] | None = None


class SkillRef(BaseModel):
    slug: str
    name: str
    short_description: str | None = None
    category: str | None = None
    icon: str | None = None


class InstanceTemplateInfo(BaseModel):
    id: str
    name: str
    slug: str
    description: str | None = None
    short_description: str | None = None
    icon: str | None = None
    skill_slugs: list[str] = []
    skills: list[SkillRef] = []
    items: list[TemplateItemRef] = []
    source_instance_id: str | None = None
    is_published: bool = True
    is_featured: bool = False
    use_count: int = 0
    created_by: str | None = None
    created_at: datetime | None = None

    # 智能体模板系统（Spec v1）。旧版模板这些字段为默认值，spec_summary 为 None。
    category: str | None = None
    version: str = "1.0.0"
    author: str = "user"
    maturity: str = "stable"
    tags: list[str] = []
    spec_summary: TemplateSpecSummary | None = None

    model_config = {"from_attributes": True}


class TemplatePreflightRequest(BaseModel):
    """创建前的就绪检查入参，字段与向导里已选的值对应，未选则按模板推荐值检查。"""

    runtime: str | None = None
    spec_key: str | None = None
