"""Durable mailbox queue, encrypted sessions and single-consumer OTP delivery."""

import asyncio
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime, timedelta
import json
import uuid
from urllib.parse import urlsplit, unquote
from sqlalchemy import select, func, text, update, delete
from app.core.config import settings
from app.core.crypto import encrypt, decrypt
from app.db.base import SessionMaker
from app.db.models import Account
from app.db.onboarding_models import CredentialSecret, OnboardingProxy
from app.db.tiktok_onboarding_models import OnboardingMailbox, TikTokOnboardingAccount
from app.db.mail_models import MailJob, MailWorkerHeartbeat
from app.services.onboarding_geo import OnboardingError, utc, proxy_url, check_proxy
from app.services.mail_codes import select_code, DOMAINS

ACTIVE = {"QUEUED", "RUNNING"}
TERMINAL = {
    "SUCCEEDED",
    "FAILED",
    "NEEDS_ATTENTION",
    "CANCELLED",
    "CONSUMED",
    "EXPIRED",
}


async def invalidate_session(session, mailbox):
    mailbox.generation += 1
    mailbox.session_ciphertext = None
    mailbox.session_updated_at = None
    mailbox.status = "MAIL_UNCHECKED"
    mailbox.last_error = None
    for job in await session.scalars(
        select(MailJob).where(
            MailJob.mailbox_id == mailbox.id, MailJob.status.in_(ACTIVE)
        )
    ):
        job.status = "CANCELLED"
        job.last_error = "MAIL_CREDENTIALS_CHANGED"
        job.finished_at = datetime.now(UTC)
    await session.flush()


async def owned_mailbox(session, mailbox_id, user_id):
    mailbox = await session.get(OnboardingMailbox, mailbox_id)
    if not mailbox or mailbox.user_id != user_id:
        raise OnboardingError("MAILBOX_NOT_FOUND")
    return mailbox


async def enqueue_check(session, mailbox, *, force=False):
    await session.refresh(mailbox, with_for_update=True)
    if (
        not force
        and mailbox.status == "MAIL_READY"
        and mailbox.checked_at
        and utc(mailbox.checked_at) > datetime.now(UTC) - timedelta(minutes=5)
    ):
        return None
    await session.execute(
        select(OnboardingMailbox.id)
        .where(OnboardingMailbox.id == mailbox.id)
        .with_for_update()
    )
    existing = await session.scalar(
        select(MailJob).where(
            MailJob.mailbox_id == mailbox.id,
            MailJob.kind == "CHECK",
            MailJob.status.in_(ACTIVE),
        )
    )
    if existing:
        return existing
    job = MailJob(
        user_id=mailbox.user_id,
        mailbox_id=mailbox.id,
        kind="CHECK",
        request_key="check:" + str(uuid.uuid4()),
        generation=mailbox.generation,
        requested_at=datetime.now(UTC),
        deadline_at=datetime.now(UTC) + timedelta(days=1),
    )
    session.add(job)
    mailbox.status = "MAIL_QUEUED"
    mailbox.last_error = None
    await session.flush()
    return job


async def request_otp(
    session, mailbox_id, user_id, platform, requested_at, request_key, account_id=None
):
    if platform not in DOMAINS:
        raise OnboardingError("MAIL_PLATFORM_UNSUPPORTED")
    requested_at = utc(requested_at)
    now = datetime.now(UTC)
    if not now - timedelta(minutes=10) < requested_at <= now + timedelta(seconds=5):
        raise OnboardingError("MAIL_REQUEST_TIME_INVALID")
    mailbox = await owned_mailbox(session, mailbox_id, user_id)
    if account_id:
        account = await session.get(Account, account_id)
        if not account or account.user_id != user_id:
            raise OnboardingError("MAIL_ACCOUNT_MISMATCH")
        linked = await session.get(TikTokOnboardingAccount, account_id)
        if linked and linked.mailbox_id != mailbox_id:
            raise OnboardingError("MAIL_ACCOUNT_MISMATCH")
    await session.execute(
        select(OnboardingMailbox.id)
        .where(OnboardingMailbox.id == mailbox.id)
        .with_for_update()
    )
    existing = await session.scalar(
        select(MailJob).where(
            MailJob.user_id == user_id, MailJob.request_key == request_key
        )
    )
    if existing:
        if (
            existing.mailbox_id != mailbox_id
            or existing.platform != platform
            or existing.account_id != account_id
            or utc(existing.requested_at) != requested_at
        ):
            raise OnboardingError("MAIL_REQUEST_CONFLICT")
        return existing
    job = MailJob(
        user_id=user_id,
        mailbox_id=mailbox_id,
        kind="OTP",
        platform=platform,
        account_id=account_id,
        request_key=request_key,
        generation=mailbox.generation,
        requested_at=requested_at,
        deadline_at=requested_at + timedelta(seconds=settings.mail_otp_timeout_sec),
    )
    session.add(job)
    await session.flush()
    return job


async def assert_running(session, job_id, runner_id):
    job, mailbox = await locked_job(session, job_id)
    if (
        not job
        or job.status != "RUNNING"
        or job.runner_id != runner_id
        or not job.lease_until
        or utc(job.lease_until) <= datetime.now(UTC)
    ):
        raise OnboardingError("MAIL_JOB_CANCELLED")
    if mailbox.generation != job.generation:
        raise OnboardingError("MAIL_CREDENTIALS_CHANGED")
    return job, mailbox


async def locked_job(session, job_id):
    # All writers lock mailbox -> job, including credential rotation.
    snapshot = await session.get(MailJob, job_id)
    if not snapshot:
        return None, None
    mailbox = await session.get(
        OnboardingMailbox,
        snapshot.mailbox_id,
        with_for_update=True,
        populate_existing=True,
    )
    job = await session.get(
        MailJob, job_id, with_for_update=True, populate_existing=True
    )
    return job, mailbox


async def step(job_id, runner_id, name, *, password=False):
    async with SessionMaker() as session:
        job, _ = await assert_running(session, job_id, runner_id)
        if password:
            if job.password_submitted:
                raise OnboardingError("MAIL_PASSWORD_ALREADY_SUBMITTED")
            job.password_submitted = True
        job.step = name
        job.events = [
            *(job.events or [])[-99:],
            {"step": name, "at": datetime.now(UTC).isoformat()},
        ]
        await session.commit()


async def claim(job_id, runner_id):
    async with SessionMaker() as session:
        if session.get_bind().dialect.name == "postgresql":
            await session.execute(text("SELECT pg_advisory_xact_lock(73917117)"))
        job, mailbox = await locked_job(session, job_id)
        if not job or job.status != "QUEUED":
            return None
        if mailbox.generation != job.generation:
            job.status = "CANCELLED"
            job.last_error = "MAIL_CREDENTIALS_CHANGED"
            job.finished_at = datetime.now(UTC)
            await session.commit()
            return None
        if utc(job.deadline_at) <= datetime.now(UTC):
            job.status = "FAILED"
            job.last_error = (
                "OTP_TIMEOUT" if job.kind == "OTP" else "MAIL_QUEUE_TIMEOUT"
            )
            job.finished_at = datetime.now(UTC)
            await session.commit()
            return None
        running = await session.scalar(
            select(func.count()).select_from(MailJob).where(MailJob.status == "RUNNING")
        )
        if running >= settings.mail_worker_concurrency:
            return None
        # Serialize the same address even when imported by different owners.
        busy = await session.scalar(
            select(MailJob.id)
            .join(OnboardingMailbox, OnboardingMailbox.id == MailJob.mailbox_id)
            .where(
                MailJob.status == "RUNNING", OnboardingMailbox.email == mailbox.email
            )
            .limit(1)
        )
        if busy:
            return None
        now = datetime.now(UTC)
        job.status = "RUNNING"
        job.runner_id = runner_id
        job.started_at = now
        job.lease_until = now + timedelta(seconds=settings.mail_job_lease_sec)
        if job.kind == "CHECK":
            job.deadline_at = now + timedelta(seconds=settings.mail_check_timeout_sec)
            mailbox.status = "MAIL_CHECKING"
        await session.commit()
        return job


async def heartbeat(job_id, runner_id):
    while True:
        await asyncio.sleep(10)
        async with SessionMaker() as session:
            job, _ = await assert_running(session, job_id, runner_id)
            job.lease_until = datetime.now(UTC) + timedelta(
                seconds=settings.mail_job_lease_sec
            )
            await session.commit()


class ImapProvider:
    def __init__(self, email, password, provider="RAMBLER"):
        self.email = email
        self.password = password
        self.provider = provider

    async def ensure(self):
        await self.messages(None, "TIKTOK")
        return None

    async def messages(self, since, platform):
        from app.services.tiktok_mail import _rambler, _microsoft_imap

        read = _rambler if self.provider == "RAMBLER" else _microsoft_imap
        return await asyncio.to_thread(read, self.email, self.password, since)


class OAuthProvider:
    def __init__(self, account_id):
        self.account_id = account_id

    async def ensure(self):
        await self.messages(None, "TIKTOK")
        return None

    async def messages(self, since, platform):
        from app.services import tiktok_mail

        async with SessionMaker() as session:
            account = await session.get(TikTokOnboardingAccount, self.account_id)
            return await tiktok_mail.legacy_messages(session, account, since)


class ReadyProvider:
    """Keep one selected adapter for the entire OTP request."""
    def __init__(self, provider, state):
        self.provider, self.state = provider, state

    async def ensure(self):
        return self.state

    async def messages(self, since, platform):
        return await self.provider.messages(since, platform)


@asynccontextmanager
async def provider_for(mailbox, password, saved, proxy, job_id, runner_id):
    from contextlib import AsyncExitStack
    from app.db.models import AccountMailbox
    from app.services.mail_browser import microsoft_browser

    method = mailbox.access_method
    candidates = []
    if mailbox.provider == "MICROSOFT" and method in {"AUTO", "OAUTH", "OAUTH_API"}:
        async with SessionMaker() as session:
            account = await session.scalar(select(TikTokOnboardingAccount).join(
                AccountMailbox, AccountMailbox.account_id == TikTokOnboardingAccount.id
            ).where(TikTokOnboardingAccount.mailbox_id == mailbox.id,
                    AccountMailbox.user_id == mailbox.user_id))
        if proxy and method != "AUTO":
            raise OnboardingError("MAIL_PROXY_UNSUPPORTED")
        if account and not proxy:
            candidates.append(("OAUTH_API", OAuthProvider(account.id)))
        elif method != "AUTO":
            raise OnboardingError("EMAIL_OAUTH_REQUIRED")
    if mailbox.provider in {"MICROSOFT", "RAMBLER"} and method in {"AUTO", "IMAP"}:
        # IMAP currently has no per-mailbox proxy adapter. Never silently
        # bypass an explicitly configured mailbox proxy.
        if not proxy and not (method == "AUTO" and saved):
            candidates.append(("IMAP", ImapProvider(mailbox.email, password, mailbox.provider)))
        elif method == "IMAP":
            raise OnboardingError("MAIL_PROXY_UNSUPPORTED")
    if mailbox.provider == "MICROSOFT" and method in {"AUTO", "BROWSER"}:
        candidates.append(("BROWSER", None))
    if not candidates:
        raise OnboardingError("EMAIL_PROVIDER_UNSUPPORTED")
    fallback = {"EMAIL_AUTH_FAILED", "EMAIL_TIMEOUT", "EMAIL_PROVIDER_UNAVAILABLE",
                "EMAIL_OAUTH_REQUIRED", "MAIL_TIMEOUT"}
    last_error = "EMAIL_PROVIDER_UNSUPPORTED"
    for name, adapter in candidates:
        stack = AsyncExitStack()
        try:
            await step(job_id, runner_id, "PROVIDER_" + name)
            if name == "BROWSER":
                adapter = await stack.enter_async_context(microsoft_browser(
                    mailbox.email, password, saved, proxy,
                    lambda: step(job_id, runner_id, "SUBMIT_PASSWORD", password=True),
                ))
                state = await adapter.ensure()
            else:
                async with asyncio.timeout(settings.tiktok_mail_timeout_sec):
                    state = await adapter.ensure()
        except TimeoutError:
            await stack.aclose()
            last_error = "EMAIL_TIMEOUT"
            if method != "AUTO":
                raise OnboardingError(last_error) from None
            continue
        except OnboardingError as exc:
            await stack.aclose()
            last_error = exc.code
            if method != "AUTO" or exc.code not in fallback:
                raise
            continue
        except BaseException:
            await stack.aclose()
            raise
        # Errors after selecting an adapter never restart password login or
        # select a different mailbox while an OTP request is in progress.
        try:
            yield ReadyProvider(adapter, state)
        finally:
            await stack.aclose()
        return
    raise OnboardingError(last_error)


async def persist_session(job_id, runner_id, state):
    async with SessionMaker() as session:
        _, mailbox = await assert_running(session, job_id, runner_id)
        if state is not None:
            mailbox.session_ciphertext = encrypt(
                json.dumps(
                    {
                        "email": mailbox.email,
                        "generation": mailbox.generation,
                        "state": state,
                    }
                )
            )
            mailbox.session_updated_at = datetime.now(UTC)
        mailbox.status = "MAIL_READY"
        mailbox.last_error = None
        mailbox.checked_at = datetime.now(UTC)
        for account in await session.scalars(
            select(TikTokOnboardingAccount).where(
                TikTokOnboardingAccount.mailbox_id == mailbox.id
            )
        ):
            account.mail_status = "MAIL_VALID"
            account.last_mail_error = None
            account.mail_checked_at = mailbox.checked_at
        await session.commit()


async def run_job(job_id, runner_id):
    job = await claim(job_id, runner_id)
    if job is None:
        return
    timer = asyncio.create_task(heartbeat(job.id, runner_id))
    error = "MAIL_PROVIDER_UNAVAILABLE"
    code = None
    received = None
    try:
        remaining = max(
            0.001, (utc(job.deadline_at) - datetime.now(UTC)).total_seconds()
        )
        async with asyncio.timeout(remaining):
            async with SessionMaker() as session:
                mailbox = await session.get(OnboardingMailbox, job.mailbox_id)
                secret = await session.get(CredentialSecret, mailbox.password_secret_id)
                if not secret or secret.user_id != mailbox.user_id:
                    raise OnboardingError("SECRET_UNAVAILABLE")
                password = decrypt(secret.ciphertext)
                saved = None
                if mailbox.session_ciphertext:
                    payload = json.loads(decrypt(mailbox.session_ciphertext))
                    if (
                        payload.get("email") != mailbox.email
                        or payload.get("generation") != mailbox.generation
                    ):
                        raise OnboardingError("MAIL_SESSION_INVALID")
                    saved = payload["state"]
                proxy = None
                if mailbox.proxy_id:
                    row = await session.get(OnboardingProxy, mailbox.proxy_id)
                    if not row or row.user_id != mailbox.user_id:
                        raise OnboardingError("MAIL_PROXY_UNAVAILABLE")
                    await check_proxy(session, row)
                    if row.status != "HEALTHY":
                        raise OnboardingError("MAIL_PROXY_UNAVAILABLE")
                    raw = urlsplit(await proxy_url(session, row))
                    host = f"[{raw.hostname}]" if ":" in raw.hostname else raw.hostname
                    proxy = {
                        "server": f"{raw.scheme}://{host}:{raw.port}",
                        "username": unquote(raw.username or ""),
                        "password": unquote(raw.password or ""),
                    }
            await step(job.id, runner_id, "OPEN_MAILBOX")
            async with provider_for(
                mailbox, password, saved, proxy, job.id, runner_id
            ) as provider:
                state = await provider.ensure()
                await persist_session(job.id, runner_id, state)
                await step(job.id, runner_id, "MAIL_READY")
                if job.kind == "OTP":
                    await step(job.id, runner_id, "WAITING_OTP")
                    while datetime.now(UTC) < utc(job.deadline_at):
                        async with SessionMaker() as session:
                            await assert_running(session, job.id, runner_id)
                        found = select_code(
                            await provider.messages(
                                utc(job.requested_at), job.platform
                            ),
                            job.platform,
                            mailbox.email,
                            job.requested_at,
                        )
                        if found:
                            code, received = found
                            break
                        await asyncio.sleep(
                            min(
                                settings.mail_poll_interval_sec,
                                max(
                                    0,
                                    (
                                        utc(job.deadline_at) - datetime.now(UTC)
                                    ).total_seconds(),
                                ),
                            )
                        )
                    if not code:
                        raise OnboardingError("OTP_TIMEOUT")
            error = None
    except OnboardingError as exc:
        error = exc.code
    except TimeoutError:
        error = "OTP_TIMEOUT" if job.kind == "OTP" else "MAIL_TIMEOUT"
    except asyncio.CancelledError:
        error = "MAIL_WORKER_INTERRUPTED"
        raise
    except Exception:
        error = "MAIL_PROVIDER_UNAVAILABLE"
    finally:
        timer.cancel()
        with suppress(asyncio.CancelledError, Exception):
            await timer
        async with SessionMaker() as session:
            current, mailbox = await locked_job(session, job.id)
            if (
                current
                and mailbox
                and current.status == "RUNNING"
                and current.runner_id == runner_id
            ):
                if not current.lease_until or utc(current.lease_until) <= datetime.now(
                    UTC
                ):
                    error = "MAIL_WORKER_INTERRUPTED"
                if mailbox.generation != job.generation:
                    error = "MAIL_CREDENTIALS_CHANGED"
                current.status = "NEEDS_ATTENTION" if error else "SUCCEEDED"
                current.last_error = error
                current.finished_at = datetime.now(UTC)
                current.lease_until = None
                if error and error != "OTP_TIMEOUT":
                    mailbox.status = "MAIL_NEEDS_ATTENTION"
                    mailbox.last_error = error
                    for account in await session.scalars(
                        select(TikTokOnboardingAccount).where(
                            TikTokOnboardingAccount.mailbox_id == mailbox.id
                        )
                    ):
                        account.mail_status = error
                        account.last_mail_error = error
                if not error and code:
                    current.result_ciphertext = encrypt(code)
                    current.message_received_at = received
                    current.result_expires_at = datetime.now(UTC) + timedelta(
                        seconds=settings.mail_result_ttl_sec
                    )
                await session.commit()
        code = None


async def consume(
    session, job_id, user_id, *, mailbox_id=None, account_id=None, platform=None
):
    job = await session.scalar(
        select(MailJob)
        .where(MailJob.id == job_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not job or job.user_id != user_id:
        raise OnboardingError("MAIL_REQUEST_NOT_FOUND")
    if (
        (mailbox_id and job.mailbox_id != mailbox_id)
        or (account_id and job.account_id != account_id)
        or (platform and job.platform != platform)
    ):
        raise OnboardingError("MAIL_ACCOUNT_MISMATCH")
    if job.status != "SUCCEEDED" or job.kind != "OTP" or job.consumed_at:
        raise OnboardingError("MAIL_RESULT_UNAVAILABLE")
    if not job.result_expires_at or utc(job.result_expires_at) <= datetime.now(UTC):
        job.result_ciphertext = None
        job.status = "EXPIRED"
        await session.commit()
        raise OnboardingError("MAIL_RESULT_EXPIRED")
    result = decrypt(job.result_ciphertext)
    job.result_ciphertext = None
    job.consumed_at = datetime.now(UTC)
    job.status = "CONSUMED"
    await session.commit()
    return result, job.message_received_at


async def wait_result(job_id, user_id, timeout, *, consume_otp=False, **identity):
    until = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < until:
        async with SessionMaker() as session:
            job = await session.get(MailJob, job_id)
            if not job or job.user_id != user_id:
                raise OnboardingError("MAIL_REQUEST_NOT_FOUND")
            if job.status == "SUCCEEDED":
                return (
                    await consume(session, job_id, user_id, **identity)
                    if consume_otp
                    else None
                )
            if job.status in TERMINAL:
                raise OnboardingError(job.last_error or "MAIL_RESULT_UNAVAILABLE")
        await asyncio.sleep(0.5)
    raise OnboardingError("MAIL_WORKER_WAIT_TIMEOUT")


async def recover_expired():
    async with SessionMaker() as session:
        now = datetime.now(UTC)
        ids = list(
            await session.scalars(
                select(MailJob.id)
                .where(MailJob.status == "RUNNING", MailJob.lease_until < now)
                .order_by(MailJob.mailbox_id, MailJob.id)
            )
        )
        for job_id in ids:
            job, mailbox = await locked_job(session, job_id)
            if (
                job.status != "RUNNING"
                or not job.lease_until
                or utc(job.lease_until) >= now
            ):
                continue
            job.status = "NEEDS_ATTENTION"
            job.last_error = "MAIL_WORKER_INTERRUPTED"
            job.finished_at = now
            mailbox.status = "MAIL_NEEDS_ATTENTION"
            mailbox.last_error = job.last_error
        await session.execute(
            update(MailJob)
            .where(
                MailJob.result_expires_at < now, MailJob.result_ciphertext.is_not(None)
            )
            .values(result_ciphertext=None, status="EXPIRED")
        )
        await session.commit()


async def serve(stop):
    runner = str(uuid.uuid4())
    running = {}
    try:
        while not stop.is_set():
            async with SessionMaker() as session:
                await session.merge(
                    MailWorkerHeartbeat(
                        runner_id=runner,
                        heartbeat_at=datetime.now(UTC),
                        enabled=settings.mail_worker_enabled,
                    )
                )
                await session.execute(
                    delete(MailWorkerHeartbeat).where(
                        MailWorkerHeartbeat.heartbeat_at
                        < datetime.now(UTC) - timedelta(days=1)
                    )
                )
                await session.commit()
            await recover_expired()
            if settings.mail_worker_enabled:
                async with SessionMaker() as session:
                    ids = list(
                        await session.scalars(
                            select(MailJob.id)
                            .where(MailJob.status == "QUEUED")
                            .order_by(MailJob.kind.desc(), MailJob.created_at)
                            .limit(50)
                        )
                    )
                for jid in ids:
                    if (
                        jid not in running
                        and len(running) < settings.mail_worker_concurrency
                    ):
                        running[jid] = asyncio.create_task(run_job(jid, runner))
                for jid in list(running):
                    if running[jid].done():
                        with suppress(Exception):
                            running[jid].result()
                        del running[jid]
            try:
                await asyncio.wait_for(stop.wait(), timeout=1)
            except TimeoutError:
                pass
    finally:
        for task in running.values():
            task.cancel()
        await asyncio.gather(*running.values(), return_exceptions=True)
        async with SessionMaker() as session:
            await session.execute(
                delete(MailWorkerHeartbeat).where(
                    MailWorkerHeartbeat.runner_id == runner
                )
            )
            await session.commit()
