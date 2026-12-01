"""llm_usage_logs 允许平台主体的行：user_id / instance_id 可空

平台自己发起的推理（会话标题、智能分派、全局调度，llm-proxy 侧记作
key_source='org'）既没有用户也没有实例，token 花的是系统 key 的钱。这两列
原先是 NOT NULL，llm-proxy 记账时直接撞 NotNullViolation ——

    null value in column "user_id" of relation "llm_usage_logs"

记账在 llm-proxy 里有 try/except 兜着，所以请求不受影响，**但账目静默缺了一
块**，而缺的正是用户在别处完全看不到的那一块：AI 员工的开销还能从会话上溯，
平台自己的开销只有这张表记。llm-proxy 的模型早就把两列声明为可空，是库这边
的约束没跟上。

downgrade 需要先删掉平台主体的行才能加回 NOT NULL —— 那些行本来就存不进旧
结构，留着会让降级失败。

Revision ID: f4c9e1a72b60
Revises: e8b2f5c74a19
Create Date: 2026-08-11

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f4c9e1a72b60"
down_revision: str | None = "e8b2f5c74a19"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "llm_usage_logs", "user_id",
        existing_type=sa.String(length=36), nullable=True,
    )
    op.alter_column(
        "llm_usage_logs", "instance_id",
        existing_type=sa.String(length=36), nullable=True,
    )


def downgrade() -> None:
    # 平台主体的行在旧结构里无处安放，只能先清掉再收紧约束
    op.execute(
        "DELETE FROM llm_usage_logs WHERE user_id IS NULL OR instance_id IS NULL"
    )
    op.alter_column(
        "llm_usage_logs", "instance_id",
        existing_type=sa.String(length=36), nullable=False,
    )
    op.alter_column(
        "llm_usage_logs", "user_id",
        existing_type=sa.String(length=36), nullable=False,
    )
