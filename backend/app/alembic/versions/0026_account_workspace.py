"""Independent account classification, saved views and experiments.

Revision ID: 0026
Revises: 0025
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("accounts", sa.Column("classification_json", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False, server_default=sa.text("'{}'")))
    op.add_column("account_proxy_usage", sa.Column("proxy_host", sa.String(255), nullable=True))
    op.create_index("ix_account_proxy_usage_proxy_host", "account_proxy_usage", ["proxy_host"])
    op.create_table(
        "account_saved_views",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("filters_json", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_account_saved_views_user_id", "account_saved_views", ["user_id"])
    op.create_table(
        "account_experiments",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="draft"),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_account_experiments_user_id", "account_experiments", ["user_id"])
    op.create_table(
        "account_experiment_members",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("experiment_id", sa.Uuid(), sa.ForeignKey("account_experiments.id", ondelete="CASCADE"), nullable=False),
        sa.Column("account_id", sa.Uuid(), sa.ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("arm", sa.String(60), nullable=False, server_default="A"),
        sa.UniqueConstraint("experiment_id", "account_id", name="uq_experiment_account"),
    )
    op.create_index("ix_account_experiment_members_experiment_id", "account_experiment_members", ["experiment_id"])
    op.create_index("ix_account_experiment_members_account_id", "account_experiment_members", ["account_id"])


def downgrade() -> None:
    op.drop_table("account_experiment_members")
    op.drop_table("account_experiments")
    op.drop_table("account_saved_views")
    op.drop_index("ix_account_proxy_usage_proxy_host", table_name="account_proxy_usage")
    op.drop_column("account_proxy_usage", "proxy_host")
    op.drop_column("accounts", "classification_json")
