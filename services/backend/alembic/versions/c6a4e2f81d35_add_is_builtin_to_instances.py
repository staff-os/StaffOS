"""add is_builtin / is_builtin_host to instances

``is_builtin``：平台下发的内置智能体标记。``template_slug`` 只说明「按哪个模板
建的」，区分不了「平台开箱下发的」与「用户按同一模板自建的」，而前端要打官方
徽标、下发逻辑要判断哪些模板已经发过，都需要这一位。

``is_builtin_host``：内置智能体客居的共享宿主容器。它只是承载 agent 的壳，没有
业务身份，与平台执行器同等对待（不进选人列表、不参与自动路由）。不复用
``is_platform_executor`` 是因为那一列带「全局至多一个」的唯一索引，而宿主个数由
``BUILTIN_AGENTS_HOST_COUNT`` 决定，可以多于一个。

存量实例两列一律 false：内置下发是本次新增的能力，之前建的实例都是用户自己建
的，因此只加列、不回填。

Revision ID: c6a4e2f81d35
Revises: b3f5d2a91c07
Create Date: 2026-08-11

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c6a4e2f81d35"
down_revision: str | None = "b3f5d2a91c07"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "instances",
        sa.Column(
            "is_builtin", sa.Boolean(),
            nullable=False, server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "instances",
        sa.Column(
            "is_builtin_host", sa.Boolean(),
            nullable=False, server_default=sa.text("false"),
        ),
    )


def downgrade() -> None:
    op.drop_column("instances", "is_builtin_host")
    op.drop_column("instances", "is_builtin")
