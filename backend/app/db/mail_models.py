"""Mail work is durable and independent of device/phone jobs."""

import uuid
from datetime import datetime
from sqlalchemy import (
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
)
from sqlalchemy.orm import Mapped, mapped_column
from app.db.onboarding_models import OwnedResource, JSONType
from app.db.base import Base


class MailWorkerHeartbeat(Base):
    __tablename__ = "mail_worker_heartbeats"
    runner_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    enabled: Mapped[bool] = mapped_column(Boolean)


class MailJob(OwnedResource):
    __tablename__ = "mail_jobs"
    __table_args__ = (
        UniqueConstraint("user_id", "request_key", name="uq_mail_job_request"),
        Index(
            "uq_mail_job_running_mailbox",
            "mailbox_id",
            unique=True,
            postgresql_where=text("status = 'RUNNING'"),
            sqlite_where=text("status = 'RUNNING'"),
        ),
    )
    mailbox_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("onboarding_mailboxes.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(12))
    platform: Mapped[str | None] = mapped_column(String(20))
    account_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("accounts.id", ondelete="SET NULL")
    )
    request_key: Mapped[str] = mapped_column(String(160))
    generation: Mapped[int] = mapped_column(Integer)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(24), default="QUEUED", index=True)
    step: Mapped[str] = mapped_column(String(40), default="QUEUED")
    runner_id: Mapped[str | None] = mapped_column(String(64))
    lease_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    password_submitted: Mapped[bool] = mapped_column(Boolean, default=False)
    last_error: Mapped[str | None] = mapped_column(String(60))
    events: Mapped[list] = mapped_column(JSONType, default=list)
    result_ciphertext: Mapped[str | None] = mapped_column(Text)
    message_received_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    result_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
