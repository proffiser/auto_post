"""Mailbox operations expose configuration and job status; sessions stay server-side."""

import csv
from datetime import UTC, datetime, timedelta
import io
import re
import uuid
from fastapi import APIRouter, UploadFile, File
from fastapi.responses import JSONResponse
from pydantic import SecretStr, Field
from sqlalchemy import select, func
from app.api.deps import CurrentUser, SessionDep
from app.core.config import settings
from app.core.crypto import encrypt
from app.core.errors import NotFound, Invalid
from app.db.models import User
from app.db.onboarding_models import CredentialSecret, OnboardingProxy
from app.db.tiktok_onboarding_models import OnboardingMailbox
from app.db.mail_models import MailJob, MailWorkerHeartbeat
from app.schemas.common import CamelModel
from app.services.tiktok_import import email_provider
from app.services import mail_worker
from app.services.onboarding_geo import utc

router = APIRouter(prefix="/mail-worker", tags=["mail-worker"])


def fields(row, names):
    from pydantic.alias_generators import to_camel

    return {to_camel(n): getattr(row, n) for n in names.split()}


def mailbox_out(row):
    return {
        **fields(
            row,
            "id email provider status access_method proxy_id checked_at session_updated_at last_error created_at",
        ),
        "passwordConfigured": bool(row.password_secret_id),
        "sessionConfigured": bool(row.session_ciphertext),
    }


def job_out(job):
    return fields(
        job,
        "id mailbox_id kind platform account_id requested_at deadline_at status step started_at finished_at password_submitted last_error events message_received_at result_expires_at consumed_at",
    )


async def owned(session, model, key, user_id):
    row = await session.get(model, key)
    if not row or row.user_id != user_id:
        raise NotFound()
    return row


def validate_email(value):
    value = value.strip().casefold()
    if len(value) > 255 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
        raise Invalid("Некорректная почта", "INVALID_EMAIL")
    return value


def validate_password(value):
    if not value or len(value) > 512 or any(c in value for c in "\r\n\x00"):
        raise Invalid("Некорректный пароль почты", "INVALID_PASSWORD")
    return value


async def add_mailbox(session, user_id, email, password):
    existing = await session.scalar(
        select(OnboardingMailbox).where(
            OnboardingMailbox.user_id == user_id, OnboardingMailbox.email == email
        )
    )
    if existing:
        if existing.status in {
            "MAIL_UNCHECKED",
            "MAIL_READY",
            "MAIL_QUEUED",
            "MAIL_CHECKING",
        }:
            await mail_worker.enqueue_check(session, existing)
        return existing, False
    secret = CredentialSecret(
        user_id=user_id, kind="EMAIL_PASSWORD", ciphertext=encrypt(password)
    )
    session.add(secret)
    await session.flush()
    mailbox = OnboardingMailbox(
        user_id=user_id,
        email=email,
        provider=email_provider(email),
        password_secret_id=secret.id,
    )
    session.add(mailbox)
    await session.flush()
    await mail_worker.enqueue_check(session, mailbox)
    return mailbox, True


class MailboxInput(CamelModel):
    email: str
    password: SecretStr


@router.get("/status")
async def status(user: CurrentUser, session: SessionDep):
    fresh = datetime.now(UTC) - timedelta(seconds=30)
    workers = list(
        await session.scalars(
            select(MailWorkerHeartbeat).where(MailWorkerHeartbeat.heartbeat_at > fresh)
        )
    )
    counts = dict(
        (
            await session.execute(
                select(OnboardingMailbox.status, func.count())
                .where(OnboardingMailbox.user_id == user.id)
                .group_by(OnboardingMailbox.status)
            )
        ).all()
    )
    return {
        "enabled": settings.mail_worker_enabled,
        "onlineWorkers": sum(w.enabled for w in workers),
        "statusCounts": counts,
        "concurrency": settings.mail_worker_concurrency,
    }


@router.get("/mailboxes")
async def mailboxes(user: CurrentUser, session: SessionDep):
    rows = await session.scalars(
        select(OnboardingMailbox)
        .where(OnboardingMailbox.user_id == user.id)
        .order_by(OnboardingMailbox.created_at.desc())
        .limit(5000)
    )
    return [mailbox_out(row) for row in rows]


@router.post("/mailboxes", status_code=201)
async def create(payload: MailboxInput, user: CurrentUser, session: SessionDep):
    await session.execute(select(User.id).where(User.id == user.id).with_for_update())
    mailbox, created = await add_mailbox(
        session,
        user.id,
        validate_email(payload.email),
        validate_password(payload.password.get_secret_value()),
    )
    await session.commit()
    return {**mailbox_out(mailbox), "created": created}


@router.post("/imports", status_code=201)
async def import_mailboxes(
    user: CurrentUser, session: SessionDep, file: UploadFile = File(...)
):
    try:
        if not (file.filename or "").casefold().endswith((".txt", ".csv")):
            raise Invalid("Нужен TXT или CSV")
        raw = await file.read(2 * 1024 * 1024 + 1)
        if len(raw) > 2 * 1024 * 1024:
            raise Invalid("Файл превышает 2 МиБ")
        try:
            source = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise Invalid("Сохраните файл в UTF-8") from None
        is_csv = file.filename.casefold().endswith(".csv")
    finally:
        await file.close()
    lines = [
        (i, line)
        for i, line in enumerate(source.splitlines(), 1)
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if len(lines) > 5001:
        raise Invalid("Не более 5000 ящиков")
    names = None
    delimiter = None
    if is_csv:
        if not lines:
            raise Invalid("Пустой файл")
        delimiter = max(",;|\t", key=lines[0][1].count)
        try:
            names = next(
                csv.reader([lines.pop(0)[1]], delimiter=delimiter, strict=True)
            )
        except csv.Error:
            raise Invalid("Неверный заголовок CSV") from None
        names = [v.strip().casefold() for v in names]
        if not {"email", "email_password"}.issubset(names) or len(set(names)) != len(
            names
        ):
            raise Invalid("CSV: email,email_password")
    if not lines or len(lines) > 5000:
        raise Invalid("Файл должен содержать от 1 до 5000 ящиков")
    await session.execute(select(User.id).where(User.id == user.id).with_for_update())
    errors = []
    created = existing = valid = 0
    for number, line in lines:
        try:
            if names:
                values = next(csv.reader([line], delimiter=delimiter, strict=True))
                if len(values) != len(names):
                    raise ValueError()
                row = dict(zip(names, values))
                email = row["email"]
                password = row["email_password"]
            else:
                choices = [line.split(sep, 1) for sep in (":", "|", ";") if sep in line]
                choices = [
                    v
                    for v in choices
                    if re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", v[0].strip())
                ]
                if len(choices) != 1:
                    raise ValueError()
                email, password = choices[0]
            email = validate_email(email)
            password = validate_password(password)
        except Exception:
            errors.append({"row": number, "code": "INVALID_FORMAT"})
            continue
        _, added = await add_mailbox(session, user.id, email, password)
        created += int(added)
        existing += int(not added)
        valid += 1
    await session.commit()
    return {
        "total": len(lines),
        "valid": valid,
        "invalid": len(errors),
        "created": created,
        "existing": existing,
        "errors": errors,
    }


@router.get("/mailboxes/{mailbox_id}")
async def detail(mailbox_id: uuid.UUID, user: CurrentUser, session: SessionDep):
    mailbox = await owned(session, OnboardingMailbox, mailbox_id, user.id)
    jobs = await session.scalars(
        select(MailJob)
        .where(MailJob.mailbox_id == mailbox.id)
        .order_by(MailJob.created_at.desc())
        .limit(30)
    )
    return {**mailbox_out(mailbox), "jobs": [job_out(job) for job in jobs]}


@router.post("/mailboxes/{mailbox_id}/check")
async def check(mailbox_id: uuid.UUID, user: CurrentUser, session: SessionDep):
    mailbox = await owned(session, OnboardingMailbox, mailbox_id, user.id)
    job = await mail_worker.enqueue_check(session, mailbox, force=True)
    await session.commit()
    return job_out(job)


class MailboxPatch(CamelModel):
    password: SecretStr | None = None
    access_method: str | None = None
    proxy_id: uuid.UUID | None = None


@router.patch("/mailboxes/{mailbox_id}")
async def patch(
    mailbox_id: uuid.UUID, payload: MailboxPatch, user: CurrentUser, session: SessionDep
):
    mailbox = await owned(session, OnboardingMailbox, mailbox_id, user.id)
    await session.refresh(mailbox, with_for_update=True)
    if payload.proxy_id:
        await owned(session, OnboardingProxy, payload.proxy_id, user.id)
    if payload.access_method and payload.access_method not in {
        "AUTO",
        "BROWSER",
        "IMAP",
        "OAUTH",
        "OAUTH_API",
    }:
        raise Invalid("Неверный способ доступа")
    if payload.password:
        secret = await session.get(CredentialSecret, mailbox.password_secret_id)
        secret.ciphertext = encrypt(
            validate_password(payload.password.get_secret_value())
        )
    if "access_method" in payload.model_fields_set and payload.access_method:
        mailbox.access_method = payload.access_method
    if "proxy_id" in payload.model_fields_set:
        mailbox.proxy_id = payload.proxy_id
    await mail_worker.invalidate_session(session, mailbox)
    await mail_worker.enqueue_check(session, mailbox, force=True)
    await session.commit()
    return mailbox_out(mailbox)


class OtpInput(CamelModel):
    mailbox_id: uuid.UUID
    account_id: uuid.UUID | None = None
    platform: str
    requested_at: datetime
    request_key: str = Field(min_length=1, max_length=160)


@router.post("/otp-requests", status_code=201)
async def otp_request(payload: OtpInput, user: CurrentUser, session: SessionDep):
    if payload.requested_at.tzinfo is None:
        raise Invalid("requested_at должен включать часовой пояс")
    await owned(session, OnboardingMailbox, payload.mailbox_id, user.id)
    job = await mail_worker.request_otp(
        session,
        payload.mailbox_id,
        user.id,
        payload.platform.upper(),
        payload.requested_at,
        payload.request_key,
        payload.account_id,
    )
    await session.commit()
    return job_out(job)


@router.get("/requests/{request_id}")
async def request_status(request_id: uuid.UUID, user: CurrentUser, session: SessionDep):
    return job_out(await owned(session, MailJob, request_id, user.id))


@router.post("/requests/{request_id}/consume")
async def consume(request_id: uuid.UUID, user: CurrentUser, session: SessionDep):
    code, received = await mail_worker.consume(session, request_id, user.id)
    return JSONResponse(
        {"code": code, "receivedAt": received.isoformat()},
        headers={"Cache-Control": "no-store"},
    )
