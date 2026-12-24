"""Preserve observed metrics for published posts.

Revision ID: 0033
Revises: 0032
"""

import sqlalchemy as sa
from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "post_metric_snapshots",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), primary_key=True),
        sa.Column("post_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
                  sa.ForeignKey("posts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("views", sa.BigInteger(), nullable=True),
        sa.Column("likes", sa.BigInteger(), nullable=True),
        sa.Column("comments", sa.BigInteger(), nullable=True),
        sa.Column("shares", sa.BigInteger(), nullable=True),
        sa.Column("extra_json", sa.JSON(), nullable=True),
    )
    op.create_index("ix_post_metric_snapshots_post_time", "post_metric_snapshots",
                    ["post_id", "observed_at"])


def downgrade() -> None:
    op.drop_index("ix_post_metric_snapshots_post_time", table_name="post_metric_snapshots")
    op.drop_table("post_metric_snapshots")
