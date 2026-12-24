"""Instagram onboarding, owned GEO resources and durable authentication jobs.
Revision ID: 0035
Revises: 0034
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from alembic import op

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "accounts", sa.Column("vmos_app_package", sa.String(160), nullable=True)
    )
    # Frozen schema: no runtime model imports.
    op.create_table(
        "account_import_batches",
        sa.Column("platform", sa.String(length=20), nullable=False),
        sa.Column("file_name", sa.String(length=255), nullable=False),
        sa.Column("total_accounts", sa.Integer(), nullable=False),
        sa.Column("valid_accounts", sa.Integer(), nullable=False),
        sa.Column("invalid_accounts", sa.Integer(), nullable=False),
        sa.Column("assigned_accounts", sa.Integer(), nullable=False),
        sa.Column("ready_accounts", sa.Integer(), nullable=False),
        sa.Column("failed_accounts", sa.Integer(), nullable=False),
        sa.Column("needs_attention", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column(
            "errors_json",
            sa.JSON().with_variant(
                postgresql.JSONB(astext_type=sa.Text()), "postgresql"
            ),
            nullable=False,
        ),
        sa.Column(
            "options_json",
            sa.JSON().with_variant(
                postgresql.JSONB(astext_type=sa.Text()), "postgresql"
            ),
            nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_account_import_batches_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_account_import_batches")),
    )
    op.create_index(
        op.f("ix_account_import_batches_user_id"),
        "account_import_batches",
        ["user_id"],
        unique=False,
    )
    op.create_table(
        "credential_secrets",
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("ciphertext", sa.Text(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_credential_secrets_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_credential_secrets")),
    )
    op.create_index(
        op.f("ix_credential_secrets_user_id"),
        "credential_secrets",
        ["user_id"],
        unique=False,
    )
    op.create_table(
        "geo_profiles",
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("country", sa.String(length=2), nullable=False),
        sa.Column("region", sa.String(length=120), nullable=True),
        sa.Column("city", sa.String(length=120), nullable=True),
        sa.Column("timezone", sa.String(length=64), nullable=False),
        sa.Column("locale", sa.String(length=32), nullable=False),
        sa.Column("gps_lat", sa.Float(), nullable=False),
        sa.Column("gps_lon", sa.Float(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_geo_profiles_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_geo_profiles")),
    )
    op.create_index(
        op.f("ix_geo_profiles_country"), "geo_profiles", ["country"], unique=False
    )
    op.create_index(
        op.f("ix_geo_profiles_user_id"), "geo_profiles", ["user_id"], unique=False
    )
    op.create_table(
        "onboarding_proxies",
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("host", sa.String(length=255), nullable=False),
        sa.Column("port", sa.Integer(), nullable=False),
        sa.Column("proxy_type", sa.String(length=12), nullable=False),
        sa.Column("provider", sa.String(length=80), nullable=False),
        sa.Column("username_secret_id", sa.Uuid(), nullable=True),
        sa.Column("password_secret_id", sa.Uuid(), nullable=True),
        sa.Column("sharing_policy", sa.String(length=24), nullable=False),
        sa.Column("declared_country", sa.String(length=2), nullable=True),
        sa.Column("declared_region", sa.String(length=120), nullable=True),
        sa.Column("declared_city", sa.String(length=120), nullable=True),
        sa.Column("real_ip", sa.String(length=64), nullable=True),
        sa.Column("real_country", sa.String(length=2), nullable=True),
        sa.Column("real_region", sa.String(length=120), nullable=True),
        sa.Column("real_city", sa.String(length=120), nullable=True),
        sa.Column("real_lat", sa.Float(), nullable=True),
        sa.Column("real_lon", sa.Float(), nullable=True),
        sa.Column("timezone", sa.String(length=64), nullable=True),
        sa.Column("asn", sa.String(length=80), nullable=True),
        sa.Column("isp", sa.String(length=180), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["password_secret_id"],
            ["credential_secrets.id"],
            name=op.f("fk_onboarding_proxies_password_secret_id_credential_secrets"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_onboarding_proxies_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["username_secret_id"],
            ["credential_secrets.id"],
            name=op.f("fk_onboarding_proxies_username_secret_id_credential_secrets"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_onboarding_proxies")),
    )
    op.create_index(
        op.f("ix_onboarding_proxies_user_id"),
        "onboarding_proxies",
        ["user_id"],
        unique=False,
    )
    op.create_table(
        "account_proxy_history",
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("proxy_id", sa.Uuid(), nullable=False),
        sa.Column("real_ip", sa.String(length=64), nullable=True),
        sa.Column("country", sa.String(length=2), nullable=True),
        sa.Column("region", sa.String(length=120), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["accounts.id"],
            name=op.f("fk_account_proxy_history_account_id_accounts"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["proxy_id"],
            ["onboarding_proxies.id"],
            name=op.f("fk_account_proxy_history_proxy_id_onboarding_proxies"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_account_proxy_history_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_account_proxy_history")),
    )
    op.create_index(
        op.f("ix_account_proxy_history_account_id"),
        "account_proxy_history",
        ["account_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_account_proxy_history_user_id"),
        "account_proxy_history",
        ["user_id"],
        unique=False,
    )
    op.create_table(
        "onboarding_devices",
        sa.Column("provider", sa.String(length=16), nullable=False),
        sa.Column("provider_ref", sa.String(length=120), nullable=False),
        sa.Column("device_name", sa.String(length=160), nullable=False),
        sa.Column("device_type", sa.String(length=32), nullable=False),
        sa.Column("device_model", sa.String(length=120), nullable=True),
        sa.Column("android_version", sa.String(length=40), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("health_status", sa.String(length=40), nullable=False),
        sa.Column("geo_profile_id", sa.Uuid(), nullable=True),
        sa.Column("proxy_id", sa.Uuid(), nullable=True),
        sa.Column("account_capacity", sa.Integer(), nullable=False),
        sa.Column(
            "observed_environment",
            sa.JSON().with_variant(
                postgresql.JSONB(astext_type=sa.Text()), "postgresql"
            ),
            nullable=False,
        ),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["geo_profile_id"],
            ["geo_profiles.id"],
            name=op.f("fk_onboarding_devices_geo_profile_id_geo_profiles"),
        ),
        sa.ForeignKeyConstraint(
            ["proxy_id"],
            ["onboarding_proxies.id"],
            name=op.f("fk_onboarding_devices_proxy_id_onboarding_proxies"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_onboarding_devices_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_onboarding_devices")),
        sa.UniqueConstraint(
            "provider", "provider_ref", name="uq_onboarding_device_provider"
        ),
    )
    op.create_index(
        op.f("ix_onboarding_devices_user_id"),
        "onboarding_devices",
        ["user_id"],
        unique=False,
    )
    op.create_table(
        "account_geo_events",
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("device_id", sa.Uuid(), nullable=True),
        sa.Column("proxy_id", sa.Uuid(), nullable=True),
        sa.Column("event_type", sa.String(length=40), nullable=False),
        sa.Column(
            "details",
            sa.JSON().with_variant(
                postgresql.JSONB(astext_type=sa.Text()), "postgresql"
            ),
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["accounts.id"],
            name=op.f("fk_account_geo_events_account_id_accounts"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["device_id"],
            ["onboarding_devices.id"],
            name=op.f("fk_account_geo_events_device_id_onboarding_devices"),
        ),
        sa.ForeignKeyConstraint(
            ["proxy_id"],
            ["onboarding_proxies.id"],
            name=op.f("fk_account_geo_events_proxy_id_onboarding_proxies"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_account_geo_events_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_account_geo_events")),
    )
    op.create_index(
        op.f("ix_account_geo_events_account_id"),
        "account_geo_events",
        ["account_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_account_geo_events_user_id"),
        "account_geo_events",
        ["user_id"],
        unique=False,
    )
    op.create_table(
        "app_instances",
        sa.Column("device_id", sa.Uuid(), nullable=False),
        sa.Column("platform", sa.String(length=20), nullable=False),
        sa.Column("package_name", sa.String(length=160), nullable=False),
        sa.Column("android_user_id", sa.Integer(), nullable=False),
        sa.Column("clone_index", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("assigned_account_id", sa.Uuid(), nullable=True),
        sa.Column("app_version", sa.String(length=80), nullable=True),
        sa.Column("last_opened_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["assigned_account_id"],
            ["accounts.id"],
            name=op.f("fk_app_instances_assigned_account_id_accounts"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["device_id"],
            ["onboarding_devices.id"],
            name=op.f("fk_app_instances_device_id_onboarding_devices"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_app_instances_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_app_instances")),
        sa.UniqueConstraint(
            "assigned_account_id", name=op.f("uq_app_instances_assigned_account_id")
        ),
        sa.UniqueConstraint(
            "device_id", "package_name", "android_user_id", name="uq_app_instance_slot"
        ),
    )
    op.create_index(
        op.f("ix_app_instances_device_id"), "app_instances", ["device_id"], unique=False
    )
    op.create_index(
        op.f("ix_app_instances_user_id"), "app_instances", ["user_id"], unique=False
    )
    op.create_table(
        "account_device_history",
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("device_id", sa.Uuid(), nullable=False),
        sa.Column("app_instance_id", sa.Uuid(), nullable=False),
        sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("unassigned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reason", sa.String(length=100), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["accounts.id"],
            name=op.f("fk_account_device_history_account_id_accounts"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["app_instance_id"],
            ["app_instances.id"],
            name=op.f("fk_account_device_history_app_instance_id_app_instances"),
        ),
        sa.ForeignKeyConstraint(
            ["device_id"],
            ["onboarding_devices.id"],
            name=op.f("fk_account_device_history_device_id_onboarding_devices"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_account_device_history_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_account_device_history")),
    )
    op.create_index(
        op.f("ix_account_device_history_account_id"),
        "account_device_history",
        ["account_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_account_device_history_user_id"),
        "account_device_history",
        ["user_id"],
        unique=False,
    )
    op.create_table(
        "instagram_accounts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("batch_id", sa.Uuid(), nullable=False),
        sa.Column("username", sa.String(length=120), nullable=False),
        sa.Column("password_secret_id", sa.Uuid(), nullable=False),
        sa.Column("totp_secret_id", sa.Uuid(), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=True),
        sa.Column(
            "tags",
            sa.JSON().with_variant(
                postgresql.JSONB(astext_type=sa.Text()), "postgresql"
            ),
            nullable=False,
        ),
        sa.Column("account_geo_country", sa.String(length=2), nullable=True),
        sa.Column("account_geo_region", sa.String(length=120), nullable=True),
        sa.Column("account_geo_city", sa.String(length=120), nullable=True),
        sa.Column("geo_policy", sa.String(length=20), nullable=False),
        sa.Column(
            "allowed_countries",
            sa.JSON().with_variant(
                postgresql.JSONB(astext_type=sa.Text()), "postgresql"
            ),
            nullable=False,
        ),
        sa.Column("onboarding_mode", sa.String(length=16), nullable=False),
        sa.Column("device_id", sa.Uuid(), nullable=True),
        sa.Column("app_instance_id", sa.Uuid(), nullable=True),
        sa.Column("proxy_id", sa.Uuid(), nullable=True),
        sa.Column("geo_profile_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=40), nullable=False),
        sa.Column("auth_status", sa.String(length=40), nullable=False),
        sa.Column("placement_error", sa.String(length=60), nullable=True),
        sa.Column("last_auth_error", sa.String(length=60), nullable=True),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_session_check_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["app_instance_id"],
            ["app_instances.id"],
            name=op.f("fk_instagram_accounts_app_instance_id_app_instances"),
        ),
        sa.ForeignKeyConstraint(
            ["batch_id"],
            ["account_import_batches.id"],
            name=op.f("fk_instagram_accounts_batch_id_account_import_batches"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["device_id"],
            ["onboarding_devices.id"],
            name=op.f("fk_instagram_accounts_device_id_onboarding_devices"),
        ),
        sa.ForeignKeyConstraint(
            ["geo_profile_id"],
            ["geo_profiles.id"],
            name=op.f("fk_instagram_accounts_geo_profile_id_geo_profiles"),
        ),
        sa.ForeignKeyConstraint(
            ["id"],
            ["accounts.id"],
            name=op.f("fk_instagram_accounts_id_accounts"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["password_secret_id"],
            ["credential_secrets.id"],
            name=op.f("fk_instagram_accounts_password_secret_id_credential_secrets"),
        ),
        sa.ForeignKeyConstraint(
            ["proxy_id"],
            ["onboarding_proxies.id"],
            name=op.f("fk_instagram_accounts_proxy_id_onboarding_proxies"),
        ),
        sa.ForeignKeyConstraint(
            ["totp_secret_id"],
            ["credential_secrets.id"],
            name=op.f("fk_instagram_accounts_totp_secret_id_credential_secrets"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_instagram_accounts_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_instagram_accounts")),
        sa.UniqueConstraint(
            "app_instance_id", name=op.f("uq_instagram_accounts_app_instance_id")
        ),
        sa.UniqueConstraint(
            "user_id", "username", name="uq_instagram_onboard_username"
        ),
    )
    op.create_index(
        op.f("ix_instagram_accounts_batch_id"),
        "instagram_accounts",
        ["batch_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_instagram_accounts_status"),
        "instagram_accounts",
        ["status"],
        unique=False,
    )
    op.create_index(
        op.f("ix_instagram_accounts_user_id"),
        "instagram_accounts",
        ["user_id"],
        unique=False,
    )
    op.create_table(
        "instagram_auth_jobs",
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("device_id", sa.Uuid(), nullable=False),
        sa.Column("app_instance_id", sa.Uuid(), nullable=False),
        sa.Column("proxy_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("step", sa.String(length=40), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("continue_session_only", sa.Boolean(), nullable=False),
        sa.Column("phone_lock_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "retry_counts",
            sa.JSON().with_variant(
                postgresql.JSONB(astext_type=sa.Text()), "postgresql"
            ),
            nullable=False,
        ),
        sa.Column(
            "events",
            sa.JSON().with_variant(
                postgresql.JSONB(astext_type=sa.Text()), "postgresql"
            ),
            nullable=False,
        ),
        sa.Column("last_error_code", sa.String(length=60), nullable=True),
        sa.Column("last_error_message", sa.String(length=300), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["instagram_accounts.id"],
            name=op.f("fk_instagram_auth_jobs_account_id_instagram_accounts"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["app_instance_id"],
            ["app_instances.id"],
            name=op.f("fk_instagram_auth_jobs_app_instance_id_app_instances"),
        ),
        sa.ForeignKeyConstraint(
            ["device_id"],
            ["onboarding_devices.id"],
            name=op.f("fk_instagram_auth_jobs_device_id_onboarding_devices"),
        ),
        sa.ForeignKeyConstraint(
            ["proxy_id"],
            ["onboarding_proxies.id"],
            name=op.f("fk_instagram_auth_jobs_proxy_id_onboarding_proxies"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_instagram_auth_jobs_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_instagram_auth_jobs")),
    )
    op.create_index(
        op.f("ix_instagram_auth_jobs_account_id"),
        "instagram_auth_jobs",
        ["account_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_instagram_auth_jobs_status"),
        "instagram_auth_jobs",
        ["status"],
        unique=False,
    )
    op.create_index(
        op.f("ix_instagram_auth_jobs_user_id"),
        "instagram_auth_jobs",
        ["user_id"],
        unique=False,
    )
    op.create_index(
        "uq_instagram_auth_active_account",
        "instagram_auth_jobs",
        ["account_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('QUEUED','RUNNING')"),
        sqlite_where=sa.text("status IN ('QUEUED','RUNNING')"),
    )


def downgrade():
    op.drop_table("instagram_auth_jobs")
    op.drop_table("instagram_accounts")
    op.drop_table("account_device_history")
    op.drop_table("app_instances")
    op.drop_table("account_geo_events")
    op.drop_table("onboarding_devices")
    op.drop_table("account_proxy_history")
    op.drop_table("onboarding_proxies")
    op.drop_table("geo_profiles")
    op.drop_table("credential_secrets")
    op.drop_table("account_import_batches")
    op.drop_column("accounts", "vmos_app_package")
