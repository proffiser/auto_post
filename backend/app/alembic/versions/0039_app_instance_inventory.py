"""Add clone inventory metadata and protect the original TikTok.

Revision ID: 0039
Revises: 0038
"""
from alembic import op
import sqlalchemy as sa

revision = "0039"
down_revision = "0038"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("app_instances") as batch:
        batch.add_column(sa.Column("instance_type", sa.String(16), nullable=False, server_default="CLONE"))
        batch.add_column(sa.Column("role", sa.String(16), nullable=False, server_default="PRODUCTION"))
        batch.add_column(sa.Column("app_label", sa.String(160), nullable=True))
        batch.add_column(sa.Column("session_status", sa.String(24), nullable=False, server_default="UNKNOWN"))
        batch.add_column(sa.Column("launch_status", sa.String(24), nullable=False, server_default="UNKNOWN"))
        batch.add_column(sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True))
        batch.create_check_constraint("ck_app_instance_kind", "instance_type IN ('ORIGINAL','CLONE')")
        batch.create_check_constraint("ck_app_instance_role", "role IN ('CONTROL','PRODUCTION','TEST','RECOVERY','SPARE')")
    op.execute(sa.text(
        "UPDATE app_instances SET instance_type='ORIGINAL',role='CONTROL' "
        "WHERE platform='tiktok' AND android_user_id=0 "
        "AND package_name IN ('com.zhiliaoapp.musically','com.ss.android.ugc.trill')"
    ))
    op.execute(sa.text(
        "UPDATE app_instances SET status='FREE_CLEAN',session_status='NOT_LOGGED_IN' "
        "WHERE platform='tiktok' AND status='FREE'"
    ))


def downgrade():
    # Old allocators know only FREE; never release reserved originals/spares
    # into their pool when removing the role columns.
    op.execute(sa.text(
        "UPDATE app_instances SET status='DISABLED' WHERE platform='tiktok' "
        "AND assigned_account_id IS NULL AND "
        "(role<>'PRODUCTION' OR instance_type='ORIGINAL' OR status='DISCOVERED_UNMANAGED')"
    ))
    op.execute(sa.text("UPDATE app_instances SET status='FREE' WHERE platform='tiktok' AND status='FREE_CLEAN'"))
    with op.batch_alter_table("app_instances") as batch:
        batch.drop_constraint("ck_app_instance_role", type_="check")
        batch.drop_constraint("ck_app_instance_kind", type_="check")
        for name in ("last_seen_at", "launch_status", "session_status", "app_label", "role", "instance_type"):
            batch.drop_column(name)
