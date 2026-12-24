"""TikTok onboarding state; shared devices, clones and vault remain platform-neutral."""

import uuid
from datetime import datetime
from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Uuid,
    UniqueConstraint,
    text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base
from app.db.onboarding_models import OwnedResource, JSONType, utcnow


class OnboardingMailbox(OwnedResource):
    __tablename__ = "onboarding_mailboxes"
    __table_args__ = (
        UniqueConstraint("user_id", "email", name="uq_onboarding_mailbox_email"),
    )
    email: Mapped[str] = mapped_column(String(255))
    provider: Mapped[str] = mapped_column(String(32))
    password_secret_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("credential_secrets.id")
    )
    status: Mapped[str] = mapped_column(
        String(40),
        default="MAIL_UNCHECKED",
        server_default="MAIL_UNCHECKED",
        index=True,
    )
    access_method: Mapped[str] = mapped_column(
        String(16), default="AUTO", server_default="AUTO"
    )
    session_ciphertext: Mapped[str | None] = mapped_column(Text)
    session_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(60))
    generation: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    proxy_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("onboarding_proxies.id")
    )


class TikTokOnboardingAccount(Base):
    onboarding_platform = "tiktok"
    __tablename__ = "tiktok_onboarding_accounts"
    __table_args__ = (
        UniqueConstraint("user_id", "username", name="uq_tiktok_onboard_username"),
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
    mailbox_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("onboarding_mailboxes.id")
    )
    mail_status: Mapped[str] = mapped_column(String(40), default="UNCHECKED")
    last_mail_error: Mapped[str | None] = mapped_column(String(60))
    mail_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    email_provider: Mapped[str] = mapped_column(String(32))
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


class TikTokAuthJob(OwnedResource):
    __tablename__ = "tiktok_auth_jobs"
    __table_args__ = (
        Index(
            "uq_tiktok_auth_active_account",
            "account_id",
            unique=True,
            postgresql_where=text("status IN ('QUEUED','RUNNING')"),
            sqlite_where=text("status IN ('QUEUED','RUNNING')"),
        ),
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("tiktok_onboarding_accounts.id", ondelete="CASCADE"),
        index=True,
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
    auth_method: Mapped[str | None] = mapped_column(String(24))
    password_submitted: Mapped[bool] = mapped_column(Boolean, default=False)
    recovery_started: Mapped[bool] = mapped_column(Boolean, default=False)
    otp_cycles: Mapped[int] = mapped_column(Integer, default=0)
    continue_session_only: Mapped[bool] = mapped_column(Boolean, default=False)
    phone_lock_id: Mapped[int | None] = mapped_column(BigInteger)
    retry_counts: Mapped[dict] = mapped_column(JSONType, default=dict)
    events: Mapped[list] = mapped_column(JSONType, default=list)
    last_error_code: Mapped[str | None] = mapped_column(String(60))
    last_error_message: Mapped[str | None] = mapped_column(String(300))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TikTokPlatformIncident(OwnedResource):
    __tablename__ = "tiktok_platform_incidents"
    error_code: Mapped[str] = mapped_column(String(60))
    status: Mapped[str] = mapped_column(String(16), default="OPEN", index=True)
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    resumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    evidence: Mapped[dict] = mapped_column(JSONType, default=dict)


class TikTokOtpRequest(OwnedResource):
    __tablename__ = "tiktok_otp_requests"
    __table_args__ = (UniqueConstraint("job_id", "cycle", name="uq_tiktok_otp_cycle"),)
    account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("tiktok_onboarding_accounts.id", ondelete="CASCADE"),
        index=True,
    )
    email_account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("onboarding_mailboxes.id")
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tiktok_auth_jobs.id", ondelete="CASCADE"), index=True
    )
    cycle: Mapped[int] = mapped_column(Integer)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(32), default="REQUESTING")
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(60))


class TikTokAuthEvidence(OwnedResource):
    __tablename__ = "tiktok_auth_evidence"
    job_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tiktok_auth_jobs.id", ondelete="CASCADE"), index=True
    )
    step: Mapped[str] = mapped_column(String(40))
    error_code: Mapped[str] = mapped_column(String(60))
    app_version: Mapped[str | None] = mapped_column(String(80))
    ciphertext: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
