"""instance gateway token: hash + ciphertext, drop plaintext values

Revision ID: d5a71c3e8b94
Revises: c8d3f19b0a47
Create Date: 2026-09-05 19:10:00.000000

网关 token 不再以明文入库（P1-E-5）：``*_hash`` 供网关按收到的 token 查实例，
``*_enc`` 供平台把原值重新写进实例配置文件。两列缺一不可——只有哈希复现不出原值，
只有密文没法按 token 等值查。

**明文列保留、但把值清空**。删列留到确认没有旧版 llm-proxy 在跑之后：那一版只认
明文列，列没了它连回落都做不了。

**上线次序**：llm-proxy 必须先于这次迁移上线。新版网关按哈希查、明文等值作为回落，
两种状态都认；旧版网关只认明文，等这里把明文清掉就查不到任何实例了。

手写而不是 autogenerate：仓库里的 model 与库结构有一批既有漂移（删表、删列、索引
改名），跟着自动生成落地会直接删掉线上数据。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = 'd5a71c3e8b94'
down_revision: Union[str, Sequence[str], None] = 'c8d3f19b0a47'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('instances', sa.Column('wp_api_key_hash', sa.String(length=64), nullable=True))
    op.add_column('instances', sa.Column('wp_api_key_enc', sa.Text(), nullable=True))
    op.add_column(
        'instances', sa.Column('wp_api_key_previous_hash', sa.String(length=64), nullable=True),
    )
    op.add_column('instances', sa.Column('wp_api_key_previous_enc', sa.Text(), nullable=True))
    op.create_index('ix_instances_wp_api_key_hash', 'instances', ['wp_api_key_hash'])
    op.create_index(
        'ix_instances_wp_api_key_previous_hash', 'instances', ['wp_api_key_previous_hash'],
    )

    _convert_existing_tokens()

    # 明文清空。列本身留着，见模块 docstring。
    op.execute(
        "UPDATE instances SET wp_api_key = NULL, wp_api_key_previous = NULL "
        "WHERE wp_api_key IS NOT NULL OR wp_api_key_previous IS NOT NULL"
    )


def _convert_existing_tokens() -> None:
    """把已有的明文 token 就地转成哈希 + 密文。

    逐行处理而不是一条 SQL：加密要用应用的 AES-GCM（每行一个随机 nonce），
    数据库侧没有等价物。实例数量是几十到几百的量级，一次性成本可以忽略。
    """
    import hashlib

    from app.core.security import encrypt_sensitive

    conn = op.get_bind()
    rows = conn.execute(sa.text(
        "SELECT id, wp_api_key, wp_api_key_previous FROM instances "
        "WHERE wp_api_key IS NOT NULL OR wp_api_key_previous IS NOT NULL"
    )).fetchall()

    for row in rows:
        params = {"id": row[0]}
        sets = []
        if row[1]:
            sets += ["wp_api_key_hash = :h", "wp_api_key_enc = :e"]
            params["h"] = hashlib.sha256(row[1].encode("utf-8")).hexdigest()
            params["e"] = encrypt_sensitive(row[1])
        if row[2]:
            sets += ["wp_api_key_previous_hash = :ph", "wp_api_key_previous_enc = :pe"]
            params["ph"] = hashlib.sha256(row[2].encode("utf-8")).hexdigest()
            params["pe"] = encrypt_sensitive(row[2])
        if sets:
            conn.execute(
                sa.text(f"UPDATE instances SET {', '.join(sets)} WHERE id = :id"), params,
            )


def downgrade() -> None:
    """Downgrade schema.

    **明文回不来**：降级只能把新列删掉，原来的明文在 upgrade 里已经清空了。
    真要回到只认明文列的旧版网关，只能从降级前的备份恢复这张表——降级之后
    平台自己也读不出原值了，没法再写回明文列。
    """
    op.drop_index('ix_instances_wp_api_key_previous_hash', table_name='instances')
    op.drop_index('ix_instances_wp_api_key_hash', table_name='instances')
    op.drop_column('instances', 'wp_api_key_previous_enc')
    op.drop_column('instances', 'wp_api_key_previous_hash')
    op.drop_column('instances', 'wp_api_key_enc')
    op.drop_column('instances', 'wp_api_key_hash')
