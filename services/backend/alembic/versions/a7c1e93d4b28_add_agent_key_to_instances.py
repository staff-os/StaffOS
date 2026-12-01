"""add agent_key to instances

多 agent 引擎（qwenpaw）一个容器可并行跑 N 个 agent，各自一套
``.qwenpaw/workspaces/<agent_key>``。该列记录实例在引擎里对应哪个 agent，
路径解析（技能目录、工作区、agent.json、会话清理）据此定位。

存量实例与所有独占容器一律 ``default``，与 ``qwenpaw init --defaults``
建的工作区同名，故服务端默认值即为 ``default``，回填无需额外 UPDATE。
单 agent 引擎（openclaw/hermes）忽略此列。

Revision ID: a7c1e93d4b28
Revises: 064f36cecb73
Create Date: 2026-08-10

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a7c1e93d4b28"
down_revision: str | None = "064f36cecb73"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "instances",
        sa.Column(
            "agent_key",
            sa.String(length=64),
            server_default="default",
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("instances", "agent_key")
