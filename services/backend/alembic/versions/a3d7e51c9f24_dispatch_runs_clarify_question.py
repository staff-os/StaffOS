"""dispatch_runs 加 clarify_question：助手反问的那一句

澄清反问（P2）停在 ``state == 'clarifying'`` 上等用户回话。问题文本要跨请求活着：
用户下一条消息进来时，编排要把「我问的 + 他答的」并进新一轮的目标，只在事件流里
存在的话活不过一次刷新。

单独一列而不是塞进 ``group_plan``：那个字段的含义是「建群方案」，让它同时指代一
句反问，下一个读到的人就得先分辨这条 run 走的哪条路。

server_default 给空串而不是 NULL：存量 run 一条都没走过澄清，"没问过" 与 "问了
但内容为空" 在这里是同一件事，不必用 NULL 再区分一层。

Revision ID: a3d7e51c9f24
Revises: f4c9e1a72b60
Create Date: 2026-08-11

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a3d7e51c9f24"
down_revision: str | None = "f4c9e1a72b60"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "dispatch_runs",
        sa.Column(
            "clarify_question", sa.Text(),
            nullable=False, server_default="",
        ),
    )


def downgrade() -> None:
    op.drop_column("dispatch_runs", "clarify_question")
