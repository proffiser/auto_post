"""Scoped credentials for external Studio video uploads.

Revision ID: 0025
Revises: 0024
"""

import sqlalchemy as sa
from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "integration_upload_keys",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("studio_projects.id", ondelete="CASCADE"), nullable=True),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("token_prefix", sa.String(16), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_integration_upload_keys_user_id", "integration_upload_keys", ["user_id"])
    op.create_table(
        "integration_upload_receipts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("key_id", sa.Uuid(), sa.ForeignKey("integration_upload_keys.id", ondelete="CASCADE"), nullable=False),
        sa.Column("idempotency_key", sa.String(80), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("asset_id", sa.Uuid(), sa.ForeignKey("studio_media_assets.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("key_id", "idempotency_key", name="uq_integration_upload_idempotency"),
    )
    op.create_index("ix_integration_upload_receipts_key_created", "integration_upload_receipts", ["key_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_integration_upload_receipts_key_created", table_name="integration_upload_receipts")
    op.drop_table("integration_upload_receipts")
    op.drop_index("ix_integration_upload_keys_user_id", table_name="integration_upload_keys")
    op.drop_table("integration_upload_keys")
