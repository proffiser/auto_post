"""Studio projects, reusable media assets, and output records.

Revision ID: 0013
Revises: 0012
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _json() -> sa.types.TypeEngine:
    return sa.JSON().with_variant(JSONB(), "postgresql")


def _big_pk() -> sa.types.TypeEngine:
    return sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def _enum(name: str, *values: str) -> sa.Enum:
    return sa.Enum(*values, name=name, native_enum=False, length=20)


def upgrade() -> None:
    op.create_table(
        "studio_projects",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("status", _enum("studio_project_status", "draft", "configured", "processing", "ready", "partially_failed", "failed", "cancelled"), nullable=False),
        sa.Column("creation_mode", _enum("studio_creation_mode", "single", "template", "batch"), nullable=False),
        sa.Column("recipe_id", sa.Uuid(), nullable=True),
        sa.Column("output_count", sa.Integer(), nullable=False),
        sa.Column("ready_count", sa.Integer(), nullable=False),
        sa.Column("failed_count", sa.Integer(), nullable=False),
        sa.Column("settings_json", _json(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_studio_projects_user_id", "studio_projects", ["user_id"])
    op.create_index("ix_studio_projects_status", "studio_projects", ["status"])

    op.create_table(
        "studio_media_assets",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("type", _enum("studio_asset_type", "video", "image", "audio", "music", "logo", "banner", "voiceover"), nullable=False),
        sa.Column("source_path", sa.String(500), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("mime_type", sa.String(100), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("fps", sa.Float(), nullable=True),
        sa.Column("metadata_json", _json(), nullable=False),
        sa.Column("tags_json", _json(), nullable=False),
        sa.Column("status", _enum("studio_asset_status", "uploading", "ready", "processing", "error"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_studio_media_assets_user_id", "studio_media_assets", ["user_id"])

    op.create_table(
        "studio_project_assets",
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("studio_projects.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("asset_id", sa.Uuid(), sa.ForeignKey("studio_media_assets.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("position", sa.Integer(), nullable=False),
    )

    op.create_table(
        "studio_outputs",
        sa.Column("id", _big_pk(), primary_key=True, autoincrement=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("studio_projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("video_id", _big_pk(), sa.ForeignKey("videos.id", ondelete="SET NULL"), nullable=True),
        sa.Column("variant_number", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("output_path", sa.String(500), nullable=True),
        sa.Column("thumbnail_path", sa.String(500), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("status", _enum("studio_output_status", "queued", "processing", "ready", "failed", "cancelled"), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("generation_seed", sa.BigInteger(), nullable=True),
        sa.Column("metadata_json", _json(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_studio_outputs_project_id", "studio_outputs", ["project_id"])


def downgrade() -> None:
    op.drop_index("ix_studio_outputs_project_id", table_name="studio_outputs")
    op.drop_table("studio_outputs")
    op.drop_table("studio_project_assets")
    op.drop_index("ix_studio_media_assets_user_id", table_name="studio_media_assets")
    op.drop_table("studio_media_assets")
    op.drop_index("ix_studio_projects_status", table_name="studio_projects")
    op.drop_index("ix_studio_projects_user_id", table_name="studio_projects")
    op.drop_table("studio_projects")
