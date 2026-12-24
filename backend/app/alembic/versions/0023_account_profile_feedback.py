"""Store confirmed phone profile fields and per-field task feedback.

Revision ID: 0023
Revises: 0022
"""

import sqlalchemy as sa
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("accounts", sa.Column("display_name", sa.String(30), nullable=True))
    op.add_column("accounts", sa.Column("profile_bio", sa.String(80), nullable=True))
    op.add_column("accounts", sa.Column("avatar_asset_id", sa.Uuid(), nullable=True))
    op.add_column("vmos_tasks", sa.Column("result_json", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("vmos_tasks", "result_json")
    op.drop_column("accounts", "avatar_asset_id")
    op.drop_column("accounts", "profile_bio")
    op.drop_column("accounts", "display_name")
