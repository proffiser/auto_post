"""Allow one candidate to belong to multiple mining profiles.

Revision ID: 0031
Revises: 0030
"""

import sqlalchemy as sa
from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mining_profile_candidates",
        sa.Column("profile_id", sa.Uuid(), sa.ForeignKey("mining_profiles.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("candidate_id", sa.Uuid(), sa.ForeignKey("creative_candidates.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_mining_profile_candidates_candidate_id", "mining_profile_candidates", ["candidate_id"])
    op.execute("""INSERT INTO mining_profile_candidates (profile_id, candidate_id)
                  SELECT profile_id, id FROM creative_candidates WHERE profile_id IS NOT NULL""")


def downgrade() -> None:
    op.drop_table("mining_profile_candidates")
