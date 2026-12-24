"""Mining profiles, external references, metric history and reviewable DNA.

Revision ID: 0029
Revises: 0028
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None

JSONType = postgresql.JSONB().with_variant(sa.JSON(), "sqlite")


def upgrade() -> None:
    op.create_table(
        "mining_profiles",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("sources_json", JSONType, nullable=False),
        sa.Column("keywords_json", JSONType, nullable=False),
        sa.Column("filters_json", JSONType, nullable=False),
        sa.Column("scan_interval_hours", sa.Integer(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("scan_requested_at", sa.DateTime(timezone=True)),
        sa.Column("last_scanned_at", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.String(100)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_mining_profiles_user_id", "mining_profiles", ["user_id"])
    op.create_table(
        "mining_search_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("profile_id", sa.Uuid(), sa.ForeignKey("mining_profiles.id", ondelete="SET NULL")),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("query", sa.String(150), nullable=False),
        sa.Column("filters_json", JSONType, nullable=False),
        sa.Column("results_found", sa.Integer(), nullable=False),
        sa.Column("result_ids_json", JSONType, nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("error_code", sa.String(40)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_mining_search_runs_user_id", "mining_search_runs", ["user_id"])
    op.create_table(
        "creative_candidates",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("profile_id", sa.Uuid(), sa.ForeignKey("mining_profiles.id", ondelete="SET NULL")),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("provider_reference_id", sa.String(120), nullable=False),
        sa.Column("url", sa.String(500), nullable=False),
        sa.Column("title", sa.String(500), nullable=False),
        sa.Column("channel_name", sa.String(200), nullable=False),
        sa.Column("channel_id", sa.String(120)),
        sa.Column("thumbnail_url", sa.String(500)),
        sa.Column("published_at", sa.DateTime(timezone=True)),
        sa.Column("duration_seconds", sa.Integer()),
        sa.Column("views", sa.BigInteger()),
        sa.Column("likes", sa.BigInteger()),
        sa.Column("comments", sa.BigInteger()),
        sa.Column("views_velocity", sa.Float()),
        sa.Column("velocity_acceleration", sa.Float()),
        sa.Column("engagement_rate", sa.Float()),
        sa.Column("trend_score", sa.Float()),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("usage_type", sa.String(24), nullable=False),
        sa.Column("metadata_json", JSONType, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("user_id", "provider", "provider_reference_id", name="uq_creative_candidate_provider_ref"),
    )
    for col in ("user_id", "status"):
        op.create_index(f"ix_creative_candidates_{col}", "creative_candidates", [col])
    op.create_index("ix_creative_candidates_user_score", "creative_candidates", ["user_id", "trend_score"])
    op.create_table(
        "creative_metric_snapshots",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("candidate_id", sa.Uuid(), sa.ForeignKey("creative_candidates.id", ondelete="CASCADE"), nullable=False),
        sa.Column("collected_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("views", sa.BigInteger()),
        sa.Column("likes", sa.BigInteger()),
        sa.Column("comments", sa.BigInteger()),
    )
    op.create_index("ix_creative_metric_candidate_time", "creative_metric_snapshots", ["candidate_id", "collected_at"])
    op.create_table(
        "creative_dna",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("candidate_id", sa.Uuid(), sa.ForeignKey("creative_candidates.id", ondelete="CASCADE"), nullable=False),
        sa.Column("data_json", JSONType, nullable=False),
        sa.Column("evidence_type", sa.String(32), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("candidate_id", name="uq_creative_dna_candidate"),
    )
    op.create_index("ix_creative_dna_candidate_id", "creative_dna", ["candidate_id"])


def downgrade() -> None:
    op.drop_table("creative_dna")
    op.drop_table("creative_metric_snapshots")
    op.drop_table("creative_candidates")
    op.drop_table("mining_search_runs")
    op.drop_table("mining_profiles")
