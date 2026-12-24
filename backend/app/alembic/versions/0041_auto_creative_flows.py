"""Persistent auto creative flows and lineage.

Revision ID: 0041
Revises: 0040
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
revision="0041"
down_revision="0040"
branch_labels=None
depends_on=None

def upgrade():
    op.create_table('creative_flows',
        sa.Column('id', sa.Uuid(), primary_key=True, nullable=False),
        sa.Column('user_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='CASCADE'), primary_key=False, nullable=False),
        sa.Column('name', sa.String(160), primary_key=False, nullable=False),
        sa.Column('status', sa.String(24), primary_key=False, nullable=False),
        sa.Column('settings_json', sa.JSON().with_variant(JSONB(), "postgresql"), primary_key=False, nullable=False),
        sa.Column('last_error', sa.Text(), primary_key=False, nullable=True),
        sa.Column('last_run_at', sa.DateTime(timezone=True), primary_key=False, nullable=True),
        sa.Column('next_run_at', sa.DateTime(timezone=True), primary_key=False, nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), primary_key=False, nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), primary_key=False, nullable=False)
    )
    op.create_index('ix_creative_flows_status', 'creative_flows', ['status'])
    op.create_index('ix_creative_flows_user_id', 'creative_flows', ['user_id'])
    op.create_table('creative_flow_sources',
        sa.Column('id', sa.Uuid(), primary_key=True, nullable=False),
        sa.Column('creative_flow_id', sa.Uuid(), sa.ForeignKey('creative_flows.id', ondelete='CASCADE'), primary_key=False, nullable=False),
        sa.Column('asset_id', sa.Uuid(), sa.ForeignKey('studio_media_assets.id', ondelete='CASCADE'), primary_key=False, nullable=False),
        sa.Column('usage_type', sa.String(24), primary_key=False, nullable=False),
        sa.Column('rights_confirmed', sa.Boolean(), primary_key=False, nullable=False),
        sa.Column('evidence', sa.Text(), primary_key=False, nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), primary_key=False, nullable=False),
        sa.UniqueConstraint('creative_flow_id','asset_id', name='uq_flow_source_asset')
    )
    op.create_index('ix_creative_flow_sources_creative_flow_id', 'creative_flow_sources', ['creative_flow_id'])
    op.create_table('creative_flow_items',
        sa.Column('id', sa.Uuid(), primary_key=True, nullable=False),
        sa.Column('creative_flow_id', sa.Uuid(), sa.ForeignKey('creative_flows.id', ondelete='CASCADE'), primary_key=False, nullable=False),
        sa.Column('dedup_key', sa.String(180), primary_key=False, nullable=False),
        sa.Column('kind', sa.String(20), primary_key=False, nullable=False),
        sa.Column('stage', sa.String(32), primary_key=False, nullable=False),
        sa.Column('title', sa.String(500), primary_key=False, nullable=False),
        sa.Column('candidate_id', sa.Uuid(), sa.ForeignKey('creative_candidates.id', ondelete='SET NULL'), primary_key=False, nullable=True),
        sa.Column('source_id', sa.Uuid(), sa.ForeignKey('creative_flow_sources.id', ondelete='SET NULL'), primary_key=False, nullable=True),
        sa.Column('project_id', sa.Uuid(), sa.ForeignKey('studio_projects.id', ondelete='SET NULL'), primary_key=False, nullable=True),
        sa.Column('analysis_job_id', sa.Uuid(), sa.ForeignKey('studio_media_jobs.id', ondelete='SET NULL'), primary_key=False, nullable=True),
        sa.Column('variant_id', sa.Uuid(), sa.ForeignKey('studio_creative_variants.id', ondelete='SET NULL'), primary_key=False, nullable=True),
        sa.Column('preview_output_id', sa.BigInteger().with_variant(sa.Integer(), "sqlite"), sa.ForeignKey('studio_outputs.id', ondelete='SET NULL'), primary_key=False, nullable=True),
        sa.Column('output_id', sa.BigInteger().with_variant(sa.Integer(), "sqlite"), sa.ForeignKey('studio_outputs.id', ondelete='SET NULL'), primary_key=False, nullable=True),
        sa.Column('parent_id', sa.Uuid(), sa.ForeignKey('creative_flow_items.id', ondelete='SET NULL'), primary_key=False, nullable=True),
        sa.Column('approved_at', sa.DateTime(timezone=True), primary_key=False, nullable=True),
        sa.Column('winner_at', sa.DateTime(timezone=True), primary_key=False, nullable=True),
        sa.Column('data_json', sa.JSON().with_variant(JSONB(), "postgresql"), primary_key=False, nullable=False),
        sa.Column('qa_json', sa.JSON().with_variant(JSONB(), "postgresql"), primary_key=False, nullable=False),
        sa.Column('error_message', sa.Text(), primary_key=False, nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), primary_key=False, nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), primary_key=False, nullable=False),
        sa.UniqueConstraint('creative_flow_id','dedup_key', name='uq_flow_item_key')
    )
    op.create_index('ix_creative_flow_items_creative_flow_id', 'creative_flow_items', ['creative_flow_id'])
    op.create_index('ix_creative_flow_items_stage', 'creative_flow_items', ['stage'])
    op.create_table('creative_flow_jobs',
        sa.Column('id', sa.Uuid(), primary_key=True, nullable=False),
        sa.Column('creative_flow_id', sa.Uuid(), sa.ForeignKey('creative_flows.id', ondelete='CASCADE'), primary_key=False, nullable=False),
        sa.Column('entity_id', sa.Uuid(), sa.ForeignKey('creative_flow_items.id', ondelete='SET NULL'), primary_key=False, nullable=True),
        sa.Column('key', sa.String(180), primary_key=False, nullable=False),
        sa.Column('stage', sa.String(40), primary_key=False, nullable=False),
        sa.Column('status', sa.String(20), primary_key=False, nullable=False),
        sa.Column('progress', sa.Integer(), primary_key=False, nullable=False),
        sa.Column('attempt', sa.Integer(), primary_key=False, nullable=False),
        sa.Column('error_code', sa.String(80), primary_key=False, nullable=True),
        sa.Column('error_message', sa.Text(), primary_key=False, nullable=True),
        sa.Column('started_at', sa.DateTime(timezone=True), primary_key=False, nullable=True),
        sa.Column('finished_at', sa.DateTime(timezone=True), primary_key=False, nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), primary_key=False, nullable=False),
        sa.UniqueConstraint('creative_flow_id','key', name='uq_flow_job_key')
    )
    op.create_index('ix_creative_flow_jobs_creative_flow_id', 'creative_flow_jobs', ['creative_flow_id'])
    op.create_index('ix_creative_flow_jobs_status', 'creative_flow_jobs', ['status'])
    op.create_table('creative_flow_distributions',
        sa.Column('id', sa.Uuid(), primary_key=True, nullable=False),
        sa.Column('creative_flow_id', sa.Uuid(), sa.ForeignKey('creative_flows.id', ondelete='CASCADE'), primary_key=False, nullable=False),
        sa.Column('item_id', sa.Uuid(), sa.ForeignKey('creative_flow_items.id', ondelete='CASCADE'), primary_key=False, nullable=False),
        sa.Column('variant_id', sa.Uuid(), sa.ForeignKey('studio_creative_variants.id', ondelete='CASCADE'), primary_key=False, nullable=False),
        sa.Column('account_id', sa.Uuid(), sa.ForeignKey('accounts.id', ondelete='CASCADE'), primary_key=False, nullable=False),
        sa.Column('post_id', sa.BigInteger().with_variant(sa.Integer(), "sqlite"), sa.ForeignKey('posts.id', ondelete='CASCADE'), primary_key=False, nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), primary_key=False, nullable=False),
        sa.UniqueConstraint('variant_id','account_id', name='uq_flow_variant_account'),
        sa.UniqueConstraint('post_id', name='uq_creative_flow_distributions_post_id')
    )
    op.create_index('ix_creative_flow_distributions_creative_flow_id', 'creative_flow_distributions', ['creative_flow_id'])
    op.create_index('ix_creative_flow_distributions_item_id', 'creative_flow_distributions', ['item_id'])

def downgrade():
    op.drop_table('creative_flow_distributions')
    op.drop_table('creative_flow_jobs')
    op.drop_table('creative_flow_items')
    op.drop_table('creative_flow_sources')
    op.drop_table('creative_flows')
