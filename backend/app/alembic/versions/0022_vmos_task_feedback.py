"""Persist VMOS profile task phase and safe user-facing error.

Revision ID: 0022
Revises: 0021
"""

import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("vmos_tasks", sa.Column("phase", sa.String(40), nullable=True))
    op.add_column("vmos_tasks", sa.Column("error_code", sa.String(40), nullable=True))
    op.add_column("vmos_tasks", sa.Column("error_message", sa.String(300), nullable=True))


def downgrade() -> None:
    op.drop_column("vmos_tasks", "error_message")
    op.drop_column("vmos_tasks", "error_code")
    op.drop_column("vmos_tasks", "phase")
