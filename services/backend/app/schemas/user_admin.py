"""User admin schemas — 管理端的账号维护。

与 `app.schemas.auth.UserInfo`（登录态自述）区分开：这里是管理视角的账号档案，
额外带机构归属、工号、岗位与数据来源。
"""

from datetime import datetime

from pydantic import BaseModel, Field


class UserOrgRef(BaseModel):
    id: str
    name: str
    path: str

    model_config = {"from_attributes": True}


class UserAdminInfo(BaseModel):
    id: str
    name: str
    username: str | None = None
    email: str | None = None
    phone: str | None = None
    avatar_url: str | None = None
    employee_no: str | None = None
    job_title: str | None = None
    role: str
    is_active: bool = True
    is_super_admin: bool = False
    must_change_password: bool = False
    source: str = "local"
    external_id: str | None = None
    last_synced_at: datetime | None = None
    last_login_at: datetime | None = None
    created_at: datetime | None = None
    primary_org: UserOrgRef | None = None
    organizations: list[UserOrgRef] = []

    model_config = {"from_attributes": True}


class UserCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=6, max_length=200)
    email: str | None = Field(default=None, max_length=256)
    phone: str | None = Field(default=None, max_length=32)
    role: str = "user"
    employee_no: str | None = Field(default=None, max_length=64)
    job_title: str | None = Field(default=None, max_length=128)
    primary_org_id: str | None = None
    organization_ids: list[str] = []
    must_change_password: bool = True


class UserUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    email: str | None = Field(default=None, max_length=256)
    phone: str | None = Field(default=None, max_length=32)
    employee_no: str | None = Field(default=None, max_length=64)
    job_title: str | None = Field(default=None, max_length=128)
    role: str | None = None
    is_active: bool | None = None


class UserOrgAssign(BaseModel):
    primary_org_id: str | None = None
    organization_ids: list[str] = []


class ResetPasswordRequest(BaseModel):
    """不传密码则由服务端随机生成，返回明文供管理员转交。"""

    new_password: str | None = Field(default=None, min_length=6, max_length=200)


class ResetPasswordResult(BaseModel):
    password: str


class SuperAdminUpdate(BaseModel):
    is_super_admin: bool
