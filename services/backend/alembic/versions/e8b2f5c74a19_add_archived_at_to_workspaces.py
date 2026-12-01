"""add archived_at to workspaces

调度建出来的协作群改为「建群即转正」——不再打 is_temporary、不再要用户手动
「保存为群组」，群一建好就出现在办公室列表里。代价是一次性任务的群会把列表
撑爆，靠「N 天无消息自动归档」兜：归档只是从列表里收起来，数据一条不删，
用户仍能从任务会话点回去看。

不复用 is_temporary 表达归档：那个字段的含义是「还没转正」，反过来用会让
「临时」同时指代两种相反的状态。存量为 true 的行保持原样，列表不再据它过滤，
那些群因此重新可见 —— 它们本来就是用户参与过的群，闲置的会被首次扫描收走。

Revision ID: e8b2f5c74a19
Revises: d7c1a4e93b28
Create Date: 2026-08-11

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e8b2f5c74a19"
down_revision: str | None = "d7c1a4e93b28"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "workspaces",
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
    )
    # 办公室列表按 archived_at IS NULL 过滤，且只看非工作台的群
    op.create_index(
        "ix_workspace_active",
        "workspaces",
        ["archived_at"],
        postgresql_where=sa.text("deleted_at IS NULL AND is_workbench = false"),
    )


def downgrade() -> None:
    op.drop_index("ix_workspace_active", table_name="workspaces")
    op.drop_column("workspaces", "archived_at")
