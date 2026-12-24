"""Background transcription and voiceover previews for Studio.

Revision ID: 0015
Revises: 0014
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def _json():
    return sa.JSON().with_variant(JSONB(), "postgresql")


def upgrade() -> None:
    op.create_table(
        "studio_media_jobs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("studio_projects.id", ondelete="SET NULL"), nullable=True),
        sa.Column("asset_id", sa.Uuid(), sa.ForeignKey("studio_media_assets.id", ondelete="SET NULL"), nullable=True),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("payload_json", _json(), nullable=False),
        sa.Column("result_json", _json(), nullable=False),
        sa.Column("output_path", sa.String(500), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_studio_media_jobs_user_id", "studio_media_jobs", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_studio_media_jobs_user_id", table_name="studio_media_jobs")
    op.drop_table("studio_media_jobs")
