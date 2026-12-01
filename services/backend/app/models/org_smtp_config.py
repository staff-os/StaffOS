"""System SMTP configuration for email sending (global, no org isolation)."""

from sqlalchemy import Boolean, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel


class SystemSmtpConfig(BaseModel):
    __tablename__ = "system_smtp_configs"
    __table_args__ = (
        # 全局只有一条 SMTP 配置。唯一键是常量表达式 (true) —— 每一活行都算出
        # 同一个键值，于是谓词范围内最多只能有一行。索引必须至少有一个键，
        # 不给列会生成 `ON t () WHERE ...` 这种非法 SQL；而 PostgreSQL 的表达式
        # 索引键必须自带一层括号，写成 `ON t (true)` 同样是语法错误，故用
        # ``text("(true)")`` 渲染出 `ON t ((true))`。
        Index(
            "uq_system_smtp_config_active",
            text("(true)"),
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    smtp_host: Mapped[str] = mapped_column(String(255), nullable=False)
    smtp_port: Mapped[int] = mapped_column(Integer, nullable=False, default=587)
    smtp_username: Mapped[str] = mapped_column(String(255), nullable=False)
    smtp_password_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    from_email: Mapped[str] = mapped_column(String(255), nullable=False)
    from_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    use_tls: Mapped[bool] = mapped_column(Boolean, default=True)


OrgSmtpConfig = SystemSmtpConfig
