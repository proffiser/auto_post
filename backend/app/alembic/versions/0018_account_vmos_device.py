"""Bind a VMOS cloud phone to an account.

Revision ID: 0018
Revises: 0017
"""

import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("accounts", sa.Column("vmos_pad_code", sa.String(64), nullable=True))
    op.create_index("ix_accounts_vmos_pad_code", "accounts", ["vmos_pad_code"], unique=True)
    op.create_table(
        "vmos_tasks",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("account_id", sa.Uuid(), sa.ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("post_id", sa.BigInteger(), sa.ForeignKey("posts.id", ondelete="SET NULL"), nullable=True, unique=True),
        sa.Column("pad_code", sa.String(64), nullable=False),
        sa.Column("operation", sa.String(20), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="pending"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_vmos_tasks_account_id", "vmos_tasks", ["account_id"])
    op.create_index("ix_vmos_tasks_pad_code", "vmos_tasks", ["pad_code"])
    op.create_index("ix_vmos_tasks_status", "vmos_tasks", ["status"])


def downgrade() -> None:
    op.drop_index("ix_vmos_tasks_status", table_name="vmos_tasks")
    op.drop_index("ix_vmos_tasks_pad_code", table_name="vmos_tasks")
    op.drop_index("ix_vmos_tasks_account_id", table_name="vmos_tasks")
    op.drop_table("vmos_tasks")
    op.drop_index("ix_accounts_vmos_pad_code", table_name="accounts")
    op.drop_column("accounts", "vmos_pad_code")
