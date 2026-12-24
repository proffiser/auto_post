"""Import jobs for Studio media sources.

Revision ID: 0016
Revises: 0015
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "studio_import_jobs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("studio_projects.id", ondelete="SET NULL"), nullable=True),
        sa.Column("source_type", sa.Enum("local_upload", "direct_url", "media_library", "google_drive", "dropbox", "onedrive", "external_provider", name="studio_import_source_type", native_enum=False), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("provider", sa.String(50), nullable=True),
        sa.Column("original_filename", sa.String(255), nullable=True),
        sa.Column("source_metadata_json", sa.JSON().with_variant(JSONB(), "postgresql"), nullable=False),
        sa.Column("status", sa.Enum("queued", "connecting", "downloading", "uploading", "validating", "processing", "ready", "failed", "cancelled", name="studio_import_status", native_enum=False), nullable=False),
        sa.Column("progress", sa.Integer(), nullable=True),
        sa.Column("bytes_total", sa.BigInteger(), nullable=True),
        sa.Column("bytes_downloaded", sa.BigInteger(), nullable=True),
        sa.Column("media_asset_id", sa.Uuid(), sa.ForeignKey("studio_media_assets.id", ondelete="SET NULL"), nullable=True),
        sa.Column("error_code", sa.String(50), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("idempotency_key", sa.String(100), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_studio_import_jobs_user_id", "studio_import_jobs", ["user_id"])
    op.create_index("ix_studio_import_jobs_status", "studio_import_jobs", ["status"])
    op.create_index("uq_studio_import_idempotency", "studio_import_jobs", ["user_id", "idempotency_key"], unique=True)


def downgrade() -> None:
    op.drop_index("uq_studio_import_idempotency", table_name="studio_import_jobs")
    op.drop_index("ix_studio_import_jobs_status", table_name="studio_import_jobs")
    op.drop_index("ix_studio_import_jobs_user_id", table_name="studio_import_jobs")
    op.drop_table("studio_import_jobs")
