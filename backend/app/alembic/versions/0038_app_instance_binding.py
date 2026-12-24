"""Enforce unique app instances while allowing different apps in one profile.

Revision ID: 0038
Revises: 0037
"""
from alembic import op
import sqlalchemy as sa

revision = "0038"
down_revision = "0037"
branch_labels = None
depends_on = None

APP_KEY = "COALESCE(NULLIF(vmos_app_package, ''), CASE WHEN platform = 'instagram' THEN 'com.instagram.android' WHEN platform = 'tiktok' THEN 'com.zhiliaoapp.musically' ELSE '__legacy__' END)"


def upgrade():
    op.create_index(
        "uq_accounts_vmos_app_instance", "accounts",
        ["vmos_pad_code", "vmos_android_user_id", sa.text(APP_KEY)], unique=True,
        postgresql_where=sa.text("vmos_android_user_id > 0"),
        sqlite_where=sa.text("vmos_android_user_id > 0"),
    )
    op.drop_index("uq_accounts_vmos_clone_profile", table_name="accounts")


def downgrade():
    # Never remove the new protection if the old stricter index cannot be built.
    if op.get_bind().scalar(sa.text("SELECT 1 FROM accounts WHERE vmos_android_user_id > 0 AND vmos_pad_code IS NOT NULL GROUP BY vmos_pad_code, vmos_android_user_id HAVING count(*) > 1 LIMIT 1")):
        raise RuntimeError("Separate app bindings must be moved before downgrade to profile-only uniqueness")
    op.create_index(
        "uq_accounts_vmos_clone_profile", "accounts",
        ["vmos_pad_code", "vmos_android_user_id"], unique=True,
        postgresql_where=sa.text("vmos_android_user_id > 0"),
        sqlite_where=sa.text("vmos_android_user_id > 0"),
    )
    op.drop_index("uq_accounts_vmos_app_instance", table_name="accounts")
