"""AgentConfigVersion — AI 员工「有效配置」的不可变快照。

与 ``DeployRecord`` 是**两条互不相干的版本线**，别混：

- ``Instance.current_revision`` + ``DeployRecord`` 记的是**算力**：镜像版本、
  副本数、CPU / 内存 / 存储规格。
- 本表记的是**配置**：技能、MCP、模型、知识库、身份、路由开关。

会话创建时把当时的 ``version`` 钉在 ``WorkbenchSession.agent_config_version`` 上，
用于事后归因（这次任务跑在什么配置上）与变更提示（配置在会话开始后变过没有）。

快照口径与刻意排除的字段见 ``app/services/agent_config_version.py``。
"""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel


class AgentConfigVersion(BaseModel):
    __tablename__ = "agent_config_versions"
    __table_args__ = (
        Index(
            "uq_agent_config_version_instance_version",
            "instance_id",
            "version",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        # 「这个实例最新的配置版本是哪条」是最热的查询（每次开会话都问一次）
        Index(
            "ix_agent_config_version_instance_latest",
            "instance_id",
            "version",
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    instance_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("instances.id"), nullable=False, index=True,
    )
    # 每实例自增，从 1 开始。不用全局自增：用户看到的是「这个员工的 v3」。
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False)
    # 规范化快照的 sha256。no-op 检测靠它：配置没实质变化就复用现有版本，
    # 不产生新行（对位 Managed Agents 的「无变更的 update 不产生新版本」）。
    snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    # 归档而非删除。归档后默认列表查不到，但已经钉了这个版本的会话仍能查到它 ——
    # 归因记录不能因为有人嫌列表长就消失。
    archived_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
