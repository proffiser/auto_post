"""Remember which Android profile owns a VMOS TikTok session.

Revision ID: 0027
Revises: 0026
"""

import sqlalchemy as sa
from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("accounts", sa.Column("vmos_android_user_id", sa.Integer(), nullable=True))
    op.create_index(
        "uq_accounts_vmos_clone_profile", "accounts",
        ["vmos_pad_code", "vmos_android_user_id"], unique=True,
        postgresql_where=sa.text("vmos_android_user_id > 0"),
        sqlite_where=sa.text("vmos_android_user_id > 0"),
    )


def downgrade() -> None:
    op.drop_index("uq_accounts_vmos_clone_profile", table_name="accounts")
    op.drop_column("accounts", "vmos_android_user_id")
