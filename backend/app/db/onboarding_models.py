"""Persistent Instagram onboarding resources. Credentials are never JSON data."""

import uuid
from datetime import UTC, datetime
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Uuid,
    UniqueConstraint,
    func,
    text,
    JSON,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base

JSONType = JSON().with_variant(JSONB, "postgresql")


def utcnow():
    return datetime.now(UTC)


class OwnedResource(Base):
    __abstract__ = True
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )


class CredentialSecret(OwnedResource):
    __tablename__ = "credential_secrets"
    kind: Mapped[str] = mapped_column(String(32))
    ciphertext: Mapped[str] = mapped_column(Text)


class GeoProfile(OwnedResource):
    __tablename__ = "geo_profiles"
    name: Mapped[str] = mapped_column(String(120))
    country: Mapped[str] = mapped_column(String(2), index=True)
    region: Mapped[str | None] = mapped_column(String(120))
    city: Mapped[str | None] = mapped_column(String(120))
    timezone: Mapped[str] = mapped_column(String(64))
    locale: Mapped[str] = mapped_column(String(32))
    gps_lat: Mapped[float] = mapped_column(Float)
    gps_lon: Mapped[float] = mapped_column(Float)


class OnboardingProxy(OwnedResource):
    __tablename__ = "onboarding_proxies"
    name: Mapped[str] = mapped_column(String(120))
    host: Mapped[str] = mapped_column(String(255))
    port: Mapped[int] = mapped_column(Integer)
    proxy_type: Mapped[str] = mapped_column(String(12), default="socks5")
    provider: Mapped[str] = mapped_column(String(80), default="")
    username_secret_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("credential_secrets.id")
    )
    password_secret_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("credential_secrets.id")
    )
    sharing_policy: Mapped[str] = mapped_column(String(24), default="EXCLUSIVE_DEVICE")
    declared_country: Mapped[str | None] = mapped_column(String(2))
    declared_region: Mapped[str | None] = mapped_column(String(120))
    declared_city: Mapped[str | None] = mapped_column(String(120))
    real_ip: Mapped[str | None] = mapped_column(String(64))
    real_country: Mapped[str | None] = mapped_column(String(2))
    real_region: Mapped[str | None] = mapped_column(String(120))
    real_city: Mapped[str | None] = mapped_column(String(120))
    real_lat: Mapped[float | None] = mapped_column(Float)
    real_lon: Mapped[float | None] = mapped_column(Float)
    timezone: Mapped[str | None] = mapped_column(String(64))
    asn: Mapped[str | None] = mapped_column(String(80))
    isp: Mapped[str | None] = mapped_column(String(180))
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(32), default="UNCHECKED")
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class OnboardingDevice(OwnedResource):
    __tablename__ = "onboarding_devices"
    __table_args__ = (
        CheckConstraint("proxy_scope IN ('DEVICE','APP_INSTANCE')", name="ck_device_proxy_scope"),
        UniqueConstraint(
            "provider", "provider_ref", name="uq_onboarding_device_provider"
        ),
    )
    provider: Mapped[str] = mapped_column(String(16), default="VMOS")
    provider_ref: Mapped[str] = mapped_column(String(120))
    device_name: Mapped[str] = mapped_column(String(160))
    device_type: Mapped[str] = mapped_column(String(32), default="cloud")
    device_model: Mapped[str | None] = mapped_column(String(120))
    android_version: Mapped[str | None] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(24), default="UNKNOWN")
    health_status: Mapped[str] = mapped_column(String(40), default="UNCHECKED")
    geo_profile_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("geo_profiles.id")
    )
    proxy_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("onboarding_proxies.id")
    )
    proxy_scope: Mapped[str] = mapped_column(String(16), default="DEVICE", server_default="DEVICE")
    account_capacity: Mapped[int] = mapped_column(Integer, default=3)
    observed_environment: Mapped[dict] = mapped_column(JSONType, default=dict)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AppInstance(OwnedResource):
    __tablename__ = "app_instances"
    __table_args__ = (
        UniqueConstraint(
            "device_id", "package_name", "android_user_id", name="uq_app_instance_slot"
        ),
        CheckConstraint("instance_type IN ('ORIGINAL','CLONE')", name="ck_app_instance_kind"),
        CheckConstraint("role IN ('CONTROL','PRODUCTION','TEST','RECOVERY','SPARE')", name="ck_app_instance_role"),
    )
    device_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("onboarding_devices.id", ondelete="CASCADE"), index=True
    )
    platform: Mapped[str] = mapped_column(String(20), default="instagram")
    proxy_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("onboarding_proxies.id"))
    package_name: Mapped[str] = mapped_column(String(160))
    android_user_id: Mapped[int] = mapped_column(Integer, default=0)
    clone_index: Mapped[int] = mapped_column(Integer, default=0)
    instance_type: Mapped[str] = mapped_column(String(16), default="CLONE", server_default="CLONE")
    role: Mapped[str] = mapped_column(String(16), default="PRODUCTION", server_default="PRODUCTION")
    app_label: Mapped[str | None] = mapped_column(String(160))
    session_status: Mapped[str] = mapped_column(String(24), default="UNKNOWN", server_default="UNKNOWN")
    launch_status: Mapped[str] = mapped_column(String(24), default="UNKNOWN", server_default="UNKNOWN")
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20), default="FREE")
    assigned_account_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("accounts.id", ondelete="SET NULL"), unique=True
    )
    app_version: Mapped[str | None] = mapped_column(String(80))
    last_opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AccountImportBatch(OwnedResource):
    __tablename__ = "account_import_batches"
    platform: Mapped[str] = mapped_column(String(20), default="instagram")
    file_name: Mapped[str] = mapped_column(String(255))
    total_accounts: Mapped[int] = mapped_column(Integer, default=0)
    valid_accounts: Mapped[int] = mapped_column(Integer, default=0)
    invalid_accounts: Mapped[int] = mapped_column(Integer, default=0)
    assigned_accounts: Mapped[int] = mapped_column(Integer, default=0)
    ready_accounts: Mapped[int] = mapped_column(Integer, default=0)
    failed_accounts: Mapped[int] = mapped_column(Integer, default=0)
    needs_attention: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(24), default="PREVIEW")
    errors_json: Mapped[list] = mapped_column(JSONType, default=list)
    options_json: Mapped[dict] = mapped_column(JSONType, default=dict)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class InstagramAccount(Base):
    __tablename__ = "instagram_accounts"
    __table_args__ = (
        UniqueConstraint("user_id", "username", name="uq_instagram_onboard_username"),
    )
    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("accounts.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    batch_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("account_import_batches.id", ondelete="CASCADE"), index=True
    )
    username: Mapped[str] = mapped_column(String(120))
    password_secret_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("credential_secrets.id")
    )
    totp_secret_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("credential_secrets.id")
    )
    email: Mapped[str | None] = mapped_column(String(255))
    tags: Mapped[list] = mapped_column(JSONType, default=list)
    account_geo_country: Mapped[str | None] = mapped_column(String(2))
    account_geo_region: Mapped[str | None] = mapped_column(String(120))
    account_geo_city: Mapped[str | None] = mapped_column(String(120))
    geo_policy: Mapped[str] = mapped_column(String(20), default="COUNTRY_ONLY")
    allowed_countries: Mapped[list] = mapped_column(JSONType, default=list)
    onboarding_mode: Mapped[str] = mapped_column(String(16), default="AUTO")
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("onboarding_devices.id")
    )
    app_instance_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("app_instances.id"), unique=True
    )
    proxy_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("onboarding_proxies.id")
    )
    geo_profile_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("geo_profiles.id")
    )
    status: Mapped[str] = mapped_column(String(40), default="IMPORTED", index=True)
    auth_status: Mapped[str] = mapped_column(String(40), default="NOT_STARTED")
    placement_error: Mapped[str | None] = mapped_column(String(60))
    last_auth_error: Mapped[str | None] = mapped_column(String(60))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_session_check_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class InstagramAuthJob(OwnedResource):
    __tablename__ = "instagram_auth_jobs"
    __table_args__ = (
        Index(
            "uq_instagram_auth_active_account",
            "account_id",
            unique=True,
            postgresql_where=text("status IN ('QUEUED','RUNNING')"),
            sqlite_where=text("status IN ('QUEUED','RUNNING')"),
        ),
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("instagram_accounts.id", ondelete="CASCADE"), index=True
    )
    device_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("onboarding_devices.id")
    )
    app_instance_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("app_instances.id")
    )
    proxy_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("onboarding_proxies.id")
    )
    status: Mapped[str] = mapped_column(String(24), default="QUEUED", index=True)
    step: Mapped[str] = mapped_column(String(40), default="ASSIGNED")
    attempt: Mapped[int] = mapped_column(Integer, default=0)
    continue_session_only: Mapped[bool] = mapped_column(Boolean, default=False)
    phone_lock_id: Mapped[int | None] = mapped_column(BigInteger)
    retry_counts: Mapped[dict] = mapped_column(JSONType, default=dict)
    events: Mapped[list] = mapped_column(JSONType, default=list)
    last_error_code: Mapped[str | None] = mapped_column(String(60))
    last_error_message: Mapped[str | None] = mapped_column(String(300))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AccountDeviceHistory(OwnedResource):
    __tablename__ = "account_device_history"
    account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("accounts.id", ondelete="CASCADE"), index=True
    )
    device_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("onboarding_devices.id")
    )
    app_instance_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("app_instances.id")
    )
    assigned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    unassigned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reason: Mapped[str] = mapped_column(String(100))


class AccountProxyHistory(OwnedResource):
    __tablename__ = "account_proxy_history"
    account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("accounts.id", ondelete="CASCADE"), index=True
    )
    proxy_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("onboarding_proxies.id")
    )
    real_ip: Mapped[str | None] = mapped_column(String(64))
    country: Mapped[str | None] = mapped_column(String(2))
    region: Mapped[str | None] = mapped_column(String(120))
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AccountGeoEvent(OwnedResource):
    __tablename__ = "account_geo_events"
    account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("accounts.id", ondelete="CASCADE"), index=True
    )
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("onboarding_devices.id")
    )
    proxy_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("onboarding_proxies.id")
    )
    event_type: Mapped[str] = mapped_column(String(40))
    details: Mapped[dict] = mapped_column(JSONType, default=dict)
