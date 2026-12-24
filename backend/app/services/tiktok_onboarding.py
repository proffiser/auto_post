"""Durable TikTok onboarding: one password submission, one recovery, at most two OTP cycles."""

import asyncio, uuid, base64, json, re
from collections import Counter
from datetime import UTC, datetime, timedelta
from io import BytesIO
from PIL import Image, ImageDraw
from sqlalchemy import select, func, text, delete
from app.core.config import settings
from app.core.crypto import decrypt, encrypt
from app.db.base import SessionMaker
from app.db.models import Account, AccountStatus, VmosTask
from app.db.onboarding_models import (
    AccountImportBatch,
    AppInstance,
    OnboardingDevice,
    OnboardingProxy,
    CredentialSecret,
)
from app.db.tiktok_onboarding_models import (
    TikTokOnboardingAccount,
    TikTokAuthJob,
    TikTokOtpRequest,
    TikTokAuthEvidence,
    OnboardingMailbox,
)
from app.services import vmos_tiktok, vmos_tasks, tiktok_mail, tiktok_incidents
from app.services.tasks import task, enqueue
from app.services.onboarding_geo import (
    OnboardingError,
    place_accounts,
    fresh,
    utc,
    check_proxy,
)
from app.services.instagram_onboarding import (
    precheck as infrastructure_precheck,
    refresh_device,
)
from app.services.tiktok_auth_phone import TikTokLoginPhone, EMAIL_ADDRESS
from app.services.vmos_cloud import VMOSCloudError

ACTIVE = {"QUEUED", "RUNNING"}
SAFE_RETRIES = {"UI_TIMEOUT": 1, "APP_CRASH": 1, "NETWORK_TIMEOUT": 2, "PROXY_UNAVAILABLE": 1}


def queue_safe_retry(job, account, slot, error, now):
    """Only pre-credential failures can retry the password flow."""
    if error not in SAFE_RETRIES or job.password_submitted or job.recovery_started or job.otp_cycles:
        return False
    counts = dict(job.retry_counts or {})
    used = counts.get(error, 0)
    if used >= SAFE_RETRIES[error]:
        return False
    counts[error] = used + 1
    job.retry_counts = counts
    job.status = "QUEUED"
    job.step = "AUTH_RETRY_WAIT"
    job.next_retry_at = now + timedelta(seconds=30 * (used + 1))
    job.events = [*(job.events or [])[-99:],
                  {"step": "AUTH_RETRY_WAIT", "at": now.isoformat(), "code": error, "retry": used + 1}]
    account.status = account.auth_status = "AUTH_RETRY_WAIT"
    if slot.status == "NEEDS_ATTENTION":
        slot.status = "ASSIGNED"
    return True


async def set_step(job_id, step, **details):
    async with SessionMaker() as session:
        job = await session.get(TikTokAuthJob, job_id)
        account = await session.get(TikTokOnboardingAccount, job.account_id)
        if job.status != "RUNNING" or account.status == "DISABLED":
            raise OnboardingError("JOB_CANCELLED")
        job.step = step
        # All supplied details are enum/boolean/count values, never UI or credentials.
        job.events = [
            *(job.events or [])[-99:],
            {"step": step, "at": datetime.now(UTC).isoformat(), **details},
        ]
        account.status = step
        account.auth_status = step
        await session.commit()


async def mark_password(job_id):
    async with SessionMaker() as session:
        job = await session.get(TikTokAuthJob, job_id, with_for_update=True)
        if job.status != "RUNNING" or job.password_submitted or job.recovery_started:
            raise OnboardingError("PASSWORD_ALREADY_SUBMITTED")
        job.password_submitted = True
        job.auth_method = "PASSWORD"
        await session.commit()
    await set_step(job_id, "PASSWORD_LOGIN")


async def begin_recovery(job_id, password_result):
    async with SessionMaker() as session:
        job = await session.get(TikTokAuthJob, job_id, with_for_update=True)
        if job.status != "RUNNING" or job.recovery_started:
            raise OnboardingError("RECOVERY_ALREADY_STARTED")
        job.recovery_started = True
        job.auth_method = "RECOVERY_EMAIL"
        await session.commit()
    await set_step(
        job_id,
        "RECOVERY",
        password_login_result=(
            "RATE_LIMITED"
            if password_result == "PASSWORD_RATE_LIMITED"
            else password_result
        ),
        fallback="RECOVERY",
    )


async def new_otp_request(job_id, *, since_password=False):
    async with SessionMaker() as session:
        job = await session.get(TikTokAuthJob, job_id, with_for_update=True)
        account = await session.get(TikTokOnboardingAccount, job.account_id)
        if job.status != "RUNNING" or job.otp_cycles >= 2:
            raise OnboardingError("EMAIL_VERIFICATION_FAILED")
        requested_at = datetime.now(UTC)
        if since_password:
            if not job.password_submitted or job.recovery_started or job.otp_cycles:
                raise OnboardingError("OTP_REQUEST_UNVERIFIED")
            try:
                requested_at = utc(datetime.fromisoformat(next(
                    e["at"] for e in reversed(job.events or [])
                    if e["step"] == "PASSWORD_LOGIN"
                )))
            except (StopIteration, ValueError, KeyError):
                raise OnboardingError("OTP_REQUEST_UNVERIFIED") from None
            if not datetime.now(UTC) - timedelta(minutes=10) < requested_at <= datetime.now(UTC):
                raise OnboardingError("OTP_REQUEST_UNVERIFIED")
        job.otp_cycles += 1
        request = TikTokOtpRequest(
            user_id=job.user_id,
            account_id=account.id,
            email_account_id=account.mailbox_id,
            job_id=job.id,
            cycle=job.otp_cycles,
            requested_at=requested_at,
        )
        session.add(request)
        await session.commit()
        return request.id


async def otp_status(request_id, status):
    async with SessionMaker() as session:
        request = await session.get(TikTokOtpRequest, request_id)
        request.status = status
        if status == "SUBMITTED":
            if request.submitted_at:
                raise OnboardingError("OTP_ALREADY_SUBMITTED")
            request.submitted_at = datetime.now(UTC)
        await session.commit()


async def wait_otp(request_id):
    if settings.mail_worker_enabled:
        from app.services import mail_worker

        async with SessionMaker() as session:
            request = await session.get(TikTokOtpRequest, request_id)
            account = await session.get(TikTokOnboardingAccount, request.account_id)
            auth = await session.get(TikTokAuthJob, request.job_id)
            if (
                auth.status != "RUNNING"
                or request.submitted_at
                or request.email_account_id != account.mailbox_id
            ):
                raise OnboardingError("OTP_ACCOUNT_MISMATCH")
            job = await mail_worker.request_otp(
                session,
                account.mailbox_id,
                account.user_id,
                "TIKTOK",
                utc(request.requested_at),
                "tiktok:" + str(request.id),
                account.id,
            )
            request.status = "REQUESTED"
            await session.commit()
        try:
            code, received = await mail_worker.wait_result(
                job.id,
                account.user_id,
                settings.mail_otp_timeout_sec,
                consume_otp=True,
                mailbox_id=account.mailbox_id,
                account_id=account.id,
                platform="TIKTOK",
            )
        except OnboardingError as exc:
            await otp_status(
                request_id, "OTP_TIMEOUT" if exc.code == "OTP_TIMEOUT" else "FAILED"
            )
            raise
        async with SessionMaker() as session:
            request = await session.get(TikTokOtpRequest, request_id)
            auth = await session.get(TikTokAuthJob, request.job_id)
            if auth.status != "RUNNING":
                raise OnboardingError("JOB_CANCELLED")
            request.status = "RECEIVED"
            request.received_at = received
            await session.commit()
        return code
    deadline = asyncio.get_running_loop().time() + settings.tiktok_otp_timeout_sec
    await otp_status(request_id, "REQUESTED")
    while asyncio.get_running_loop().time() < deadline:
        remaining = deadline - asyncio.get_running_loop().time()
        try:
            async with asyncio.timeout(max(0.001, remaining)):
                async with SessionMaker() as session:
                    request = await session.get(TikTokOtpRequest, request_id)
                    job = await session.get(TikTokAuthJob, request.job_id)
                    if job.status != "RUNNING":
                        raise OnboardingError("JOB_CANCELLED")
                    account = await session.get(
                        TikTokOnboardingAccount, request.account_id
                    )
                    if (
                        request.email_account_id != account.mailbox_id
                        or request.submitted_at
                    ):
                        raise OnboardingError("OTP_ACCOUNT_MISMATCH")
                    found = tiktok_mail.select_code(
                        await tiktok_mail.messages(
                            session, account, utc(request.requested_at)
                        ),
                        account.email,
                        request.requested_at,
                    )
                    if found:
                        request.status = "RECEIVED"
                        request.received_at = found[1]
                        await session.commit()
                        return found[0]
        except TimeoutError:
            break
        await asyncio.sleep(
            min(
                settings.tiktok_otp_poll_interval_sec,
                max(0, deadline - asyncio.get_running_loop().time()),
            )
        )
    await otp_status(request_id, "OTP_TIMEOUT")
    raise OnboardingError("OTP_TIMEOUT")


def redact_evidence(nodes, image, sensitive=()):
    safe_nodes = []
    for original in nodes:
        node = dict(original)
        if (
            node.get("class") == "android.widget.EditText"
            or node.get("password") == "true"
        ):
            for key in ("text", "content-desc", "hint"):
                node[key] = "[REDACTED]"
        for key in ("text", "content-desc", "hint"):
            for secret in sensitive:
                if secret:
                    node[key] = node.get(key, "").replace(secret, "[REDACTED]")
        safe_nodes.append(node)
    screenshot = None
    if image:
        with Image.open(BytesIO(image)) as source:
            pixels = source.convert("RGB")
            # Auth screenshots can include keyboard suggestions or a revealed
            # password. Suppress the entire frame while any input is visible.
            if not nodes or any(
                n.get("class") == "android.widget.EditText"
                or n.get("password") == "true"
                for n in nodes
            ):
                ImageDraw.Draw(pixels).rectangle(
                    (0, 0, pixels.width, pixels.height), fill="black"
                )
            buffer = BytesIO()
            pixels.save(buffer, format="PNG")
            screenshot = base64.b64encode(buffer.getvalue()).decode()
    from xml.etree.ElementTree import Element, SubElement, tostring

    root = Element("hierarchy")
    for node in safe_nodes:
        SubElement(root, "node", node)
    return {"xml": tostring(root, encoding="unicode"), "screenshot": screenshot}


async def capture_evidence(job_id, phone, error, sensitive=()):
    if phone is None:
        return
    nodes = phone.last_nodes
    image = None
    try:
        image = await phone.vmos.screenshot(phone.pad_code)
    except Exception:
        pass
    try:
        payload = redact_evidence(nodes, image, sensitive)
        async with SessionMaker() as session:
            job = await session.get(TikTokAuthJob, job_id)
            slot = await session.get(AppInstance, job.app_instance_id)
            session.add(
                TikTokAuthEvidence(
                    user_id=job.user_id,
                    job_id=job.id,
                    step=job.step,
                    error_code=error,
                    app_version=slot.app_version,
                    ciphertext=encrypt(json.dumps(payload)),
                    expires_at=datetime.now(UTC)
                    + timedelta(hours=settings.tiktok_evidence_ttl_hours),
                )
            )
            await session.commit()
    except Exception:
        # Never allow diagnostic failure to restart authentication.
        pass


async def authenticate(phone, account, job_id, password):
    """The persisted counters protect every credential/code side effect."""
    async with SessionMaker() as session:
        state = await session.get(TikTokAuthJob, job_id)
        if (not state or state.status != "RUNNING" or state.account_id != account.id
                or state.user_id != account.user_id):
            raise OnboardingError("JOB_CANCELLED")
    resume_recovery = bool(state.password_submitted and state.recovery_started and not state.otp_cycles
                           and state.auth_method == 'RECOVERY_EMAIL'
                           and (state.retry_counts or {}).get('resume_recovery_navigation') == 1)
    if state.password_submitted:
        # An explicit continuation can finish the email factor from this
        # exact job. Its original password/recovery/OTP counters survive.
        if resume_recovery:
            await phone._open_app()
            result = 'PASSWORD_RATE_LIMITED'
        elif state.recovery_started or state.otp_cycles:
            return state.auth_method or "PASSWORD"
        else:
            await phone._open_app()
            nodes, _ = await phone.read("OTP", allow_result=True)
            text = " ".join(phone.label(n) for n in nodes)
            if not (phone.code_visible(nodes) or (
                phone.email_option(nodes) and EMAIL_ADDRESS.search(text)
            )):
                return state.auth_method or "PASSWORD"
            result = "EMAIL_CODE_REQUIRED"
    else:
        if await phone.existing_session():
            await set_step(job_id, "EXISTING_SESSION")
            return "EXISTING_SESSION"
        await set_step(job_id, "PASSWORD_LOGIN")
        result = await phone.password_login(password, lambda: mark_password(job_id))
    await set_step(job_id, result if result != "SUCCESS" else "PASSWORD_ACCEPTED")
    if result in {"PASSWORD_RATE_LIMITED", "EMAIL_CODE_REQUIRED"}:
        recovery = result == "PASSWORD_RATE_LIMITED"
        method = "RECOVERY_EMAIL" if recovery else "PASSWORD_EMAIL"
        if recovery:
            if resume_recovery:
                await set_step(job_id, 'RECOVERY', continuation=True)
            else:
                await begin_recovery(job_id, result)
        else:
            async with SessionMaker() as state:
                job = await state.get(TikTokAuthJob, job_id, with_for_update=True)
                if job.status != "RUNNING" or not job.password_submitted or job.recovery_started:
                    raise OnboardingError("OTP_REQUEST_UNVERIFIED")
                job.auth_method = method
                await state.commit()
            await set_step(job_id, "PASSWORD_EMAIL_VERIFICATION")
        request_id = None

        async def request(*, already_sent=False):
            nonlocal request_id
            request_id = await new_otp_request(job_id, since_password=already_sent)

        if recovery:
            await phone.request_email_code(account.email, request)
        else:
            await phone.request_password_email_code(account.email, request)
        for cycle in range(2):
            if request_id is None:
                raise OnboardingError("OTP_REQUEST_MISSING")
            await set_step(job_id, "WAITING_EMAIL_OTP")
            try:
                code = await wait_otp(request_id)
            except OnboardingError as exc:
                if exc.code != "OTP_TIMEOUT" or cycle:
                    raise
                await otp_status(request_id, "OTP_TIMEOUT")
                await phone.resend(request)
                continue
            await otp_status(request_id, "SUBMITTED")
            await set_step(job_id, "OTP_RECEIVED")
            try:
                result = await phone.submit_otp(code)
            finally:
                code = ""
            if result == "INVALID_OTP" and cycle == 0:
                await otp_status(request_id, "INVALID_OTP")
                await phone.resend(request)
                continue
            await otp_status(
                request_id,
                "VERIFICATION_FAILED" if result == "INVALID_OTP" else "CHECK_SESSION",
            )
            # Verification failed may be a false negative. Always restart and
            # prove the actual session; never replay a submitted code.
            return method
    if result in {"SUCCESS", "VERIFICATION_FAILED"}:
        return "PASSWORD"
    raise OnboardingError(result or "UNKNOWN_SCREEN")


@task("tiktok_auth", retry_delays=())
async def run_auth(job_id: str):
    jid = uuid.UUID(job_id)
    job = await claim_job(jid)
    if job is None:
        return
    error = "DEVICE_ERROR"
    method = None
    phone = None
    password = ""
    try:
        async with asyncio.timeout(900):
            async with SessionMaker() as session:
                account = await session.get(TikTokOnboardingAccount, job.account_id)
                device = await session.get(OnboardingDevice, job.device_id)
                slot = await session.get(AppInstance, job.app_instance_id)
                proxy = await session.get(OnboardingProxy, job.proxy_id)
                await set_step(jid, "PRECHECK")
                if not job.continue_session_only:
                    await set_step(jid, "MAIL_CHECK")
                    await tiktok_mail.validate(session, account)
                async with vmos_tiktok.client() as vmos:
                    if slot.platform != "tiktok":
                        raise OnboardingError("APP_PLATFORM_MISMATCH")
                    await infrastructure_precheck(
                        session, account, device, slot, proxy, vmos
                    )
                    slot.status = "AUTHENTICATING"
                    await session.commit()
                    phone = TikTokLoginPhone(
                        vmos,
                        device.provider_ref,
                        account.username,
                        android_user_id=slot.android_user_id,
                        package_name=slot.package_name,
                    )
                    try:
                        if job.continue_session_only:
                            method = "MANUAL"
                        else:
                            secret = await session.get(
                                CredentialSecret, account.password_secret_id
                            )
                            if not secret or secret.user_id != account.user_id:
                                raise OnboardingError("SECRET_UNAVAILABLE")
                            password = decrypt(secret.ciphertext)
                            method = await authenticate(phone, account, jid, password)
                        proof = await phone.validate_session(
                            lambda step: set_step(jid, step)
                        )
                        if (
                            not isinstance(proof, dict)
                            or proof.get("username", "").casefold()
                            != account.username.casefold()
                            or not all(
                                proof.get(k) is True
                                for k in (
                                    "sessionValid",
                                    "restarted",
                                    "profileLoadOk",
                                    "feedLoadOk",
                                )
                            )
                        ):
                            raise OnboardingError("SESSION_VALIDATION_FAILED")
                    except OnboardingError as exc:
                        if (
                            exc.code == "SESSION_NOT_CREATED"
                            and job.continue_session_only is False
                        ):
                            async with SessionMaker() as state:
                                latest = await state.get(TikTokAuthJob, jid)
                                if latest.otp_cycles >= 2:
                                    exc = OnboardingError("EMAIL_VERIFICATION_FAILED")
                        await capture_evidence(jid, phone, exc.code, (password,))
                        raise exc from None
                    error = None
    except OnboardingError as exc:
        error = exc.code
    except TimeoutError:
        error = "AUTH_TIMEOUT"
    except asyncio.CancelledError:
        error = "WORKER_INTERRUPTED"
        raise
    except Exception:
        error = "DEVICE_ERROR"
    finally:
        password = ""
        async with SessionMaker() as session:
            job = await session.get(TikTokAuthJob, jid)
            account = await session.get(TikTokOnboardingAccount, job.account_id)
            canonical = await session.get(Account, account.id)
            slot = await session.get(AppInstance, job.app_instance_id)
            now = datetime.now(UTC)
            job.status = "NEEDS_ATTENTION" if error else "READY"
            job.finished_at = now
            job.last_error_code = error
            job.last_error_message = error
            if method:
                job.auth_method = method
            if error:
                if slot.status == "AUTHENTICATING":
                    slot.status = "NEEDS_ATTENTION"
                if error in {"SESSION_NOT_CREATED", "SESSION_ACCOUNT_MISMATCH"}:
                    slot.session_status = error
                account.status = (
                    "WAITING_FOR_GEO_RESOURCE"
                    if error
                    in {
                        "GEO_MISMATCH",
                        "PROXY_GEO_MISMATCH",
                        "DEVICE_GEO_MISMATCH",
                        "DEVICE_PROXY_MISMATCH",
                    }
                    else "NEEDS_ATTENTION"
                )
                account.auth_status = (
                    "PRECHECK_FAILED" if error.startswith("EMAIL_") else error
                )
                account.last_auth_error = (
                    "PRECHECK_FAILED" if error.startswith("EMAIL_") else error
                )
                canonical.status = AccountStatus.paused
                for request in await session.scalars(
                    select(TikTokOtpRequest).where(
                        TikTokOtpRequest.job_id == jid,
                        TikTokOtpRequest.status.in_(
                            ["REQUESTING", "REQUESTED", "RECEIVED"]
                        ),
                    )
                ):
                    request.status = "FAILED"
                    request.last_error = error
            else:
                job.step = "READY"
                job.events = [
                    *(job.events or []),
                    {"step": "READY", "at": now.isoformat()},
                ]
                account.status = "READY"
                account.auth_status = "SESSION_VALID"
                account.last_auth_error = None
                account.last_session_check_at = now
                if method in {"PASSWORD", "PASSWORD_EMAIL", "RECOVERY_EMAIL"}:
                    account.last_login_at = now
                slot.status = "ACTIVE"
                slot.session_status = "SESSION_VALID"
                slot.last_opened_at = now
                canonical.vmos_manual_login_verified_at = now
                canonical.last_check = now
                canonical.status = AccountStatus.active
            if error:
                queue_safe_retry(job, account, slot, error, now)
            if job.phone_lock_id and (
                lock := await session.get(VmosTask, job.phone_lock_id)
            ):
                lock.status = "failed" if error else "success"
                lock.error_code = error
                lock.finished_at = now
            batch = await session.get(AccountImportBatch, account.batch_id)
            await refresh_batch(session, batch)
            if error:
                await tiktok_incidents.detect(session, account.user_id)
            await session.commit()


async def refresh_batch(session, batch):
    # Sessions disable autoflush. Counts must include the job's new terminal
    # state, otherwise the last completed job keeps its batch RUNNING.
    await session.flush()
    accounts = list(
        await session.scalars(
            select(TikTokOnboardingAccount).where(
                TikTokOnboardingAccount.batch_id == batch.id
            )
        )
    )
    counts = Counter(a.status for a in accounts)
    batch.assigned_accounts = sum(bool(a.device_id) for a in accounts)
    batch.ready_accounts = counts["READY"]
    batch.failed_accounts = counts["FAILED"]
    batch.needs_attention = counts["NEEDS_ATTENTION"]
    active = await session.scalar(
        select(func.count())
        .select_from(TikTokAuthJob)
        .join(
            TikTokOnboardingAccount,
            TikTokOnboardingAccount.id == TikTokAuthJob.account_id,
        )
        .where(
            TikTokOnboardingAccount.batch_id == batch.id,
            TikTokAuthJob.status.in_(ACTIVE),
        )
    )
    if batch.status != "ASSIGNING":
        batch.status = (
            "RUNNING"
            if active
            else (
                "WAITING_RESOURCES"
                if counts["WAITING_FOR_GEO_RESOURCE"]
                else (
                    "COMPLETED"
                    if accounts
                    and all(
                        a.status in {"READY", "FAILED", "NEEDS_ATTENTION", "DISABLED"}
                        for a in accounts
                    )
                    else "REVIEW"
                )
            )
        )
    if batch.status == "COMPLETED" and batch.finished_at is None:
        batch.finished_at = datetime.now(UTC)
    return counts


async def create_auth_jobs(session, accounts, continue_session_only=False):
    created = []
    for account in accounts:
        if account.status in {"READY", "DISABLED"}:
            continue
        if not all((account.device_id, account.app_instance_id, account.proxy_id)):
            continue
        existing = await session.scalar(
            select(TikTokAuthJob).where(
                TikTokAuthJob.account_id == account.id,
                TikTokAuthJob.status.in_(ACTIVE),
            )
        )
        if existing:
            continue
        slot = await session.get(AppInstance, account.app_instance_id)
        if slot and slot.assigned_account_id == account.id and slot.status == "NEEDS_ATTENTION":
            slot.status = "ASSIGNED"
        job = TikTokAuthJob(
            user_id=account.user_id,
            account_id=account.id,
            device_id=account.device_id,
            app_instance_id=account.app_instance_id,
            proxy_id=account.proxy_id,
            continue_session_only=continue_session_only
            or account.onboarding_mode == "MANUAL",
        )
        session.add(job)
        created.append(job)
        batch = await session.get(AccountImportBatch, account.batch_id)
        batch.finished_at = None
        account.last_auth_error = None
        account.placement_error = None
        account.auth_status = "QUEUED"
        account.status = "ASSIGNED"
    await session.flush()
    return created


@task("tiktok_placement", retry_delays=())
async def assign_batch(batch_id: str):
    async with SessionMaker() as session:
        batch = await session.get(AccountImportBatch, uuid.UUID(batch_id))
        if not batch or batch.platform != "tiktok" or batch.status != "ASSIGNING":
            return
        user_id = batch.user_id
        proxy_ids = list(
            await session.scalars(
                select(OnboardingProxy.id).where(OnboardingProxy.user_id == user_id)
            )
        )
        device_ids = list(
            await session.scalars(
                select(OnboardingDevice.id).where(OnboardingDevice.user_id == user_id)
            )
        )
    # Network probes run outside placement locks. Failed probes never produce
    # fabricated metadata or a direct-network fallback.
    for proxy_id in proxy_ids:
        async with SessionMaker() as session:
            proxy = await session.get(OnboardingProxy, proxy_id)
            if not fresh(proxy):
                await check_proxy(session, proxy)
            await session.commit()
    try:
        async with vmos_tiktok.client() as vmos:
            for device_id in device_ids:
                async with SessionMaker() as session:
                    device = await session.get(OnboardingDevice, device_id)
                    try:
                        if (
                            device.health_status != "HEALTHY"
                            or not device.last_seen_at
                            or utc(device.last_seen_at)
                            < datetime.now(UTC)
                            - timedelta(
                                seconds=settings.instagram_device_health_ttl_sec
                            )
                        ):
                            await refresh_device(session, device, vmos)
                    except Exception:
                        device.health_status = "UNAVAILABLE"
                    await session.commit()
    except Exception:
        pass
    async with SessionMaker() as session:
        batch = await session.get(
            AccountImportBatch, uuid.UUID(batch_id), with_for_update=True
        )
        if batch.status != "ASSIGNING":
            return
        accounts = list(
            await session.scalars(
                select(TikTokOnboardingAccount)
                .where(
                    TikTokOnboardingAccount.batch_id == batch.id,
                    TikTokOnboardingAccount.status.in_(
                        [
                            "IMPORTED",
                            "VALIDATED",
                            "WAITING_PLACEMENT",
                            "WAITING_FOR_GEO_RESOURCE",
                            "ASSIGNED",
                        ]
                    ),
                )
                .order_by(
                    TikTokOnboardingAccount.created_at, TikTokOnboardingAccount.id
                )
            )
        )
        try:
            await place_accounts(
                session,
                batch.user_id,
                accounts,
                (batch.options_json or {}).get("placementMode", "BALANCED"),
            )
            if (batch.options_json or {}).get("autoStart"):
                await create_auth_jobs(session, accounts)
            batch.status = "REVIEW"
        except OnboardingError as exc:
            batch.status = "REVIEW"
            batch.errors_json = [*(batch.errors_json or []), {"code": exc.code}]
        await refresh_batch(session, batch)
        await session.commit()


async def claim_job(job_id):
    async with SessionMaker() as session:
        if session.bind.dialect.name == "postgresql":
            await session.execute(text("SELECT pg_advisory_xact_lock(73917028)"))
        job = await session.get(TikTokAuthJob, job_id, with_for_update=True)
        if (
            not job
            or job.status != "QUEUED"
            or job.next_retry_at
            and utc(job.next_retry_at) > datetime.now(UTC)
        ):
            return None
        active = await session.scalar(
            select(func.count())
            .select_from(TikTokAuthJob)
            .where(TikTokAuthJob.status == "RUNNING")
        )
        if active >= settings.tiktok_auth_concurrency:
            return None
        account = await session.get(TikTokOnboardingAccount, job.account_id)
        if account.status == "DISABLED":
            job.status = "CANCELLED"
            await session.commit()
            return None
        if not job.continue_session_only and await tiktok_incidents.detect(session, account.user_id):
            account.status = account.auth_status = "PLATFORM_INCIDENT_SUSPECTED"
            job.step = "PLATFORM_INCIDENT_SUSPECTED"
            await session.commit()
            return None
        if settings.mail_worker_enabled and not job.continue_session_only:
            from app.services.mail_worker import enqueue_check

            mailbox = await session.get(OnboardingMailbox, account.mailbox_id)
            if mailbox.status == "MAIL_NEEDS_ATTENTION":
                job.status = "NEEDS_ATTENTION"
                job.last_error_code = mailbox.last_error
                job.finished_at = datetime.now(UTC)
                account.status = "NEEDS_ATTENTION"
                account.auth_status = "PRECHECK_FAILED"
                account.last_auth_error = "PRECHECK_FAILED"
                account.last_mail_error = mailbox.last_error
                account.mail_status = mailbox.last_error
                await refresh_batch(
                    session, await session.get(AccountImportBatch, account.batch_id)
                )
                await session.commit()
                return None
            check = await enqueue_check(session, mailbox)
            if check:
                account.status = account.auth_status = "MAIL_CHECK"
                job.step = "MAIL_CHECK"
                await session.commit()
                return None
        mailbox_busy = await session.scalar(
            select(TikTokAuthJob.id)
            .join(
                TikTokOnboardingAccount,
                TikTokOnboardingAccount.id == TikTokAuthJob.account_id,
            )
            .where(
                TikTokAuthJob.status == "RUNNING",
                TikTokOnboardingAccount.email == account.email,
            )
            .limit(1)
        )
        if mailbox_busy:
            account.status = account.auth_status = "WAITING_MAILBOX"
            await session.commit()
            return None
        device = await session.get(OnboardingDevice, job.device_id)
        lock = VmosTask(
            id=vmos_tasks.direct_task_id(),
            account_id=account.id,
            pad_code=device.provider_ref,
            operation="tiktok_onboarding",
            status="processing",
        )
        job.phone_lock_id = lock.id
        job.status = "RUNNING"
        job.attempt += 1
        job.started_at = datetime.now(UTC)
        job.finished_at = None
        job.next_retry_at = None
        job.last_error_code = job.last_error_message = None
        account_id = account.id
        try:
            await vmos_tasks.reserve_phone(session, lock)
        except VMOSCloudError:
            waiting = await session.get(TikTokOnboardingAccount, account_id)
            waiting.status = "WAITING_DEVICE"
            waiting.auth_status = "WAITING_DEVICE"
            await session.commit()
            return None
        return job


async def scan_pending_onboarding():
    async with SessionMaker() as session:
        await session.execute(
            delete(TikTokAuthEvidence).where(
                TikTokAuthEvidence.expires_at < datetime.now(UTC)
            )
        )
        waiting = list(
            await session.scalars(
                select(AccountImportBatch).where(
                    AccountImportBatch.platform == "tiktok",
                    AccountImportBatch.status == "WAITING_RESOURCES",
                )
            )
        )
        now = datetime.now(UTC)
        for batch in waiting:
            options = batch.options_json or {}
            if not options.get("autoStart"):
                continue
            try:
                last = datetime.fromisoformat(options.get("lastPlacementCheckAt", ""))
            except ValueError:
                last = datetime.min.replace(tzinfo=UTC)
            if utc(last) < now - timedelta(seconds=300):
                batch.status = "ASSIGNING"
                batch.options_json = {
                    **options,
                    "lastPlacementCheckAt": now.isoformat(),
                }
        await session.commit()
        batches = list(
            await session.scalars(
                select(AccountImportBatch.id)
                .where(
                    AccountImportBatch.status == "ASSIGNING",
                    AccountImportBatch.platform == "tiktok",
                )
                .limit(10)
            )
        )
        jobs = list(
            await session.scalars(
                select(TikTokAuthJob.id)
                .where(TikTokAuthJob.status == "QUEUED")
                .order_by(TikTokAuthJob.created_at)
                .limit(30)
            )
        )
    for bid in batches:
        await enqueue("tiktok_placement", batch_id=str(bid))
    for jid in jobs:
        await enqueue("tiktok_auth", job_id=str(jid))


async def recover_onboarding():
    async with SessionMaker() as session:
        for job in await session.scalars(
            select(TikTokAuthJob).where(TikTokAuthJob.status == "RUNNING")
        ):
            job.status = "NEEDS_ATTENTION"
            job.last_error_code = "WORKER_RESTARTED"
            job.finished_at = datetime.now(UTC)
            account = await session.get(TikTokOnboardingAccount, job.account_id)
            account.status = "NEEDS_ATTENTION"
            account.auth_status = "WORKER_RESTARTED"
            if job.phone_lock_id and (
                lock := await session.get(VmosTask, job.phone_lock_id)
            ):
                lock.status = "failed"
                lock.finished_at = datetime.now(UTC)
        await session.commit()
