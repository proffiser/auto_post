"""Structured Creative Mining audit events.

Revision ID: 0034
Revises: 0033
"""

import sqlalchemy as sa
from alembic import op

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mining_audit_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("candidate_id", sa.Uuid(), sa.ForeignKey("creative_candidates.id", ondelete="SET NULL")),
        sa.Column("post_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
                  sa.ForeignKey("posts.id", ondelete="SET NULL")),
        sa.Column("event_type", sa.String(40), nullable=False),
        sa.Column("details_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("event_type", "post_id", name="uq_mining_audit_published_post"),
    )
    op.create_index("ix_mining_audit_user_time", "mining_audit_events", ["user_id", "created_at"])
    op.create_index("ix_mining_audit_candidate_time", "mining_audit_events", ["candidate_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_mining_audit_candidate_time", table_name="mining_audit_events")
    op.drop_index("ix_mining_audit_user_time", table_name="mining_audit_events")
    op.drop_table("mining_audit_events")
