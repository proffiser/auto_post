"""Record Creative Mining alerts once per profile and reference.

Revision ID: 0030
Revises: 0029
"""

import sqlalchemy as sa
from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mining_alert_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("profile_id", sa.Uuid(), sa.ForeignKey("mining_profiles.id", ondelete="CASCADE"), nullable=False),
        sa.Column("candidate_id", sa.Uuid(), sa.ForeignKey("creative_candidates.id", ondelete="CASCADE"), nullable=False),
        sa.Column("trend_score", sa.Float()),
        sa.Column("views_velocity", sa.Float()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("profile_id", "candidate_id", name="uq_mining_alert_profile_candidate"),
    )
    op.create_index("ix_mining_alert_events_profile_id", "mining_alert_events", ["profile_id"])
    op.create_index("ix_mining_alert_events_candidate_id", "mining_alert_events", ["candidate_id"])


def downgrade() -> None:
    op.drop_table("mining_alert_events")
