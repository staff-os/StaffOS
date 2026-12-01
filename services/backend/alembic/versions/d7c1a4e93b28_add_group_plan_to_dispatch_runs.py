"""add group_plan to dispatch_runs

建群方案（群名 / 群目标 / 每位成员一句职责 / 将同步的上下文条数 / 用户的补充
说明）。摆卡时写入，之后要在**另外的请求**里被读三次：confirm 之后据它建群拉
人、刷新页面后重建方案卡、任务完成后渲染建群成功卡。不存下来就得每次重新召回
候选并再问一次 LLM，还未必给出同一个群名。

存量 run 一律 NULL：它们是「决策完直接建群」那套流程留下的，没有方案这个概念。
读取方按 NULL 走原有兜底（群名取目标前 48 字）。

Revision ID: d7c1a4e93b28
Revises: c6a4e2f81d35
Create Date: 2026-08-11

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d7c1a4e93b28"
down_revision: str | None = "c6a4e2f81d35"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "dispatch_runs",
        sa.Column("group_plan", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("dispatch_runs", "group_plan")
