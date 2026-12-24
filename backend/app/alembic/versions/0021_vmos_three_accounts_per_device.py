"""Allow up to three account bindings per VMOS device.

Revision ID: 0021
Revises: 0020
"""

import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_index("ix_accounts_vmos_pad_code", table_name="accounts")
    op.create_index("ix_accounts_vmos_pad_code", "accounts", ["vmos_pad_code"])
    op.create_index(
        "uq_vmos_tasks_active_pad", "vmos_tasks", ["pad_code"], unique=True,
        postgresql_where=sa.text("status NOT IN ('success', 'failed', 'cancelled', 'uncertain')"),
        sqlite_where=sa.text("status NOT IN ('success', 'failed', 'cancelled', 'uncertain')"),
    )


def downgrade() -> None:
    op.drop_index("uq_vmos_tasks_active_pad", table_name="vmos_tasks")
    op.drop_index("ix_accounts_vmos_pad_code", table_name="accounts")
    op.create_index("ix_accounts_vmos_pad_code", "accounts", ["vmos_pad_code"], unique=True)
