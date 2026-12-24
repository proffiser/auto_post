"""Durable placement and authentication jobs, using the shared phone lock."""

import asyncio, json, re, time, uuid
from collections import Counter
from datetime import UTC, datetime, timedelta
from sqlalchemy import select, func, text
from sqlalchemy.exc import IntegrityError
from app.core.config import settings
from app.core.crypto import decrypt
from app.db.base import SessionMaker
from app.db.models import Account, AccountStatus, VmosTask, Platform
from app.db.onboarding_models import (
    CredentialSecret,
    GeoProfile,
    OnboardingProxy,
    OnboardingDevice,
    AppInstance,
    AccountImportBatch,
    InstagramAccount,
    InstagramAuthJob,
    AccountGeoEvent,
)
from app.services import vmos_tiktok, vmos_tasks
from app.services.tasks import task, enqueue, выполняется
from app.services.onboarding_geo import (
    OnboardingError,
    check_proxy,
    geo_match,
    environment_warnings,
    proxy_url,
    parse_geo_response,
    place_accounts,
    utc,
    fresh,
)
from app.services.instagram_auth_phone import InstagramLoginPhone, verified_clock
from app.services.vmos_cloud import VMOSCloudError
from app.services.app_instance_policy import production_instance

RETRIES = {
    "UI_TIMEOUT": 1,
    "APP_CRASH": 1,
    "NETWORK_TIMEOUT": 2,
    "PROXY_UNAVAILABLE": 1,
    "INVALID_TOTP": 1,
}
HARD_STOPS = {
    "SECURITY_CHALLENGE",
    "EMAIL_VERIFICATION_REQUIRED",
    "SMS_VERIFICATION_REQUIRED",
    "DEVICE_APPROVAL_REQUIRED",
    "WRONG_PASSWORD",
    "RATE_LIMITED",
    "SESSION_USERNAME_MISMATCH",
    "TOTP_IDENTITY_UNVERIFIED",
}
GEO_ERRORS = {
    "GEO_MISMATCH",
    "PROXY_GEO_MISMATCH",
    "DEVICE_GEO_MISMATCH",
    "ACCOUNT_GEO_REQUIRED",
    "DEVICE_PROXY_MISMATCH",
    "ENVIRONMENT_WARNING",
    "STRICT_REGION_REQUIRED",
}
ACTIVE = {"QUEUED", "RUNNING"}


async def refresh_batch(session, batch):
    # Sessions disable autoflush. Counts must include the job's new terminal
    # state, otherwise the last completed job keeps its batch RUNNING.
    await session.flush()
    accounts = list(
        await session.scalars(
            select(InstagramAccount).where(InstagramAccount.batch_id == batch.id)
        )
    )
    counts = Counter(a.status for a in accounts)
    batch.assigned_accounts = sum(bool(a.device_id) for a in accounts)
    batch.ready_accounts = counts["READY"]
    batch.failed_accounts = counts["FAILED"]
    batch.needs_attention = counts["NEEDS_ATTENTION"]
    active = await session.scalar(
        select(func.count())
        .select_from(InstagramAuthJob)
        .join(InstagramAccount, InstagramAccount.id == InstagramAuthJob.account_id)
        .where(
            InstagramAccount.batch_id == batch.id, InstagramAuthJob.status.in_(ACTIVE)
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
    if batch.status == "COMPLETED":
        batch.finished_at = datetime.now(UTC)
    return counts


async def refresh_device(session, device, vmos=None):
    if device.provider != "VMOS":
        device.health_status = "UNSUPPORTED_PROVIDER"
        return
    if vmos is None:
        async with vmos_tiktok.client() as client:
            return await refresh_device(session, device, client)
    allowed = {
        p.strip() for p in settings.vmos_allowed_pad_codes.split(",") if p.strip()
    }
    if allowed and device.provider_ref not in allowed:
        raise OnboardingError("DEVICE_NOT_ALLOWED")
    devices = await vmos.list_devices()
    row = next((d for d in devices if d.get("padCode") == device.provider_ref), None)
    device.status = "OFFLINE"
    device.health_status = "UNAVAILABLE"
    device.last_seen_at = datetime.now(UTC)
    if row and str(row.get("status")) == "1" and str(row.get("cvmStatus")) == "100":
        echo = await vmos.phone_command(
            device.provider_ref, "getprop ro.build.version.release"
        )
        if not echo.strip():
            raise OnboardingError("DEVICE_ERROR")
        device.android_version = echo.strip()[:40]
        device.status = "ONLINE"
        device.health_status = "HEALTHY"


async def create_auth_jobs(session, accounts, continue_session_only=False):
    created = []
    for account in accounts:
        if account.status in {"READY", "DISABLED"}:
            continue
        if not all((account.device_id, account.app_instance_id, account.proxy_id)):
            continue
        existing = await session.scalar(
            select(InstagramAuthJob).where(
                InstagramAuthJob.account_id == account.id,
                InstagramAuthJob.status.in_(ACTIVE),
            )
        )
        if existing:
            continue
        job = InstagramAuthJob(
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
        account.last_auth_error = None
        account.placement_error = None
        account.auth_status = "QUEUED"
        account.status = "ASSIGNED"
    await session.flush()
    return created


@task("instagram_placement", retry_delays=())
async def assign_batch(batch_id: str):
    async with SessionMaker() as session:
        batch = await session.get(AccountImportBatch, uuid.UUID(batch_id))
        if not batch or batch.status != "ASSIGNING":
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
                select(InstagramAccount)
                .where(
                    InstagramAccount.batch_id == batch.id,
                    InstagramAccount.status.in_(
                        [
                            "IMPORTED",
                            "VALIDATED",
                            "WAITING_PLACEMENT",
                            "WAITING_FOR_GEO_RESOURCE",
                            "ASSIGNED",
                        ]
                    ),
                )
                .order_by(InstagramAccount.created_at, InstagramAccount.id)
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


async def precheck(session, account, device, slot, proxy, vmos):
    if not all(r and r.user_id == account.user_id for r in (device, slot, proxy)):
        raise OnboardingError("RESOURCE_OWNER_MISMATCH")
    if slot.platform == "tiktok" and not production_instance(slot):
        raise OnboardingError("APP_INSTANCE_ROLE_BLOCKED")
    from app.services.onboarding_network import validate_binding
    validate_binding(device, slot, proxy)
    if (
        account.device_id != device.id
        or account.app_instance_id != slot.id
        or account.proxy_id != proxy.id
        or device.proxy_id != proxy.id
        or slot.assigned_account_id != account.id
        or slot.device_id != device.id
        or slot.status not in {"ASSIGNED", "ACTIVE"}
    ):
        raise OnboardingError("BINDING_CHANGED")
    profile = await session.get(GeoProfile, account.geo_profile_id)
    if not profile or device.geo_profile_id != profile.id:
        raise OnboardingError("DEVICE_GEO_MISMATCH")
    if profile.user_id != account.user_id:
        raise OnboardingError("RESOURCE_OWNER_MISMATCH")
    await refresh_device(session, device, vmos)
    await session.commit()
    if device.status != "ONLINE" or device.health_status != "HEALTHY":
        raise OnboardingError("DEVICE_ERROR")
    await check_proxy(session, proxy)
    await session.commit()
    if proxy.status != "HEALTHY":
        raise OnboardingError(
            "PROXY_UNAVAILABLE"
            if proxy.status == "UNAVAILABLE"
            else "PROXY_" + proxy.status
        )
    if error := geo_match(account, profile, proxy):
        session.add(
            AccountGeoEvent(
                user_id=account.user_id,
                account_id=account.id,
                device_id=device.id,
                proxy_id=proxy.id,
                event_type="GEO_MISMATCH",
                details={
                    "code": error,
                    "accountCountry": account.account_geo_country,
                    "proxyCountry": proxy.real_country,
                    "realIp": proxy.real_ip,
                },
            )
        )
        await session.commit()
        raise OnboardingError(error)
    offset = await verified_clock()
    installed = await vmos.phone_command(
        device.provider_ref,
        f"pm list packages --user {slot.android_user_id} {slot.package_name}",
    )
    if "package:" + slot.package_name not in installed.splitlines():
        raise OnboardingError("APP_INSTANCE_ERROR")
    # Applying the already locked device proxy is allowed; choosing a new one
    # here would silently move every other clone and is explicitly forbidden.
    await vmos.wait_operation(
        await vmos.set_proxy(device.provider_ref, await proxy_url(session, proxy))
    )
    raw = await vmos.phone_command(
        device.provider_ref, "curl -fsS --max-time 15 https://ipwho.is/", timeout=25
    )
    observed_geo = parse_geo_response(raw)
    if observed_geo["real_country"] != proxy.real_country:
        raise OnboardingError("DEVICE_PROXY_MISMATCH")
    if error := geo_match(account, profile, type("ObservedGeo", (), observed_geo)()):
        raise OnboardingError(error)
    # Require the checked exit IP, so ADB bypassing a configured app proxy does
    # not masquerade as a verified network route.
    if observed_geo["real_ip"] != proxy.real_ip:
        raise OnboardingError("DEVICE_PROXY_MISMATCH")
    raw = await vmos.phone_command(
        device.provider_ref,
        "getprop persist.sys.timezone; getprop persist.sys.locale; date +%s; dumpsys location",
    )
    lines = raw.splitlines()
    try:
        phone_time = float(lines[2].strip())
    except (IndexError, ValueError):
        raise OnboardingError("DEVICE_TIME_UNVERIFIED") from None
    if abs(phone_time - (time.time() + offset)) >= 5:
        raise OnboardingError("DEVICE_TIME_DRIFT")
    gps = re.search(r"Location\[gps\s+(-?\d+\.\d+),\s*(-?\d+\.\d+)", raw)
    observed = {
        "timezone": lines[0].strip(),
        "locale": lines[1].strip(),
        "gps_lat": float(gps[1]) if gps else None,
        "gps_lon": float(gps[2]) if gps else None,
    }
    device.observed_environment = observed
    warnings = environment_warnings(profile, observed)
    session.add(
        AccountGeoEvent(
            user_id=account.user_id,
            account_id=account.id,
            device_id=device.id,
            proxy_id=proxy.id,
            event_type="GEO_OK" if not warnings else "ENVIRONMENT_WARNING",
            details={
                "country": observed_geo["real_country"],
                "realIp": observed_geo["real_ip"],
                "warnings": warnings,
            },
        )
    )
    await session.commit()
    if warnings and (
        account.geo_policy == "STRICT" or settings.instagram_environment_warning_blocks
    ):
        raise OnboardingError("ENVIRONMENT_WARNING")


async def set_step(job_id, step):
    async with SessionMaker() as session:
        job = await session.get(InstagramAuthJob, job_id)
        account = await session.get(InstagramAccount, job.account_id)
        if job.status != "RUNNING" or account.status == "DISABLED":
            raise OnboardingError("JOB_CANCELLED")
        job.step = step
        job.events = [
            *(job.events or [])[-99:],
            {"step": step, "at": datetime.now(UTC).isoformat()},
        ]
        account.auth_status = step
        account.status = step
        await session.commit()


async def claim_job(job_id):
    async with SessionMaker() as session:
        if session.bind.dialect.name == "postgresql":
            await session.execute(text("SELECT pg_advisory_xact_lock(73917028)"))
        job = await session.get(InstagramAuthJob, job_id, with_for_update=True)
        if (
            not job
            or job.status != "QUEUED"
            or job.next_retry_at
            and utc(job.next_retry_at) > datetime.now(UTC)
        ):
            return None
        active = await session.scalar(
            select(func.count())
            .select_from(InstagramAuthJob)
            .where(InstagramAuthJob.status == "RUNNING")
        )
        if active >= settings.instagram_auth_concurrency:
            return None
        account = await session.get(InstagramAccount, job.account_id)
        if account.status == "DISABLED":
            job.status = "CANCELLED"
            await session.commit()
            return None
        device = await session.get(OnboardingDevice, job.device_id)
        lock = VmosTask(
            id=vmos_tasks.direct_task_id(),
            account_id=account.id,
            pad_code=device.provider_ref,
            operation="ig_onboarding",
            status="processing",
        )
        job.phone_lock_id = lock.id
        job.status = "RUNNING"
        job.attempt += 1
        job.started_at = datetime.now(UTC)
        account_id = account.id
        try:
            await vmos_tasks.reserve_phone(session, lock)
        except VMOSCloudError:
            waiting = await session.get(InstagramAccount, account_id)
            waiting.status = "WAITING_DEVICE"
            waiting.auth_status = "WAITING_DEVICE"
            await session.commit()
            return None
        return job


@task("instagram_auth", retry_delays=())
async def run_auth(job_id: str):
    jid = uuid.UUID(job_id)
    job = await claim_job(jid)
    if job is None:
        return
    error = "SESSION_VALIDATION_FAILED"
    login_performed = False
    try:
        async with asyncio.timeout(900):
            async with SessionMaker() as session:
                account = await session.get(InstagramAccount, job.account_id)
                device = await session.get(OnboardingDevice, job.device_id)
                slot = await session.get(AppInstance, job.app_instance_id)
                proxy = await session.get(OnboardingProxy, job.proxy_id)
                async with vmos_tiktok.client() as vmos:
                    await set_step(jid, "PRECHECK")
                    await precheck(session, account, device, slot, proxy, vmos)
                    await set_step(jid, "GEO_VALIDATE")
                    phone = InstagramLoginPhone(
                        vmos,
                        device.provider_ref,
                        account.username,
                        android_user_id=slot.android_user_id,
                        package_name=slot.package_name,
                    )
                    await set_step(jid, "PREPARING_APP")
                    await set_step(jid, "OPEN_APP")
                    if not job.continue_session_only:
                        password = await session.get(
                            CredentialSecret, account.password_secret_id
                        )
                        totp = await session.get(
                            CredentialSecret, account.totp_secret_id
                        )
                        if (
                            not password
                            or not totp
                            or password.user_id != account.user_id
                            or totp.user_id != account.user_id
                        ):
                            raise OnboardingError("SECRET_UNAVAILABLE")
                        login_performed = await phone.login(
                            decrypt(password.ciphertext),
                            decrypt(totp.ciphertext),
                            lambda step: set_step(jid, step),
                            **(
                                {"retry_totp": True}
                                if (job.retry_counts or {}).get("INVALID_TOTP")
                                else {}
                            ),
                            **(
                                {"resume_totp": True}
                                if any(
                                    event.get("step") == "LOGGING_IN"
                                    for event in (job.events or [])
                                )
                                else {}
                            ),
                        )
                    await set_step(jid, "POST_LOGIN")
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
                                "restarted",
                                "sessionValid",
                                "profileLoadOk",
                                "feedLoadOk",
                            )
                        )
                    ):
                        raise OnboardingError("SESSION_VALIDATION_FAILED")
                    error = None
    except OnboardingError as exc:
        error = exc.code
    except TimeoutError:
        error = "NETWORK_TIMEOUT"
    except VMOSCloudError as exc:
        error = (
            "NETWORK_TIMEOUT"
            if "вовремя" in str(exc) or "timeout" in str(exc).lower()
            else "APP_CRASH" if "не открылся" in str(exc) else "DEVICE_ERROR"
        )
    except asyncio.CancelledError:
        error = "WORKER_INTERRUPTED"
        raise
    except Exception:
        # No exception body or traceback from a credential-bearing transport.
        error = "DEVICE_ERROR"
    finally:
        async with SessionMaker() as session:
            job = await session.get(InstagramAuthJob, jid)
            account = await session.get(InstagramAccount, job.account_id)
            canonical = await session.get(Account, account.id)
            slot = await session.get(AppInstance, job.app_instance_id)
            lock = (
                await session.get(VmosTask, job.phone_lock_id)
                if job.phone_lock_id
                else None
            )
            now = datetime.now(UTC)
            if error:
                used = int((job.retry_counts or {}).get(error, 0))
                if used < RETRIES.get(error, 0):
                    job.retry_counts = {**(job.retry_counts or {}), error: used + 1}
                    job.status = "QUEUED"
                    job.next_retry_at = now + timedelta(
                        seconds=31 if error == "INVALID_TOTP" else 10
                    )
                    account.status = "ASSIGNED"
                    account.auth_status = "RETRY_WAIT"
                else:
                    job.status = (
                        "NEEDS_ATTENTION"
                        if error in HARD_STOPS
                        or error in GEO_ERRORS
                        or error.startswith(("SERVER_TIME", "DEVICE_TIME"))
                        else "FAILED"
                    )
                    account.status = (
                        "WAITING_FOR_GEO_RESOURCE"
                        if error in GEO_ERRORS
                        else job.status
                    )
                    account.auth_status = error
                    job.finished_at = now
                job.last_error_code = error
                job.last_error_message = error
                account.last_auth_error = error
                if lock:
                    lock.status = "failed"
                    lock.error_code = error
            else:
                job.status = "READY"
                job.step = "READY"
                job.finished_at = now
                job.events = [
                    *(job.events or []),
                    {"step": "READY", "at": now.isoformat()},
                ]
                account.status = "READY"
                account.auth_status = "SESSION_VALID"
                account.last_auth_error = None
                if login_performed:
                    account.last_login_at = now
                account.last_session_check_at = now
                slot.status = "ACTIVE"
                slot.last_opened_at = now
                canonical.vmos_manual_login_verified_at = now
                canonical.last_check = now
                canonical.status = AccountStatus.active
                if lock:
                    lock.status = "success"
                    lock.phase = "verified"
            if lock:
                lock.finished_at = now
            batch = await session.get(AccountImportBatch, account.batch_id)
            await refresh_batch(session, batch)
            await session.commit()


async def scan_pending_onboarding():
    async with SessionMaker() as session:
        waiting = list(
            await session.scalars(
                select(AccountImportBatch).where(
                    AccountImportBatch.platform == "instagram",
                    AccountImportBatch.status == "WAITING_RESOURCES"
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
                .where(AccountImportBatch.status == "ASSIGNING", AccountImportBatch.platform == "instagram")
                .limit(10)
            )
        )
        jobs = list(
            await session.scalars(
                select(InstagramAuthJob.id)
                .where(InstagramAuthJob.status == "QUEUED")
                .order_by(InstagramAuthJob.created_at)
                .limit(30)
            )
        )
    for bid in batches:
        await enqueue("instagram_placement", batch_id=str(bid))
    for jid in jobs:
        await enqueue("instagram_auth", job_id=str(jid))


async def recover_onboarding():
    async with SessionMaker() as session:
        for job in await session.scalars(
            select(InstagramAuthJob).where(InstagramAuthJob.status == "RUNNING")
        ):
            job.status = "NEEDS_ATTENTION"
            job.last_error_code = "WORKER_RESTARTED"
            job.finished_at = datetime.now(UTC)
            account = await session.get(InstagramAccount, job.account_id)
            account.status = "NEEDS_ATTENTION"
            account.auth_status = "WORKER_RESTARTED"
            if job.phone_lock_id and (
                lock := await session.get(VmosTask, job.phone_lock_id)
            ):
                lock.status = "failed"
                lock.finished_at = datetime.now(UTC)
        await session.commit()
