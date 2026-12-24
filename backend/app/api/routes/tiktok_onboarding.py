"""TikTok batch UI API. Responses contain configured flags, never credentials."""

import json
import asyncio
import re
from collections import Counter, defaultdict
from datetime import UTC, datetime
import uuid
import hashlib
import hmac
from typing import Literal
from fastapi import APIRouter, UploadFile, File, Form
from pydantic import SecretStr
from sqlalchemy import select, update
from app.api.deps import CurrentUser, SessionDep
from app.core.crypto import encrypt, decrypt
from app.core.config import settings
from app.core.errors import Invalid, Conflict, NotFound
from app.db.models import Account, User, Platform, PublishVia, AccountStatus, VmosTask
from app.db.onboarding_models import (
    AccountImportBatch,
    CredentialSecret,
    AppInstance,
    OnboardingDevice,
    OnboardingProxy,
    GeoProfile,
    AccountDeviceHistory,
    AccountProxyHistory,
    AccountGeoEvent,
)
from app.db.tiktok_onboarding_models import (
    TikTokOnboardingAccount as TTAccount,
    TikTokAuthJob,
    OnboardingMailbox,
    TikTokOtpRequest,
    TikTokAuthEvidence,
)
from app.schemas.common import CamelModel
from app.schemas.instagram_onboarding import (
    BatchAction,
    AccountAction,
    AccountGeoPatch,
    ManualAssignment,
    AppInstanceInput,
)
from app.services.tiktok_import import parse_accounts
from app.services.tiktok_onboarding import refresh_batch, create_auth_jobs, ACTIVE
from app.services.onboarding_geo import (
    place_accounts,
    fresh,
    geo_match,
    resource_snapshot,
    OnboardingError,
)
from app.services import tiktok_mail, vmos_tasks, vmos_tiktok
from app.services.tiktok_auth_phone import TikTokLoginPhone
from app.services import tiktok_inventory, tiktok_incidents
from app.services.app_instance_policy import TIKTOK_PACKAGES, original_instance
from app.api.routes import instagram_onboarding as shared

router = APIRouter(prefix="/tiktok-onboarding", tags=["tiktok-onboarding"])


async def owned(session, model, key, user_id):
    row = await session.get(model, shared.uid(key))
    if (
        not row
        or row.user_id != user_id
        or (model is AccountImportBatch and row.platform != "tiktok")
    ):
        raise NotFound()
    return row


async def account_out(session, account, context=None):
    result = shared.fields(
        account,
        "id username batch_id mailbox_id email email_provider mail_status last_mail_error mail_checked_at tags account_geo_country account_geo_region account_geo_city geo_policy allowed_countries onboarding_mode device_id app_instance_id proxy_id geo_profile_id status auth_status placement_error last_auth_error last_login_at last_session_check_at created_at updated_at",
    )
    result.update(
        passwordConfigured=bool(account.password_secret_id),
        emailPasswordConfigured=bool(account.mailbox_id),
        geoMatch=False,
    )
    if account.device_id:
        device = (
            context["devices"][account.device_id]
            if context
            else await session.get(OnboardingDevice, account.device_id)
        )
        slot = (
            context["slots"][account.app_instance_id]
            if context
            else await session.get(AppInstance, account.app_instance_id)
        )
        proxy = (
            context["proxies"][account.proxy_id]
            if context
            else await session.get(OnboardingProxy, account.proxy_id)
        )
        profile = (
            context["profiles"][account.geo_profile_id]
            if context
            else await session.get(GeoProfile, account.geo_profile_id)
        )
        result.update(
            deviceName=device.device_name,
            packageName=slot.package_name,
            cloneIndex=slot.clone_index,
            androidUserId=slot.android_user_id,
            appVersion=slot.app_version,
            proxy=shared.proxy_out(proxy),
            geoMatch=bool(fresh(proxy) and geo_match(account, profile, proxy) is None),
        )
    return result


def analytics(accounts, jobs, slots):
    latest = {}
    for job in jobs:
        if (
            job.account_id not in latest
            or job.created_at > latest[job.account_id].created_at
        ):
            latest[job.account_id] = job

    def report(rows):
        selected = [latest[a.id] for a in rows if a.id in latest]

        def rate(numerator, denominator):
            return round(100 * numerator / denominator, 2) if denominator else None

        password = sum(
            j.status == "READY" and j.auth_method in {"PASSWORD", "PASSWORD_EMAIL"} for j in selected
        )
        recovery = sum(
            j.status == "READY" and j.auth_method == "RECOVERY_EMAIL" for j in selected
        )
        automatic = sum(
            j.status == "READY"
            and not j.continue_session_only
            and j.auth_method in {"PASSWORD", "PASSWORD_EMAIL", "RECOVERY_EMAIL", "EXISTING_SESSION"}
            for j in selected
        )
        return {
            "total": len(rows),
            "passwordLogin": password,
            "recoveryEmail": recovery,
            "manual": sum(
                j.status == "READY" and j.auth_method == "MANUAL" for j in selected
            ),
            "failed": sum(j.status in {"FAILED", "NEEDS_ATTENTION"} for j in selected),
            "passwordLoginSuccessRate": rate(
                password, sum(j.password_submitted for j in selected)
            ),
            "recoverySuccessRate": rate(
                recovery, sum(j.recovery_started for j in selected)
            ),
            "emailOtpSuccessRate": rate(
                sum(j.status == "READY" and j.auth_method in {"PASSWORD_EMAIL", "RECOVERY_EMAIL"} for j in selected),
                sum(j.otp_cycles > 0 for j in selected)
            ),
            "overallAutoAuthRate": rate(automatic, len(rows)),
        }

    result = report(accounts)
    for name, key in [
        ("device", lambda a: str(a.device_id or "UNASSIGNED")),
        ("proxy", lambda a: str(a.proxy_id or "UNASSIGNED")),
        ("geo", lambda a: a.account_geo_country or "UNSPECIFIED"),
        ("emailProvider", lambda a: a.email_provider),
        (
            "appVersion",
            lambda a: (
                slots[a.app_instance_id].app_version
                if a.app_instance_id in slots
                else "UNKNOWN"
            ),
        ),
    ]:
        groups = defaultdict(list)
        for account in accounts:
            groups[key(account) or "UNKNOWN"].append(account)
        result["by" + name[0].upper() + name[1:]] = {
            k: report(v) for k, v in groups.items()
        }
    return result


async def batch_out(session, batch, detail=False):
    counts = await refresh_batch(session, batch)
    if batch.invalid_accounts:
        counts["INVALID_FORMAT"] = batch.invalid_accounts
    result = shared.fields(
        batch,
        "id platform file_name total_accounts valid_accounts invalid_accounts assigned_accounts ready_accounts failed_accounts needs_attention status created_at started_at finished_at",
    )
    result.update(statusCounts=dict(counts), errors=batch.errors_json or [])
    if detail:
        accounts = list(
            await session.scalars(
                select(TTAccount)
                .where(TTAccount.batch_id == batch.id)
                .order_by(TTAccount.created_at, TTAccount.username)
            )
        )
        jobs = list(
            await session.scalars(
                select(TikTokAuthJob)
                .join(TTAccount, TTAccount.id == TikTokAuthJob.account_id)
                .where(TTAccount.batch_id == batch.id)
            )
        )
        slots = {
            slot.id: slot
            for slot in await session.scalars(
                select(AppInstance).where(AppInstance.user_id == batch.user_id)
            )
        }
        devices, proxies, _, profiles, *_ = await resource_snapshot(
            session, batch.user_id
        )
        context = {
            "slots": slots,
            "devices": {d.id: d for d in devices},
            "proxies": {p.id: p for p in proxies},
            "profiles": profiles,
        }
        result.update(
            accounts=[await account_out(session, a, context) for a in accounts],
            geoCounts=dict(
                Counter(a.account_geo_country or "UNSPECIFIED" for a in accounts)
            ),
            providerCounts=dict(Counter(a.email_provider for a in accounts)),
            errorGroups=dict(
                Counter(
                    a.last_mail_error or a.last_auth_error or a.placement_error
                    for a in accounts
                    if a.last_mail_error or a.last_auth_error or a.placement_error
                )
            ),
            placementPreview=await place_accounts(
                session, batch.user_id, accounts, dry_run=True
            ),
            analytics=analytics(accounts, jobs, slots),
        )
    return result


@router.get("/batches")
async def batches(user: CurrentUser, session: SessionDep):
    rows = await session.scalars(
        select(AccountImportBatch)
        .where(
            AccountImportBatch.user_id == user.id,
            AccountImportBatch.platform == "tiktok",
        )
        .order_by(AccountImportBatch.created_at.desc())
        .limit(100)
    )
    result = [await batch_out(session, row) for row in rows]
    await session.commit()
    return result


@router.post("/imports/preview")
async def preview_import(user: CurrentUser, file: UploadFile = File(...), default_country: str = Form("")):
    try:
        if not (file.filename or "").lower().endswith((".txt", ".csv")):
            raise ValueError("TXT_OR_CSV_REQUIRED")
        records, errors, total = parse_accounts(await file.read(2 * 1024 * 1024 + 1), file.filename, default_country)
        return {"total": total, "valid": len(records), "invalid": len(errors), "errors": errors}
    except ValueError as exc:
        raise Invalid(str(exc), str(exc)) from None
    finally:
        await file.close()


@router.post("/imports", status_code=201)
async def import_accounts(
    user: CurrentUser,
    session: SessionDep,
    file: UploadFile = File(...),
    default_country: str = Form(""),
    onboarding_mode: str = Form("AUTO"),
):
    if onboarding_mode not in {"AUTO", "ASSISTED", "MANUAL"}:
        raise Invalid("Неверный режим входа")
    try:
        if not (file.filename or "").lower().endswith((".txt", ".csv")):
            raise ValueError("TXT_OR_CSV_REQUIRED")
        data = await file.read(2 * 1024 * 1024 + 1)
        records, errors, total = parse_accounts(data, file.filename, default_country)
        fingerprint = hmac.new(
            settings.secret_key.encode(), data, hashlib.sha256
        ).hexdigest()
    except ValueError as exc:
        raise Invalid(str(exc), str(exc)) from None
    finally:
        await file.close()
    await session.execute(select(User.id).where(User.id == user.id).with_for_update())
    prior_batch = await session.scalar(
        select(AccountImportBatch).where(
            AccountImportBatch.user_id == user.id,
            AccountImportBatch.platform == "tiktok",
            AccountImportBatch.options_json["importFingerprint"].as_string()
            == fingerprint,
        )
    )
    if prior_batch:
        result = await batch_out(session, prior_batch, True)
        result["importNotice"] = {
            "code": "ACCOUNTS_ALREADY_IMPORTED",
            "count": prior_batch.valid_accounts,
        }
        await session.commit()
        return result
    prior = list(
        await session.scalars(
            select(TTAccount).where(
                TTAccount.user_id == user.id,
                TTAccount.username.in_([r.username for r in records]),
            )
        )
    )
    by_name = {a.username: a for a in prior}
    if (
        records
        and not errors
        and len(by_name) == len(records)
        and len({a.batch_id for a in prior}) == 1
    ):
        batch = await session.get(AccountImportBatch, prior[0].batch_id)
        result = await batch_out(session, batch, True)
        result["importNotice"] = {
            "code": "ACCOUNTS_ALREADY_IMPORTED",
            "count": len(records),
        }
        await session.commit()
        return result
    existing_names = set(
        await session.scalars(
            select(Account.login).where(
                Account.user_id == user.id, Account.platform == Platform.tiktok
            )
        )
    )
    used_emails = set(
        await session.scalars(
            select(TTAccount.email).where(TTAccount.user_id == user.id)
        )
    )
    batch = AccountImportBatch(
        user_id=user.id,
        platform="tiktok",
        file_name=(file.filename or "accounts.txt")
        .replace("\\", "/")
        .split("/")[-1][:255],
        total_accounts=total,
        status="REVIEW",
        options_json={"importFingerprint": fingerprint},
    )
    session.add(batch)
    await session.flush()
    for row in records:
        if row.username in existing_names or row.email in used_emails:
            errors.append(
                {
                    "row": row.row,
                    "code": (
                        "ACCOUNT_ALREADY_EXISTS"
                        if row.username in existing_names
                        else "EMAIL_ALREADY_ASSIGNED"
                    ),
                    "status": "INVALID_FORMAT",
                }
            )
            continue
        password = CredentialSecret(
            user_id=user.id, kind="TIKTOK_PASSWORD", ciphertext=encrypt(row.password)
        )
        session.add(password)
        await session.flush()
        mailbox = await session.scalar(
            select(OnboardingMailbox).where(
                OnboardingMailbox.user_id == user.id,
                OnboardingMailbox.email == row.email,
            )
        )
        if mailbox is None:
            mail_password = CredentialSecret(
                user_id=user.id,
                kind="EMAIL_PASSWORD",
                ciphertext=encrypt(row.email_password),
            )
            session.add(mail_password)
            await session.flush()
            mailbox = OnboardingMailbox(
                user_id=user.id,
                email=row.email,
                provider=row.provider,
                password_secret_id=mail_password.id,
            )
            session.add(mailbox)
            await session.flush()
        if settings.mail_worker_enabled:
            from app.services.mail_worker import enqueue_check

            await enqueue_check(session, mailbox)
        canonical = Account(
            user_id=user.id,
            platform=Platform.tiktok,
            login=row.username,
            password_encrypted=password.ciphertext,
            mailbox_email=row.email,
            publish_via=PublishVia.vmos,
            status=AccountStatus.paused,
            group_tag="TikTok onboarding",
            classification_json={"geoCountry": row.geo_country},
        )
        session.add_all([mailbox, canonical])
        await session.flush()
        session.add(
            TTAccount(
                id=canonical.id,
                user_id=user.id,
                batch_id=batch.id,
                username=row.username,
                email=row.email,
                email_provider=row.provider,
                password_secret_id=password.id,
                mailbox_id=mailbox.id,
                account_geo_country=row.geo_country,
                account_geo_region=row.geo_region,
                tags=row.tags,
                status="VALIDATED",
                onboarding_mode=onboarding_mode,
            )
        )
        existing_names.add(row.username)
        used_emails.add(row.email)
        batch.valid_accounts += 1
    batch.invalid_accounts = total - batch.valid_accounts
    batch.errors_json = list(errors)
    await session.commit()
    result = await batch_out(session, batch, True)
    await session.commit()
    return result


@router.get("/batches/{batch_id}")
async def batch_detail(batch_id: str, user: CurrentUser, session: SessionDep):
    result = await batch_out(
        session, await owned(session, AccountImportBatch, batch_id, user.id), True
    )
    await session.commit()
    return result


@router.post("/batches/{batch_id}/actions")
async def batch_action(
    batch_id: str, payload: BatchAction, user: CurrentUser, session: SessionDep
):
    batch = await owned(session, AccountImportBatch, batch_id, user.id)
    if payload.placement_mode == "MANUAL":
        if payload.action == "assign":
            raise Invalid("Выберите устройство, клон и прокси для каждого аккаунта")
        accounts = list(
            await session.scalars(
                select(TTAccount).where(
                    TTAccount.batch_id == batch.id, TTAccount.device_id.is_not(None)
                )
            )
        )
        await create_auth_jobs(session, accounts)
        batch.status = "RUNNING"
    else:
        batch.options_json = {
            **(batch.options_json or {}),
            "placementMode": payload.placement_mode,
            "autoStart": payload.action == "start",
        }
        batch.status = "ASSIGNING"
    batch.started_at = batch.started_at or datetime.now(UTC)
    batch.finished_at = None
    await session.commit()
    return await batch_out(session, batch)


@router.get("/resources")
async def resources(user: CurrentUser, session: SessionDep):
    return {**await shared.resources(user, session, platform="tiktok"),
            "authIncident": tiktok_incidents.public(await tiktok_incidents.current(session, user.id))}


@router.post("/incidents/resume")
async def resume_incident(user: CurrentUser, session: SessionDep):
    await tiktok_incidents.resume(session, user.id)
    for row in await session.scalars(select(TTAccount).where(
        TTAccount.user_id == user.id, TTAccount.status == "PLATFORM_INCIDENT_SUSPECTED",
    )):
        row.status = row.auth_status = "ASSIGNED"
    await session.commit()
    return await resources(user, session)

@router.post("/devices/{device_id}/inventory")
async def inventory(device_id: str, user: CurrentUser, session: SessionDep):
    device = await owned(session, OnboardingDevice, device_id, user.id)
    try:
        async with asyncio.timeout(240):
            async with vmos_tiktok.client() as vmos:
                result = await tiktok_inventory.scan(session, device, vmos)
    except TimeoutError:
        raise OnboardingError("APP_INVENTORY_UNAVAILABLE") from None
    await session.commit()
    return {**result, "resources": await shared.resources(user, session, platform="tiktok")}


class InstanceRolePatch(CamelModel):
    role: Literal["CONTROL", "PRODUCTION", "TEST", "RECOVERY", "SPARE"]
    adopt: bool = False


@router.patch("/app-instances/{instance_id}")
async def instance_role(instance_id: str, payload: InstanceRolePatch,
                        user: CurrentUser, session: SessionDep):
    slot = await owned(session, AppInstance, instance_id, user.id)
    if slot.platform != "tiktok":
        raise NotFound()
    device = await owned(session, OnboardingDevice, str(slot.device_id), user.id)
    await tiktok_inventory.lock_device(session, device)
    await session.refresh(slot, with_for_update=True)
    if slot.assigned_account_id:
        raise Conflict("Роль назначенной копии менять нельзя", "APP_INSTANCE_ASSIGNED")
    if original_instance(slot) and payload.role == "PRODUCTION":
        raise Conflict("Оригинальный TikTok зарезервирован", "ORIGINAL_INSTANCE_RESERVED")
    if slot.status == "DISCOVERED_UNMANAGED":
        if not payload.adopt:
            raise Conflict("Подтвердите принятие копии в управление", "APP_INSTANCE_UNMANAGED")
        slot.status = "DISABLED"
        await tiktok_inventory.adopt_legacy_binding(session, slot, device)
    slot.role = payload.role
    if original_instance(slot):
        slot.instance_type = "ORIGINAL"
    await session.commit()
    return await shared.resources(user, session, platform="tiktok")


@router.post("/app-instances/{instance_id}/open")
async def open_instance(instance_id: str, user: CurrentUser, session: SessionDep):
    slot = await owned(session, AppInstance, instance_id, user.id)
    if slot.platform != "tiktok" or not slot.assigned_account_id:
        raise Conflict("К копии ещё не привязан аккаунт", "APP_INSTANCE_UNASSIGNED")
    account = await owned(session, Account, str(slot.assigned_account_id), user.id)
    device = await owned(session, OnboardingDevice, str(slot.device_id), user.id)
    if account.platform != Platform.tiktok or account.vmos_pad_code != device.provider_ref or (
        account.vmos_android_user_id or 0
    ) != slot.android_user_id or (
        account.vmos_app_package is not None and account.vmos_app_package != slot.package_name
    ):
        raise Conflict("Привязка копии изменилась", "BINDING_CHANGED")
    lock = VmosTask(id=vmos_tasks.direct_task_id(), account_id=account.id,
                    pad_code=device.provider_ref, operation="instance_open",
                    phase="opening_instance", status="processing")
    await vmos_tasks.reserve_phone(session, lock)
    success = False
    try:
        async with vmos_tiktok.client() as vmos:
            await TikTokLoginPhone(vmos, device.provider_ref, account.login,
                android_user_id=slot.android_user_id, package_name=slot.package_name)._open_app()
        success = True
    finally:
        lock.status = "success" if success else "failed"
        lock.finished_at = datetime.now(UTC)
        lock.phase = "instance_opened" if success else None
        # Opening the app alone is not identity/session proof.
        await session.commit()
    return {"path": f"/devices/vmos/{account.id}/live"}


@router.post("/devices/{device_id}/app-instances", status_code=201)
async def add_instance(
    device_id: str, payload: AppInstanceInput, user: CurrentUser, session: SessionDep
):
    device = await owned(session, OnboardingDevice, device_id, user.id)
    await tiktok_inventory.lock_device(session, device)
    if await session.scalar(
        select(AppInstance.id).where(
            AppInstance.device_id == device.id,
            AppInstance.package_name == payload.package_name,
            AppInstance.android_user_id == payload.android_user_id,
        )
    ):
        raise Conflict("Этот клон уже зарегистрирован", "APP_INSTANCE_EXISTS")
    async with vmos_tiktok.client() as vmos:
        raw = await vmos.phone_command(
            device.provider_ref,
            f"pm list packages --user {payload.android_user_id} {payload.package_name}",
        )
        if "package:" + payload.package_name not in raw.splitlines():
            raise Invalid("TikTok не установлен в этой копии", "APP_INSTANCE_ERROR")
        version = await vmos.phone_command(
            device.provider_ref,
            f"dumpsys package {payload.package_name} | grep -m 1 versionName",
        )
    # New registrations need explicit verification of emptiness, never assume it.
    slot = AppInstance(
        user_id=user.id,
        device_id=device.id,
        platform="tiktok",
        status="DISABLED",
        instance_type="ORIGINAL" if payload.android_user_id == 0 and payload.package_name in TIKTOK_PACKAGES else "CLONE",
        role="CONTROL" if payload.android_user_id == 0 and payload.package_name in TIKTOK_PACKAGES else "PRODUCTION",
        launch_status="INSTALLED", last_seen_at=datetime.now(UTC),
        app_version=(
            re.search(r"versionName=(\S+)", version)[1][:80]
            if re.search(r"versionName=(\S+)", version)
            else None
        ),
        **payload.model_dump(),
    )
    session.add(slot)
    await session.commit()
    return shared.fields(
        slot, "id package_name android_user_id clone_index status assigned_account_id"
    )


@router.post("/app-instances/{instance_id}/verify-free")
async def verify_free(instance_id: str, user: CurrentUser, session: SessionDep):
    slot = await owned(session, AppInstance, instance_id, user.id)
    if slot.platform != "tiktok" or slot.assigned_account_id:
        raise Conflict("Клон недоступен", "APP_INSTANCE_ASSIGNED")
    if slot.status == "DISCOVERED_UNMANAGED":
        raise Conflict("Сначала примите копию в управление", "APP_INSTANCE_UNMANAGED")
    if original_instance(slot):
        raise Conflict("Оригинальный TikTok зарезервирован", "ORIGINAL_INSTANCE_RESERVED")
    device = await owned(session, OnboardingDevice, str(slot.device_id), user.id)
    await tiktok_inventory.lock_device(session, device)
    await session.refresh(slot, with_for_update=True)
    if slot.assigned_account_id:
        raise Conflict("Клон уже назначен", "APP_INSTANCE_ASSIGNED")
    anchor = await session.scalar(
        select(TTAccount).where(TTAccount.user_id == user.id).limit(1)
    )
    if not anchor:
        raise Invalid("Сначала импортируйте аккаунты")
    lock = VmosTask(
        id=vmos_tasks.direct_task_id(),
        account_id=anchor.id,
        pad_code=device.provider_ref,
        operation="tiktok_onboarding",
        status="processing",
    )
    previous_status = slot.status
    slot.status = "RESERVED"
    await vmos_tasks.reserve_phone(session, lock)
    success = False
    try:
        async with vmos_tiktok.client() as vmos:
            phone = TikTokLoginPhone(
                vmos,
                device.provider_ref,
                "nerra_empty",
                android_user_id=slot.android_user_id,
                package_name=slot.package_name,
            )
            if await phone.existing_session():
                raise OnboardingError("APP_INSTANCE_NOT_EMPTY")
        slot.status = "FREE_CLEAN"
        slot.session_status = "NOT_LOGGED_IN"
        slot.launch_status = "INSTALLED"
        slot.last_seen_at = datetime.now(UTC)
        success = True
    finally:
        if not success and slot.status == "RESERVED":
            slot.status = previous_status
        lock.status = "success" if success else "failed"
        lock.finished_at = datetime.now(UTC)
        await session.commit()
    return shared.fields(slot, "id package_name android_user_id clone_index status")


@router.post("/app-instances/{instance_id}/release")
async def release_instance(instance_id: str, user: CurrentUser, session: SessionDep):
    slot = await owned(session, AppInstance, instance_id, user.id)
    device = await owned(session, OnboardingDevice, str(slot.device_id), user.id)
    from app.services.app_instance_release import release_after_logout
    await release_after_logout(session, slot, device)
    return await shared.resources(user, session, platform="tiktok")


@router.get("/accounts/{account_id}")
async def account_detail(account_id: str, user: CurrentUser, session: SessionDep):
    account = await owned(session, TTAccount, account_id, user.id)
    jobs = list(
        await session.scalars(
            select(TikTokAuthJob)
            .where(TikTokAuthJob.account_id == account.id)
            .order_by(TikTokAuthJob.created_at.desc())
            .limit(30)
        )
    )
    job_ids = [j.id for j in jobs]
    return {
        **await account_out(session, account),
        "authJobs": [
            shared.fields(
                j,
                "id status step attempt auth_method password_submitted recovery_started otp_cycles events started_at finished_at last_error_code",
            )
            for j in jobs
        ],
        "otpRequests": [
            shared.fields(
                r,
                "id job_id cycle requested_at status received_at submitted_at last_error",
            )
            for r in await session.scalars(
                select(TikTokOtpRequest)
                .where(TikTokOtpRequest.account_id == account.id)
                .order_by(TikTokOtpRequest.requested_at.desc())
                .limit(30)
            )
        ],
        "evidence": [
            shared.fields(
                e, "id job_id step error_code app_version created_at expires_at"
            )
            for e in await session.scalars(
                select(TikTokAuthEvidence).where(
                    TikTokAuthEvidence.job_id.in_(job_ids),
                    TikTokAuthEvidence.expires_at > datetime.now(UTC),
                )
            )
        ],
        "deviceHistory": [
            shared.fields(
                h, "device_id app_instance_id assigned_at unassigned_at reason"
            )
            for h in await session.scalars(
                select(AccountDeviceHistory).where(
                    AccountDeviceHistory.account_id == account.id
                )
            )
        ],
        "proxyHistory": [
            shared.fields(h, "proxy_id real_ip country region started_at ended_at")
            for h in await session.scalars(
                select(AccountProxyHistory).where(
                    AccountProxyHistory.account_id == account.id
                )
            )
        ],
    }


@router.get("/evidence/{evidence_id}")
async def evidence(evidence_id: str, user: CurrentUser, session: SessionDep):
    row = await owned(session, TikTokAuthEvidence, evidence_id, user.id)
    if row.expires_at <= datetime.now(UTC).replace(tzinfo=row.expires_at.tzinfo):
        raise NotFound()
    return json.loads(decrypt(row.ciphertext))


@router.post("/accounts/{account_id}/mail-check")
async def mail_check(account_id: str, user: CurrentUser, session: SessionDep):
    account = await owned(session, TTAccount, account_id, user.id)
    try:
        await tiktok_mail.validate(session, account)
    except OnboardingError:
        pass
    return await account_out(session, account)


@router.post("/accounts/{account_id}/open-device")
async def open_device(account_id: str, user: CurrentUser, session: SessionDep):
    account = await owned(session, TTAccount, account_id, user.id)
    if not account.app_instance_id:
        raise Conflict("Сначала назначьте клон", "PLACEMENT_REQUIRED")
    slot = await owned(session, AppInstance, str(account.app_instance_id), user.id)
    device = await owned(session, OnboardingDevice, str(account.device_id), user.id)
    lock = VmosTask(
        id=vmos_tasks.direct_task_id(),
        account_id=account.id,
        pad_code=device.provider_ref,
        operation="tiktok_onboarding",
        status="processing",
    )
    await vmos_tasks.reserve_phone(session, lock)
    success = False
    try:
        async with vmos_tiktok.client() as vmos:
            await TikTokLoginPhone(
                vmos,
                device.provider_ref,
                account.username,
                android_user_id=slot.android_user_id,
                package_name=slot.package_name,
            )._open_app()
        success = True
    finally:
        lock.status = "success" if success else "failed"
        lock.finished_at = datetime.now(UTC)
        await session.commit()
    return {"path": f"/devices/vmos/{account.id}/live"}


@router.post("/accounts/{account_id}/assign")
async def manual_assign(
    account_id: str, payload: ManualAssignment, user: CurrentUser, session: SessionDep
):
    row = await owned(session, TTAccount, account_id, user.id)
    if row.device_id:
        raise Conflict("Сначала снимите привязку")
    result = await place_accounts(
        session, user.id, [row], "MANUAL", manual=payload.model_dump(by_alias=True)
    )
    await session.commit()
    return result[0]


@router.patch("/accounts/{account_id}/geo")
async def geo(
    account_id: str, payload: AccountGeoPatch, user: CurrentUser, session: SessionDep
):
    row = await owned(session, TTAccount, account_id, user.id)
    if row.device_id:
        raise Conflict("Сначала снимите привязку")
    if (
        payload.geo_policy == "FLEXIBLE"
        and not payload.allowed_countries
        or payload.geo_policy == "STRICT"
        and (not payload.country or not payload.region)
    ):
        raise Invalid("Для выбранной политики укажите GEO")
    for target, source in [
        ("account_geo_country", "country"),
        ("account_geo_region", "region"),
        ("account_geo_city", "city"),
        ("geo_policy", "geo_policy"),
        ("allowed_countries", "allowed_countries"),
        ("onboarding_mode", "onboarding_mode"),
    ]:
        setattr(row, target, getattr(payload, source))
    row.status = "VALIDATED"
    row.placement_error = None
    await session.commit()
    return await account_out(session, row)


class CredentialPatch(CamelModel):
    password: SecretStr | None = None
    email_password: SecretStr | None = None


@router.patch("/accounts/{account_id}/credentials")
async def credentials(
    account_id: str, payload: CredentialPatch, user: CurrentUser, session: SessionDep
):
    row = await owned(session, TTAccount, account_id, user.id)
    if await session.scalar(
        select(TikTokAuthJob.id).where(
            TikTokAuthJob.account_id == row.id, TikTokAuthJob.status.in_(ACTIVE)
        )
    ):
        raise Conflict("Вход уже выполняется")
    mailbox = await session.get(OnboardingMailbox, row.mailbox_id)
    await session.refresh(mailbox, with_for_update=True)
    for field, secret_id in [
        ("password", row.password_secret_id),
        ("email_password", mailbox.password_secret_id),
    ]:
        value = getattr(payload, field)
        if value is None:
            continue
        value = value.get_secret_value()
        if not value or len(value) > 512 or any(c in value for c in "\r\n\x00"):
            raise Invalid("Некорректный пароль", "INVALID_PASSWORD")
        secret = await session.get(CredentialSecret, secret_id)
        secret.ciphertext = encrypt(value)
        if field == "password":
            (await session.get(Account, row.id)).password_encrypted = secret.ciphertext
        else:
            row.mail_status = "UNCHECKED"
            row.last_mail_error = None
            from app.services.mail_worker import invalidate_session, enqueue_check

            await invalidate_session(session, mailbox)
            if settings.mail_worker_enabled:
                await enqueue_check(session, mailbox, force=True)
    await session.commit()
    return await account_out(session, row)


@router.post("/accounts/{account_id}/actions")
async def action(
    account_id: str, payload: AccountAction, user: CurrentUser, session: SessionDep
):
    row = await owned(session, TTAccount, account_id, user.id)
    await session.execute(
        select(TTAccount.id).where(TTAccount.id == row.id).with_for_update()
    )
    if await session.scalar(
        select(TikTokAuthJob.id).where(
            TikTokAuthJob.account_id == row.id, TikTokAuthJob.status.in_(ACTIVE)
        )
    ):
        raise Conflict("Вход уже выполняется", "AUTH_IN_PROGRESS")
    canonical = await session.get(Account, row.id)
    if payload.action == "disable":
        row.status = "DISABLED"
        canonical.status = AccountStatus.paused
    elif payload.action == "unassign":
        if row.status == "READY" and not payload.confirm_move:
            raise Conflict("Подтвердите перенос аккаунта", "CONFIRM_ACCOUNT_MOVE")
        if row.app_instance_id:
            slot = await session.get(AppInstance, row.app_instance_id)
            slot.status = "DISABLED"
            slot.assigned_account_id = None
            slot.proxy_id = None
        now = datetime.now(UTC)
        await session.execute(
            update(AccountDeviceHistory)
            .where(
                AccountDeviceHistory.account_id == row.id,
                AccountDeviceHistory.unassigned_at.is_(None),
            )
            .values(unassigned_at=now, reason=payload.reason)
        )
        await session.execute(
            update(AccountProxyHistory)
            .where(
                AccountProxyHistory.account_id == row.id,
                AccountProxyHistory.ended_at.is_(None),
            )
            .values(ended_at=now)
        )
        row.device_id = row.app_instance_id = row.proxy_id = row.geo_profile_id = None
        row.status = "WAITING_PLACEMENT"
        canonical.vmos_pad_code = canonical.vmos_android_user_id = (
            canonical.vmos_app_package
        ) = canonical.vmos_manual_login_verified_at = None
        canonical.status = AccountStatus.paused
    else:
        if not row.device_id:
            raise Conflict(
                "Сначала назначьте совместимые ресурсы", "PLACEMENT_REQUIRED"
            )
        await create_auth_jobs(
            session, [row], continue_session_only=payload.action == "continue"
        )
    await session.commit()
    return await account_out(session, row)


# GEO/device/proxy resources and their locks are shared by both platforms.
for path, endpoint, methods in [
    ("/proxies/sync-existing", shared.sync_existing_proxies, ["POST"]),
    ("/geo-profiles", shared.add_profile, ["POST"]),
    ("/proxies", shared.add_proxy, ["POST"]),
    ("/proxies/{proxy_id}/check", shared.inspect_proxy, ["POST"]),
    ("/devices/sync", shared.sync_devices, ["POST"]),
    ("/devices/{device_id}", shared.configure_device, ["PATCH"]),
    ("/devices/{device_id}/check", shared.inspect_device, ["POST"]),
]:
    router.add_api_route(path, endpoint, methods=methods)
