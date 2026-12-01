"""Organization schemas — 机构（组织架构）。"""

from datetime import datetime

from pydantic import BaseModel, Field


class OrganizationInfo(BaseModel):
    id: str
    name: str
    alias: str | None = None
    description: str | None = None
    code: str | None = None
    path: str
    level: int
    job_grade: str | None = None
    parent_id: str | None = None
    source: str = "local"
    external_id: str | None = None
    last_synced_at: datetime | None = None
    created_at: datetime | None = None
    # 直属人数，仅列表 / 树接口填充
    member_count: int = 0

    model_config = {"from_attributes": True}


class OrganizationNode(OrganizationInfo):
    children: list["OrganizationNode"] = []


class OrganizationCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    parent_id: str | None = None
    alias: str | None = Field(default=None, max_length=256)
    description: str | None = Field(default=None, max_length=512)
    code: str | None = Field(default=None, max_length=64)
    job_grade: str | None = Field(default=None, max_length=32)


class OrganizationUpdate(BaseModel):
    """未传的字段不改；``parent_id`` 显式传 null 表示提为根机构。"""

    name: str | None = Field(default=None, min_length=1, max_length=128)
    parent_id: str | None = None
    alias: str | None = Field(default=None, max_length=256)
    description: str | None = Field(default=None, max_length=512)
    code: str | None = Field(default=None, max_length=64)
    job_grade: str | None = Field(default=None, max_length=32)
