"""Channel-bound OAuth. Workspace IDs reference the existing User tenant, not a second workspace."""
import uuid
from datetime import datetime
from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, BigInteger, String, Text, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base
from app.db.models import JSONType, utcnow


class Owned:
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey('users.id', ondelete='CASCADE'), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class YouTubeOAuthAttempt(Owned, Base):
    __tablename__ = 'youtube_oauth_attempts'
    state_hash: Mapped[str] = mapped_column(String(64), unique=True)
    browser_hash: Mapped[str] = mapped_column(String(64))
    verifier_encrypted: Mapped[str | None] = mapped_column(Text)
    environment: Mapped[str] = mapped_column(String(24))
    client_fingerprint: Mapped[str] = mapped_column(String(64))
    draft_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey('youtube_channel_drafts.id', ondelete='SET NULL'))
    connection_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey('youtube_channel_connections.id', ondelete='SET NULL'))
    expected_channel_id: Mapped[str | None] = mapped_column(String(32))
    return_url: Mapped[str] = mapped_column(String(200))
    requested_scopes: Mapped[list] = mapped_column(JSONType, default=list)
    status: Mapped[str] = mapped_column(String(24), default='PENDING', index=True)
    channel_json: Mapped[dict] = mapped_column(JSONType, default=dict)
    error_code: Mapped[str | None] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class GoogleOAuthCredential(Owned, Base):
    __tablename__ = 'google_oauth_credentials'
    environment: Mapped[str] = mapped_column(String(24))
    client_fingerprint: Mapped[str] = mapped_column(String(64))
    bound_channel_id: Mapped[str] = mapped_column(String(32))
    access_token_encrypted: Mapped[str | None] = mapped_column(Text)
    refresh_token_encrypted: Mapped[str | None] = mapped_column(Text)
    granted_scopes: Mapped[list] = mapped_column(JSONType, default=list)
    access_token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(24), default='ACTIVE')
    last_refresh_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    refresh_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error_code: Mapped[str | None] = mapped_column(String(64))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class YouTubeChannelProfile(Owned, Base):
    __tablename__ = 'youtube_channel_profiles'
    __table_args__ = (UniqueConstraint('workspace_id','name', name='uq_youtube_profile_name'),)
    name: Mapped[str] = mapped_column(String(120))
    settings_json: Mapped[dict] = mapped_column(JSONType, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class YouTubeChannelConnection(Owned, Base):
    __tablename__ = 'youtube_channel_connections'
    __table_args__ = (UniqueConstraint('workspace_id','channel_id',name='uq_youtube_workspace_channel'),)
    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey('accounts.id', ondelete='CASCADE'), unique=True)
    oauth_credential_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey('google_oauth_credentials.id'), unique=True)
    channel_id: Mapped[str] = mapped_column(String(32))
    channel_title: Mapped[str] = mapped_column(String(200))
    channel_handle: Mapped[str | None] = mapped_column(String(120))
    channel_thumbnail_url: Mapped[str | None] = mapped_column(String(500))
    profile_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey('youtube_channel_profiles.id',ondelete='SET NULL'))
    connection_status: Mapped[str] = mapped_column(String(24),default='CONNECTED',index=True)
    capability_status: Mapped[str] = mapped_column(String(32),default='NOT_CHECKED')
    required_scopes: Mapped[list] = mapped_column(JSONType,default=list)
    missing_scopes: Mapped[list] = mapped_column(JSONType,default=list)
    capabilities_json: Mapped[dict] = mapped_column(JSONType,default=dict)
    settings_json: Mapped[dict] = mapped_column(JSONType,default=dict)
    paused: Mapped[bool] = mapped_column(Boolean,default=False)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    channel_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error_code: Mapped[str | None] = mapped_column(String(64))


class YouTubeImportBatch(Owned, Base):
    __tablename__ = 'youtube_import_batches'
    __table_args__ = (UniqueConstraint('workspace_id','file_hash',name='uq_youtube_import_hash'),)
    file_name: Mapped[str] = mapped_column(String(160))
    file_hash: Mapped[str] = mapped_column(String(64))
    total_rows: Mapped[int] = mapped_column(Integer)
    duplicate_rows: Mapped[int] = mapped_column(Integer,default=0)


class YouTubeChannelConnectionDraft(Owned, Base):
    __tablename__ = 'youtube_channel_drafts'
    __table_args__ = (UniqueConstraint('workspace_id','dedup_key',name='uq_youtube_draft_key'),)
    batch_id: Mapped[uuid.UUID] = mapped_column(Uuid,ForeignKey('youtube_import_batches.id',ondelete='CASCADE'),index=True)
    row_number: Mapped[int] = mapped_column(Integer)
    dedup_key: Mapped[str] = mapped_column(String(64))
    channel_name: Mapped[str] = mapped_column(String(200))
    expected_channel_id: Mapped[str | None] = mapped_column(String(32))
    channel_handle: Mapped[str | None] = mapped_column(String(120))
    settings_json: Mapped[dict] = mapped_column(JSONType,default=dict)
    status: Mapped[str] = mapped_column(String(24),default='WAITING_OAUTH',index=True)
    connection_id: Mapped[uuid.UUID | None] = mapped_column(Uuid,ForeignKey('youtube_channel_connections.id',ondelete='SET NULL'))
    error_code: Mapped[str | None] = mapped_column(String(64))


class YouTubeAuditEvent(Owned, Base):
    __tablename__ = 'youtube_audit_events'
    event_type: Mapped[str] = mapped_column(String(64))
    connection_id: Mapped[uuid.UUID | None] = mapped_column(Uuid,ForeignKey('youtube_channel_connections.id',ondelete='SET NULL'))
    attempt_id: Mapped[uuid.UUID | None] = mapped_column(Uuid,ForeignKey('youtube_oauth_attempts.id',ondelete='SET NULL'))
    details_json: Mapped[dict] = mapped_column(JSONType,default=dict)


class YouTubeQuotaProfile(Base):
    __tablename__ = 'youtube_quota_profiles'
    id: Mapped[uuid.UUID] = mapped_column(Uuid,primary_key=True,default=uuid.uuid4)
    __table_args__ = (UniqueConstraint('environment','project_id',name='uq_youtube_quota_project'),)
    environment: Mapped[str] = mapped_column(String(24))
    project_id: Mapped[str] = mapped_column(String(160))
    uploads_daily_limit: Mapped[int | None] = mapped_column(Integer)
    searches_daily_limit: Mapped[int | None] = mapped_column(Integer)
    other_units_daily_limit: Mapped[int | None] = mapped_column(Integer)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),default=utcnow)


class YouTubeUploadState(Owned, Base):
    """Non-dispatchable prerequisite, not a publish job. No upload endpoint is registered."""
    __tablename__ = 'youtube_upload_states'
    __table_args__ = (UniqueConstraint('channel_connection_id','platform_variant_id',name='uq_youtube_upload_variant'),
                     UniqueConstraint('channel_connection_id','file_hash',name='uq_youtube_upload_file'),
                     UniqueConstraint('workspace_id','idempotency_key',name='uq_youtube_upload_intent'),)
    channel_connection_id: Mapped[uuid.UUID] = mapped_column(Uuid,ForeignKey('youtube_channel_connections.id',ondelete='CASCADE'))
    platform_variant_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    file_hash: Mapped[str] = mapped_column(String(64))
    idempotency_key: Mapped[str] = mapped_column(String(64))
    publish_slot: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    upload_day: Mapped[str] = mapped_column(String(10),index=True)
    project_id: Mapped[str] = mapped_column(String(160))
    status: Mapped[str] = mapped_column(String(24),default='PREPARED')
    upload_session_uri: Mapped[str | None] = mapped_column(Text)  # encrypted, never serialized
    uploaded_bytes: Mapped[int] = mapped_column(BigInteger,default=0)
    total_bytes: Mapped[int] = mapped_column(BigInteger)
    last_confirmed_range: Mapped[str | None] = mapped_column(String(100))
    existing_youtube_video_id: Mapped[str | None] = mapped_column(String(32))
