"""Retire obsolete skill tables and columns

Drops obsolete tables (genomes, gene_effect_logs, gene_ratings,
genome_ratings, evolution_events) and removes obsolete columns
from genes and instance_genes.

Revision ID: e147b3164a13
Revises: 6de220488d5c
Create Date: 2026-08-06 18:24:36.003999

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e147b3164a13'
down_revision: Union[str, Sequence[str], None] = '6de220488d5c'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """删除旧表并简化技能相关列。"""
    # 1. Drop FK columns from instance_genes (must happen before dropping genomes table)
    op.drop_column('instance_genes', 'genome_id')
    op.drop_column('instance_genes', 'agent_self_eval')
    op.drop_column('instance_genes', 'variant_published')

    # 2. 删除技能表的旧列
    op.drop_column('genes', 'effectiveness_score')

    # 3. 先删子表再删关联表
    op.drop_table('evolution_events')
    op.drop_table('gene_effect_logs')

    op.drop_index('uq_gene_rating_user', table_name='gene_ratings')
    op.drop_table('gene_ratings')

    op.drop_index('uq_genome_rating_user', table_name='genome_ratings')
    op.drop_table('genome_ratings')

    op.drop_index('uq_genomes_slug_org_active', table_name='genomes')
    op.drop_table('genomes')


def downgrade() -> None:
    """恢复旧表和列。"""
    # genomes
    op.create_table(
        'genomes',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=128), nullable=False),
        sa.Column('slug', sa.String(length=128), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('short_description', sa.String(length=256), nullable=True),
        sa.Column('icon', sa.String(length=32), nullable=True),
        sa.Column('gene_slugs', sa.Text(), nullable=True),
        sa.Column('config_override', sa.Text(), nullable=True),
        sa.Column('install_count', sa.Integer(), nullable=False),
        sa.Column('avg_rating', sa.Float(), nullable=False),
        sa.Column('is_featured', sa.Boolean(), nullable=False),
        sa.Column('is_published', sa.Boolean(), nullable=False),
        sa.Column('created_by', sa.String(length=36), nullable=True),
        sa.Column('org_id', sa.String(length=36), nullable=True),
        sa.Column('visibility', sa.String(length=16), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        'uq_genomes_slug_org_active', 'genomes', ['slug', 'org_id'],
        unique=True, postgresql_where=sa.text('deleted_at IS NULL'),
    )

    # genome_ratings
    op.create_table(
        'genome_ratings',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('genome_id', sa.String(length=36),
                  sa.ForeignKey('genomes.id'), nullable=False),
        sa.Column('user_id', sa.String(length=36),
                  sa.ForeignKey('users.id'), nullable=False),
        sa.Column('rating', sa.Integer(), nullable=False),
        sa.Column('comment', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        'uq_genome_rating_user', 'genome_ratings', ['genome_id', 'user_id'],
        unique=True, postgresql_where=sa.text('deleted_at IS NULL'),
    )

    # gene_ratings
    op.create_table(
        'gene_ratings',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('gene_id', sa.String(length=36),
                  sa.ForeignKey('genes.id'), nullable=False),
        sa.Column('user_id', sa.String(length=36),
                  sa.ForeignKey('users.id'), nullable=False),
        sa.Column('rating', sa.Integer(), nullable=False),
        sa.Column('comment', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        'uq_gene_rating_user', 'gene_ratings', ['gene_id', 'user_id'],
        unique=True, postgresql_where=sa.text('deleted_at IS NULL'),
    )

    # gene_effect_logs
    op.create_table(
        'gene_effect_logs',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('instance_id', sa.String(length=36),
                  sa.ForeignKey('instances.id'), nullable=False),
        sa.Column('gene_id', sa.String(length=36),
                  sa.ForeignKey('genes.id'), nullable=False),
        sa.Column('metric_type', sa.String(length=20), nullable=False),
        sa.Column('value', sa.Float(), nullable=False),
        sa.Column('context', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )

    # evolution_events
    op.create_table(
        'evolution_events',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('instance_id', sa.String(length=36),
                  sa.ForeignKey('instances.id'), nullable=False),
        sa.Column('gene_id', sa.String(length=36), nullable=True),
        sa.Column('genome_id', sa.String(length=36), nullable=True),
        sa.Column('event_type', sa.String(length=32), nullable=False),
        sa.Column('gene_name', sa.String(length=128), nullable=False),
        sa.Column('gene_slug', sa.String(length=128), nullable=True),
        sa.Column('details', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )

    # Restore columns
    op.add_column('genes', sa.Column('effectiveness_score', sa.Float(), nullable=False, server_default='0'))
    op.add_column('instance_genes', sa.Column('genome_id', sa.String(length=36), sa.ForeignKey('genomes.id'), nullable=True))
    op.add_column('instance_genes', sa.Column('agent_self_eval', sa.Float(), nullable=True))
    op.add_column('instance_genes', sa.Column('variant_published', sa.Boolean(), nullable=False, server_default='false'))
