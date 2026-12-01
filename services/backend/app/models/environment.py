"""Environment —— 托管环境（沙箱规格）的可复用声明。

对位 Managed Agents 四元对象模型里唯一一个我们此前没有独立对象的概念。
规格此前散在 ``Instance`` 的 ``cpu_*`` / ``mem_*`` / ``storage_*`` /
``image_version`` / ``compute_provider``，网络策略散在 ``system_configs`` 的五个
键与 ``Instance.advanced_config.network``。

**本表不取代那些列**，两者是「声明」与「本次实际生效值」的关系：环境可被多个
实例引用，实例上的列记录这次部署解析出来的结果。拆 ``Instance`` 是另一件事
（调研文档 P2-13 第四期，要设计评审）。

**刻意不做版本化**——官方自陈环境不做版本管理，我们照做，改用 ``config_hash``
回答「实例部署之后环境改过没有」。加一张版本表只会让「环境有版本、但版本不影响
已部署的 Pod」这个误解更深。

配置结构与校验规则见 ``app/schemas/environment.py``，设计与边界见
``docs/托管环境Environment对象.md``。
"""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel


class EnvironmentStatus:
    active = "active"
    # 归档 = 只读。存量实例继续跑，但不能再改、也不能挂给新实例。
    # 与官方一致：归档不是删除的委婉说法，被引用的配置不该凭空消失。
    archived = "archived"


class Environment(BaseModel):
    __tablename__ = "environments"
    __table_args__ = (
        Index(
            "uq_environments_name_active",
            "name",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index(
            "ix_environments_status",
            "status",
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    # 官方建议「使用唯一且具有描述性的 name 以便区分不同的环境」。这里把「唯一」
    # 从建议升成约束——环境是要被人按名字挑的，重名等于挑错。
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(String(512), nullable=True)

    # CloudConfig | SelfHostedConfig 的序列化，判别键是 ``type``。
    config: Mapped[dict] = mapped_column(JSONB, nullable=False)
    # 规范化 config 的 sha256。实例部署时抄一份到 DeployRecord 侧的记录里，
    # 之后比对就知道「这个实例跑的是不是环境现在这份配置」。
    config_hash: Mapped[str] = mapped_column(String(64), nullable=False)

    status: Mapped[str] = mapped_column(
        String(16), default=EnvironmentStatus.active,
        server_default=EnvironmentStatus.active, nullable=False,
    )
    archived_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )

    # 作用域。空 = 平台级，所有机构可见可用。
    org_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)

    created_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False,
    )

    @property
    def is_archived(self) -> bool:
        return self.status == EnvironmentStatus.archived
