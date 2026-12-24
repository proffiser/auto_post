"""Downloaded candidates use the existing creative source pipeline.

Revision ID: 0042
Revises: 0041
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0042"
down_revision = "0041"
branch_labels = None
depends_on = None
JSON = sa.JSON().with_variant(JSONB(), "postgresql")
BIGINT = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def fk(name, table, nullable=False, ondelete="CASCADE"):
    return sa.Column(name, sa.Uuid(), sa.ForeignKey(table + ".id", ondelete=ondelete), nullable=nullable)


def upgrade():
    with op.batch_alter_table("creative_flow_sources") as batch:
        batch.alter_column("usage_type", existing_type=sa.String(24), type_=sa.String(32))
        batch.add_column(sa.Column("candidate_id", sa.Uuid(), nullable=True))
        batch.create_foreign_key("fk_flow_source_candidate", "creative_candidates", ["candidate_id"], ["id"], ondelete="SET NULL")
        batch.add_column(sa.Column("origin", sa.String(30), nullable=False, server_default="USER_PROVIDED"))
        batch.add_column(sa.Column("usage_mode", sa.String(24), nullable=False, server_default="DIRECT_SOURCE"))
        batch.add_column(sa.Column("rights_status", sa.String(32), nullable=False, server_default="UNKNOWN"))
        batch.add_column(sa.Column("rights_confirmed_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("rights_confirmed_by", sa.Uuid(), nullable=True))
        batch.create_foreign_key("fk_flow_source_rights_user", "users", ["rights_confirmed_by"], ["id"], ondelete="SET NULL")
        batch.add_column(sa.Column("metadata_json", JSON, nullable=False, server_default=sa.text("'{}'")))
    op.create_table("creative_source_download_jobs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        fk("creative_flow_id", "creative_flows"), fk("candidate_id", "creative_candidates"),
        fk("item_id", "creative_flow_items"),
        fk("import_job_id", "studio_import_jobs", True, "SET NULL"),
        fk("source_id", "creative_flow_sources", True, "SET NULL"),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("source_url", sa.String(500), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("progress", sa.Integer(), nullable=False),
        sa.Column("output_path", sa.Text()), sa.Column("storage_key", sa.Text()),
        sa.Column("file_size", BIGINT), sa.Column("mime_type", sa.String(100)),
        sa.Column("checksum", sa.String(64)), sa.Column("duration", sa.Float()),
        sa.Column("width", sa.Integer()), sa.Column("height", sa.Integer()),
        sa.Column("fps", sa.Float()), sa.Column("codec", sa.String(40)),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True)), sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("error_code", sa.String(80)), sa.Column("error_message", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("creative_flow_id", "candidate_id", name="uq_source_download_flow_candidate"))
    for name in ("creative_flow_id", "candidate_id", "status"):
        op.create_index("ix_creative_source_download_jobs_" + name, "creative_source_download_jobs", [name])
    op.create_table("creative_source_scenes",
        sa.Column("id", sa.Uuid(), primary_key=True), fk("source_id", "studio_creative_sources"),
        sa.Column("scene_index", sa.Integer(), nullable=False),
        sa.Column("start_time", sa.Float(), nullable=False), sa.Column("end_time", sa.Float(), nullable=False),
        sa.Column("duration", sa.Float(), nullable=False), sa.Column("scene_type", sa.String(24), nullable=False),
        sa.Column("transcript", sa.Text(), nullable=False), sa.Column("ocr_text", sa.Text(), nullable=False),
        sa.Column("hook_score", sa.Float()), sa.Column("reaction_score", sa.Float()),
        sa.Column("payoff_score", sa.Float()), sa.Column("motion_score", sa.Float()), sa.Column("emotion_score", sa.Float()),
        sa.Column("preview_frame", sa.Text()), sa.Column("metadata_json", JSON, nullable=False),
        sa.UniqueConstraint("source_id", "scene_index", name="uq_source_scene_index"))
    op.create_index("ix_creative_source_scenes_source_id", "creative_source_scenes", ["source_id"])


def downgrade():
    op.drop_table("creative_source_scenes")
    op.drop_table("creative_source_download_jobs")
    with op.batch_alter_table("creative_flow_sources") as batch:
        batch.alter_column("usage_type", existing_type=sa.String(32), type_=sa.String(24))
        batch.drop_constraint("fk_flow_source_candidate", type_="foreignkey")
        batch.drop_constraint("fk_flow_source_rights_user", type_="foreignkey")
        for name in ("metadata_json", "rights_confirmed_by", "rights_confirmed_at", "rights_status", "usage_mode", "origin", "candidate_id"):
            batch.drop_column(name)
