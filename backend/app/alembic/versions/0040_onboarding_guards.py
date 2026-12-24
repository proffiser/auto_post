"""Explicit proxy scopes and durable TikTok incident protection.

Revision ID: 0040
Revises: 0039
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0040"
down_revision = "0039"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("onboarding_devices") as batch:
        batch.add_column(sa.Column("proxy_scope", sa.String(16), nullable=False, server_default="DEVICE"))
        batch.create_check_constraint("ck_device_proxy_scope", "proxy_scope IN ('DEVICE','APP_INSTANCE')")
    with op.batch_alter_table("app_instances") as batch:
        batch.add_column(sa.Column("proxy_id", sa.Uuid(), nullable=True))
        batch.create_foreign_key("fk_app_instances_proxy_id_onboarding_proxies", "onboarding_proxies", ["proxy_id"], ["id"])
    op.create_table("tiktok_platform_incidents",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("error_code", sa.String(60), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("detected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resumed_at", sa.DateTime(timezone=True)),
        sa.Column("evidence", sa.JSON().with_variant(JSONB(), "postgresql"), nullable=False),
    )
    for column in ("user_id", "status", "expires_at"):
        op.create_index("ix_tiktok_platform_incidents_" + column, "tiktok_platform_incidents", [column])


def downgrade():
    op.drop_table("tiktok_platform_incidents")
    with op.batch_alter_table("app_instances") as batch:
        batch.drop_constraint("fk_app_instances_proxy_id_onboarding_proxies", type_="foreignkey")
        batch.drop_column("proxy_id")
    with op.batch_alter_table("onboarding_devices") as batch:
        batch.drop_constraint("ck_device_proxy_scope", type_="check")
        batch.drop_column("proxy_scope")
