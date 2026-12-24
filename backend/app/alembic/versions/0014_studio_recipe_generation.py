"""Studio recipes, scene results and per-output progress.

Revision ID: 0014
Revises: 0013
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _json():
    return sa.JSON().with_variant(JSONB(), "postgresql")


def upgrade() -> None:
    op.create_table(
        "studio_recipes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("structure_json", _json(), nullable=False),
        sa.Column("audio_json", _json(), nullable=False),
        sa.Column("subtitle_json", _json(), nullable=False),
        sa.Column("banner_json", _json(), nullable=False),
        sa.Column("output_json", _json(), nullable=False),
        sa.Column("randomization_json", _json(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_studio_recipes_user_id", "studio_recipes", ["user_id"])
    with op.batch_alter_table("studio_projects") as batch:
        batch.create_foreign_key("fk_studio_projects_recipe_id_studio_recipes", "studio_recipes", ["recipe_id"], ["id"], ondelete="SET NULL")
    op.create_table(
        "studio_scene_results",
        sa.Column("asset_id", sa.Uuid(), sa.ForeignKey("studio_media_assets.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("scenes_json", _json(), nullable=False),
        sa.Column("algorithm", sa.String(60), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.add_column("studio_outputs", sa.Column("progress", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("studio_outputs", sa.Column("approved", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("studio_outputs", "approved")
    op.drop_column("studio_outputs", "progress")
    op.drop_table("studio_scene_results")
    with op.batch_alter_table("studio_projects") as batch:
        batch.drop_constraint("fk_studio_projects_recipe_id_studio_recipes", type_="foreignkey")
    op.drop_index("ix_studio_recipes_user_id", table_name="studio_recipes")
    op.drop_table("studio_recipes")
