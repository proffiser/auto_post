"""Track observed growth windows and channel-relative performance.

Revision ID: 0032
Revises: 0031
"""

import sqlalchemy as sa
from alembic import op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for name in ("views_velocity_1h", "views_velocity_6h", "views_velocity_24h",
                 "relative_performance_score"):
        op.add_column("creative_candidates", sa.Column(name, sa.Float(), nullable=True))
    op.add_column("creative_candidates", sa.Column("channel_subscribers", sa.BigInteger(), nullable=True))


def downgrade() -> None:
    op.drop_column("creative_candidates", "channel_subscribers")
    for name in ("relative_performance_score", "views_velocity_24h",
                 "views_velocity_6h", "views_velocity_1h"):
        op.drop_column("creative_candidates", name)
