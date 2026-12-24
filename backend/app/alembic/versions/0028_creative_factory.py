"""Persist Creative Factory sources and reviewable variant plans.

Revision ID: 0028
Revises: 0027
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "studio_creative_sources",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("asset_id", sa.Uuid(), sa.ForeignKey("studio_media_assets.id", ondelete="CASCADE"), nullable=False),
        sa.Column("category", sa.String(30), nullable=False),
        sa.Column("license_type", sa.String(30), nullable=False),
        sa.Column("analysis_status", sa.String(20), nullable=False),
        sa.Column("analysis_job_id", sa.Uuid(), sa.ForeignKey("studio_media_jobs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("metadata_json", postgresql.JSONB().with_variant(sa.JSON(), "sqlite"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("user_id", "asset_id", name="uq_creative_source_user_asset"),
    )
    op.create_index("ix_studio_creative_sources_user_id", "studio_creative_sources", ["user_id"])
    op.create_index("ix_studio_creative_sources_asset_id", "studio_creative_sources", ["asset_id"])
    op.create_table(
        "studio_creative_variants",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("studio_projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_id", sa.Uuid(), sa.ForeignKey("studio_creative_sources.id", ondelete="CASCADE"), nullable=False),
        sa.Column("analysis_job_id", sa.Uuid(), sa.ForeignKey("studio_media_jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("plan_index", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("plan_json", postgresql.JSONB().with_variant(sa.JSON(), "sqlite"), nullable=False),
        sa.Column("generation_seed", sa.BigInteger(), nullable=False),
        sa.Column("preview_output_id", sa.BigInteger(), sa.ForeignKey("studio_outputs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("output_id", sa.BigInteger(), sa.ForeignKey("studio_outputs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("analysis_job_id", "plan_index", name="uq_creative_variant_job_index"),
    )
    for column in ("user_id", "project_id", "source_id", "analysis_job_id", "status"):
        op.create_index(f"ix_studio_creative_variants_{column}", "studio_creative_variants", [column])


def downgrade() -> None:
    op.drop_table("studio_creative_variants")
    op.drop_table("studio_creative_sources")
