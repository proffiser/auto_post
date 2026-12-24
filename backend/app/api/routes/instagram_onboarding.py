"""Owned-resource API. Outbound objects use explicit, secret-free allowlists."""

import uuid, re
from collections import Counter
from datetime import UTC, datetime
from urllib.parse import urlsplit, unquote
from fastapi import APIRouter, UploadFile, File, Form
from sqlalchemy import select, func, update
from app.api.deps import CurrentUser, SessionDep
from app.core.crypto import encrypt
from app.core.errors import Invalid, NotFound, Conflict
from app.db.models import Account, Platform, PublishVia, AccountStatus, User
from app.db.onboarding_models import (
    CredentialSecret,
    GeoProfile,
    OnboardingProxy,
    OnboardingDevice,
    AppInstance,
    AccountImportBatch,
    InstagramAccount,
    InstagramAuthJob,
    AccountDeviceHistory,
    AccountProxyHistory,
    AccountGeoEvent,
)
from app.schemas.instagram_onboarding import (
    GeoProfileInput,
    ProxyInput,
    DevicePatch,
    AppInstanceInput,
    BatchAction,
    AccountAction,
    ManualAssignment,
    AccountGeoPatch,
    CredentialPatch,
)
from app.services.instagram_import import parse_accounts, clean_totp, country
from app.services.onboarding_proxy_pool import sync_account_proxies
from app.services.onboarding_geo import (
    OnboardingError,
    place_accounts,
    resource_snapshot,
    geo_match,
    fresh,
    proxy_url,
    check_proxy,
)
from app.services.instagram_onboarding import (
    refresh_batch,
    refresh_device,
    create_auth_jobs,
    ACTIVE,
)
from app.services import vmos_tiktok, proxies
from app.services.app_instance_policy import free_instance

router = APIRouter(prefix="/instagram-onboarding", tags=["instagram-onboarding"])


def uid(value):
    try:
        return uuid.UUID(value)
    except (ValueError, TypeError):
        raise NotFound() from None


async def owned(session, model, key, user_id):
    row = await session.get(model, uid(key))
    if not row or row.user_id != user_id:
        raise NotFound()
    if model is AccountImportBatch and row.platform != "instagram":
        raise NotFound()
    return row


def fields(row, names):
    from pydantic.alias_generators import to_camel

    return {to_camel(n): getattr(row, n) for n in names.split()}


def proxy_out(row, used=0):
    return {
        **fields(
            row,
            "id name host port proxy_type provider declared_country declared_region declared_city real_ip real_country real_region real_city asn isp status last_checked_at latency_ms sharing_policy",
        ),
        "usernameConfigured": bool(row.username_secret_id),
        "passwordConfigured": bool(row.password_secret_id),
        "sharedAccounts": used,
    }


async def account_out(session, row, context=None):
    result = fields(
        row,
        "id username batch_id email tags account_geo_country account_geo_region account_geo_city geo_policy allowed_countries onboarding_mode device_id app_instance_id proxy_id geo_profile_id status auth_status placement_error last_auth_error last_login_at last_session_check_at created_at updated_at",
    )
    result.update(
        passwordConfigured=bool(row.password_secret_id),
        totpConfigured=bool(row.totp_secret_id),
        geoMatch=False,
    )
    if row.device_id:
        device = (
            context["devices"].get(row.device_id)
            if context
            else await session.get(OnboardingDevice, row.device_id)
        )
        slot = (
            context["slots"].get(row.app_instance_id)
            if context
            else await session.get(AppInstance, row.app_instance_id)
        )
        proxy = (
            context["proxies"].get(row.proxy_id)
            if context
            else await session.get(OnboardingProxy, row.proxy_id)
        )
        profile = (
            context["profiles"].get(row.geo_profile_id)
            if context
            else await session.get(GeoProfile, row.geo_profile_id)
        )
        if device and slot and proxy:
            result.update(
                deviceName=device.device_name,
                packageName=slot.package_name,
                cloneIndex=slot.clone_index,
                proxy=proxy_out(proxy, context["used"][proxy.id] if context else 0),
                geoMatch=bool(fresh(proxy) and geo_match(row, profile, proxy) is None),
            )
    return result


async def batch_out(session, batch, detail=False):
    counts = await refresh_batch(session, batch)
    result = fields(
        batch,
        "id platform file_name total_accounts valid_accounts invalid_accounts assigned_accounts ready_accounts failed_accounts needs_attention status created_at started_at finished_at",
    )
    errors = batch.errors_json or []
    # Older duplicate-only imports mutated an already-flushed JSON list in place,
    # losing their explanations. Do not invent physical line numbers for them.
    if (
        not errors
        and batch.total_accounts
        and batch.valid_accounts == 0
        and batch.invalid_accounts == batch.total_accounts
    ):
        errors = [
            {"code": "ACCOUNT_ALREADY_EXISTS"} for _ in range(batch.invalid_accounts)
        ]
    result.update(statusCounts=dict(counts), errors=errors)
    if detail:
        accounts = list(
            await session.scalars(
                select(InstagramAccount)
                .where(InstagramAccount.batch_id == batch.id)
                .order_by(InstagramAccount.created_at, InstagramAccount.id)
            )
        )
        devices, proxies, slots, profiles, _, used, _ = await resource_snapshot(
            session, batch.user_id
        )
        context = {
            "devices": {d.id: d for d in devices},
            "proxies": {p.id: p for p in proxies},
            "slots": {s.id: s for s in slots},
            "profiles": profiles,
            "used": used,
        }
        result["accounts"] = [await account_out(session, a, context) for a in accounts]
        result["geoCounts"] = dict(
            Counter(a.account_geo_country or "UNSPECIFIED" for a in accounts)
        )
        result["errorGroups"] = dict(
            Counter(
                a.last_auth_error or a.placement_error
                for a in accounts
                if a.last_auth_error or a.placement_error
            )
        )
        result["placementPreview"] = await place_accounts(
            session, batch.user_id, accounts, dry_run=True
        )
    return result


@router.get("/batches")
async def batches(user: CurrentUser, session: SessionDep):
    rows = list(
        await session.scalars(
            select(AccountImportBatch)
            .where(AccountImportBatch.user_id == user.id, AccountImportBatch.platform == "instagram")
            .order_by(AccountImportBatch.created_at.desc())
            .limit(100)
        )
    )
    result = [await batch_out(session, b) for b in rows]
    await session.commit()
    return result


async def read_import(file, default_country):
    try:
        if not (file.filename or "").lower().endswith((".txt", ".csv")):
            raise ValueError("TXT_OR_CSV_REQUIRED")
        return parse_accounts(
            await file.read(2 * 1024 * 1024 + 1), file.filename, default_country
        )
    except ValueError as exc:
        raise Invalid(str(exc), str(exc)) from None
    finally:
        await file.close()  # removes the multipart temporary file too


@router.post("/imports/preview")
async def preview_import(
    user: CurrentUser,
    file: UploadFile = File(...),
    default_country: str = Form(""),
):
    records, errors, total = await read_import(file, default_country)
    return {"total": total, "valid": len(records), "invalid": len(errors), "errors": errors}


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
    records, errors, total = await read_import(file, default_country)
    await session.execute(select(User.id).where(User.id == user.id).with_for_update())
    existing = set(
        await session.scalars(
            select(func.lower(Account.login)).where(
                Account.user_id == user.id, Account.platform == Platform.instagram
            )
        )
    )
    if records and not errors and all(row.username in existing for row in records):
        prior = list(
            await session.execute(
                select(InstagramAccount.username, InstagramAccount.batch_id).where(
                    InstagramAccount.user_id == user.id,
                    InstagramAccount.username.in_([row.username for row in records]),
                )
            )
        )
        batch_ids = {row.batch_id for row in prior}
        if len(prior) == len(records) and len(batch_ids) == 1:
            previous = await session.get(AccountImportBatch, next(iter(batch_ids)))
            result = await batch_out(session, previous, True)
            result["importNotice"] = {
                "code": "ACCOUNTS_ALREADY_IMPORTED",
                "count": len(records),
            }
            await session.commit()
            return result
    batch = AccountImportBatch(
        user_id=user.id,
        file_name=(file.filename or "accounts.txt")
        .replace("\\", "/")
        .split("/")[-1][:255],
        total_accounts=total,
        errors_json=list(errors),
    )
    session.add(batch)
    await session.flush()
    valid = 0
    for row in records:
        if row.username in existing:
            errors.append({"row": row.row, "code": "ACCOUNT_ALREADY_EXISTS"})
            continue
        password = CredentialSecret(
            user_id=user.id, kind="INSTAGRAM_PASSWORD", ciphertext=encrypt(row.password)
        )
        totp = CredentialSecret(
            user_id=user.id, kind="TOTP", ciphertext=encrypt(row.totp_secret)
        )
        session.add_all([password, totp])
        await session.flush()
        canonical = Account(
            user_id=user.id,
            platform=Platform.instagram,
            login=row.username,
            password_encrypted=password.ciphertext,
            totp_secret_encrypted=totp.ciphertext,
            mailbox_email=row.email,
            publish_via=PublishVia.vmos,
            status=AccountStatus.paused,
            classification_json={"geoCountry": row.geo_country},
            group_tag="Instagram onboarding",
        )
        session.add(canonical)
        await session.flush()
        session.add(
            InstagramAccount(
                id=canonical.id,
                user_id=user.id,
                batch_id=batch.id,
                username=row.username,
                password_secret_id=password.id,
                totp_secret_id=totp.id,
                email=row.email,
                tags=row.tags,
                account_geo_country=row.geo_country,
                account_geo_region=row.geo_region,
                account_geo_city=row.geo_city,
                status="VALIDATED",
                onboarding_mode=onboarding_mode,
            )
        )
        valid += 1
        existing.add(row.username)
    batch.valid_accounts = valid
    batch.invalid_accounts = total - valid
    batch.errors_json = list(errors)
    await session.commit()
    result = await batch_out(session, batch, True)
    await session.commit()
    return result


@router.get("/batches/{batch_id}")
async def batch_detail(batch_id: str, user: CurrentUser, session: SessionDep):
    batch = await owned(session, AccountImportBatch, batch_id, user.id)
    result = await batch_out(session, batch, True)
    await session.commit()
    return result


@router.post("/batches/{batch_id}/actions")
async def batch_action(
    batch_id: str, payload: BatchAction, user: CurrentUser, session: SessionDep
):
    batch = await owned(session, AccountImportBatch, batch_id, user.id)
    if payload.placement_mode == "MANUAL":
        if payload.action == "assign":
            raise Invalid(
                "Для ручного режима выберите устройство, клон и прокси в строке аккаунта"
            )
        accounts = list(
            await session.scalars(
                select(InstagramAccount).where(
                    InstagramAccount.batch_id == batch.id,
                    InstagramAccount.status == "ASSIGNED",
                )
            )
        )
        await create_auth_jobs(session, accounts)
        batch.status = "RUNNING"
    else:
        if batch.status == "ASSIGNING":
            return await batch_out(session, batch)
        batch.options_json = {
            "placementMode": payload.placement_mode,
            "autoStart": payload.action == "start",
        }
        batch.status = "ASSIGNING"
    batch.started_at = batch.started_at or datetime.now(UTC)
    batch.finished_at = None
    await session.commit()
    return await batch_out(session, batch)


@router.get("/resources")
async def resources(user: CurrentUser, session: SessionDep, platform: str = "instagram"):
    devices, proxy_rows, slots, profiles, counts, used, _ = await resource_snapshot(
        session, user.id
    )
    ip_counts = Counter()
    for proxy in proxy_rows:
        if proxy.real_ip:
            ip_counts[proxy.real_ip] += used[proxy.id]
    assigned = (
        list(
            await session.scalars(
                select(Account).where(
                    Account.user_id == user.id,
                    Account.vmos_pad_code.in_([d.provider_ref for d in devices]),
                )
            )
        )
        if devices
        else []
    )
    return {
        "proxyCountries": [
            {"country": code, "proxyCount": count}
            for code, count in sorted(
                Counter(p.real_country for p in proxy_rows if fresh(p)).items()
            )
        ],
        "geoProfiles": [
            fields(p, "id name country region city timezone locale gps_lat gps_lon")
            for p in profiles.values()
        ],
        "proxies": [
            proxy_out(p, ip_counts[p.real_ip] if p.real_ip else used[p.id])
            for p in proxy_rows
        ],
        "devices": [
            {
                **fields(
                    d,
                    "id provider provider_ref device_name device_type device_model android_version status health_status geo_profile_id proxy_id proxy_scope account_capacity last_seen_at observed_environment",
                ),
                "currentAccountCount": counts[d.provider_ref],
                "freeClones": sum(
                    s.device_id == d.id
                    and s.platform == platform
                    and free_instance(s)
                    for s in slots
                ),
                "assignedAccounts": [
                    {"id": a.id, "username": a.login, "platform": a.platform.value,
                     "androidUserId": a.vmos_android_user_id, "packageName": a.vmos_app_package,
                     "status": a.status.value, "loginVerified": bool(a.vmos_manual_login_verified_at)}
                    for a in assigned
                    if a.vmos_pad_code == d.provider_ref
                ],
                "appInstances": [
                    fields(
                        s,
                        "id package_name android_user_id clone_index status assigned_account_id proxy_id app_version last_opened_at instance_type role app_label session_status launch_status last_seen_at",
                    )
                    for s in slots
                    if s.device_id == d.id and s.platform == platform
                ],
            }
            for d in devices
        ],
    }


@router.post("/geo-profiles", status_code=201)
async def add_profile(payload: GeoProfileInput, user: CurrentUser, session: SessionDep):
    row = GeoProfile(user_id=user.id, **payload.model_dump())
    session.add(row)
    await session.commit()
    return fields(row, "id name country region city timezone locale gps_lat gps_lon")


@router.post("/proxies/sync-existing")
async def sync_existing_proxies(
    user: CurrentUser, session: SessionDep, force: bool = False
):
    await sync_account_proxies(session, user.id, force)
    await session.commit()
    return await resources(user, session)


@router.post("/proxies", status_code=201)
async def add_proxy(payload: ProxyInput, user: CurrentUser, session: SessionDep):
    await session.execute(select(User.id).where(User.id == user.id).with_for_update())
    try:
        parsed = urlsplit(proxies.normalize(payload.url.get_secret_value()) or "")
        if (
            parsed.scheme not in {"http", "https", "socks5", "socks5h"}
            or not parsed.hostname
            or not parsed.port
        ):
            raise ValueError()
        username, password = unquote(parsed.username or ""), unquote(
            parsed.password or ""
        )
        if len(parsed.hostname) > 255 or len(username) > 512 or len(password) > 512:
            raise ValueError()
    except (ValueError, proxies.ProxyFormatError):
        raise Invalid("Проверьте адрес прокси", "INVALID_PROXY") from None
    row = OnboardingProxy(
        user_id=user.id,
        name=payload.name,
        host=parsed.hostname,
        port=parsed.port,
        proxy_type=parsed.scheme,
        provider=payload.provider,
        declared_country=payload.declared_country,
        declared_region=payload.declared_region,
        declared_city=payload.declared_city,
        sharing_policy=payload.sharing_policy,
    )
    for field, value, kind in (
        ("username_secret_id", username, "PROXY_USERNAME"),
        ("password_secret_id", password, "PROXY_PASSWORD"),
    ):
        if value:
            secret = CredentialSecret(
                user_id=user.id, kind=kind, ciphertext=encrypt(value)
            )
            session.add(secret)
            await session.flush()
            setattr(row, field, secret.id)
    session.add(row)
    await session.commit()
    return proxy_out(row)


@router.post("/proxies/{proxy_id}/check")
async def inspect_proxy(proxy_id: str, user: CurrentUser, session: SessionDep):
    row = await owned(session, OnboardingProxy, proxy_id, user.id)
    await check_proxy(session, row)
    await session.commit()
    return proxy_out(row)


@router.post("/devices/sync")
async def sync_devices(user: CurrentUser, session: SessionDep):
    from app.core.config import settings

    try:
        async with vmos_tiktok.client() as vmos:
            rows = await vmos.list_devices()
    except Exception:
        raise Invalid(
            "Не удалось получить устройства VMOS", "VMOS_UNAVAILABLE"
        ) from None
    allowed = {
        v.strip() for v in settings.vmos_allowed_pad_codes.split(",") if v.strip()
    }
    for item in rows:
        ref = str(item.get("padCode") or "")
        if not ref or allowed and ref not in allowed:
            continue
        if await session.scalar(
            select(Account.id)
            .where(Account.vmos_pad_code == ref, Account.user_id != user.id)
            .limit(1)
        ):
            continue
        row = await session.scalar(
            select(OnboardingDevice).where(
                OnboardingDevice.provider == "VMOS",
                OnboardingDevice.provider_ref == ref,
            )
        )
        if row and row.user_id != user.id:
            continue
        if row is None:
            occupied = await session.scalar(select(func.count()).select_from(Account).where(
                Account.vmos_pad_code == ref, Account.user_id == user.id))
            row = OnboardingDevice(
                user_id=user.id,
                provider="VMOS",
                provider_ref=ref,
                device_name=str(item.get("padName") or ref)[:160],
                account_capacity=max(3, int(occupied or 0)),
            )
            session.add(row)
        row.status = (
            "ONLINE"
            if str(item.get("status")) == "1" and str(item.get("cvmStatus")) == "100"
            else "OFFLINE"
        )
        row.device_model = (
            str(item.get("displayName") or item.get("configName") or "")[:120]
            or row.device_model
        )
        row.android_version = (
            str(item.get("androidVersion") or "")[:40] or row.android_version
        )
        row.last_seen_at = datetime.now(UTC)
    await session.commit()
    return await resources(user, session)


@router.patch("/devices/{device_id}")
async def configure_device(
    device_id: str, payload: DevicePatch, user: CurrentUser, session: SessionDep
):
    device = await owned(session, OnboardingDevice, device_id, user.id)
    await session.execute(select(User.id).where(User.id == user.id).with_for_update())
    count = await session.scalar(
        select(func.count())
        .select_from(Account)
        .where(Account.vmos_pad_code == device.provider_ref)
    )
    provided = payload.model_fields_set
    if "proxy_scope" in provided:
        if payload.proxy_scope != "DEVICE":
            raise Conflict("VMOS поддерживает только общий прокси телефона", "PROXY_SCOPE_UNSUPPORTED")
        device.proxy_scope = payload.proxy_scope
    if "geo_profile_id" in provided:
        profile = (
            await owned(session, GeoProfile, payload.geo_profile_id, user.id)
            if payload.geo_profile_id
            else None
        )
        if count and device.geo_profile_id != (profile.id if profile else None):
            raise Conflict("Сначала освободите привязанные аккаунты", "DEVICE_IN_USE")
        device.geo_profile_id = profile.id if profile else None
    if "proxy_id" in provided:
        proxy = (
            await owned(session, OnboardingProxy, payload.proxy_id, user.id)
            if payload.proxy_id
            else None
        )
        if count and device.proxy_id != (proxy.id if proxy else None):
            raise Conflict(
                "Нельзя менять общий прокси занятого устройства", "DEVICE_IN_USE"
            )
        device.proxy_id = proxy.id if proxy else None
    if payload.account_capacity is not None:
        if payload.account_capacity < count:
            raise Conflict("На устройстве уже больше аккаунтов", "DEVICE_CAPACITY")
        device.account_capacity = payload.account_capacity
    await session.commit()
    return await resources(user, session)


@router.post("/devices/{device_id}/check")
async def inspect_device(device_id: str, user: CurrentUser, session: SessionDep):
    row = await owned(session, OnboardingDevice, device_id, user.id)
    try:
        await refresh_device(session, row)
    except Exception:
        row.health_status = "UNAVAILABLE"
    await session.commit()
    return await resources(user, session)


@router.post("/devices/{device_id}/app-instances", status_code=201)
async def add_instance(
    device_id: str, payload: AppInstanceInput, user: CurrentUser, session: SessionDep
):
    device = await owned(session, OnboardingDevice, device_id, user.id)
    existing = await session.scalar(
        select(AppInstance).where(
            AppInstance.device_id == device.id,
            AppInstance.package_name == payload.package_name,
            AppInstance.android_user_id == payload.android_user_id,
        )
    )
    if existing:
        return fields(
            existing,
            "id package_name android_user_id clone_index status assigned_account_id",
        )
    try:
        async with vmos_tiktok.client() as vmos:
            installed = await vmos.phone_command(
                device.provider_ref,
                f"pm list packages --user {payload.android_user_id} {payload.package_name}",
            )
            try:
                version = await vmos.phone_command(
                    device.provider_ref,
                    f"dumpsys package {payload.package_name} | grep -m 1 'versionName='",
                )
            except Exception:
                version = ""
        if "package:" + payload.package_name not in installed.splitlines():
            raise ValueError()
    except Exception:
        raise Invalid(
            "Указанный клон не найден на устройстве", "APP_INSTANCE_NOT_INSTALLED"
        ) from None
    # Respect existing phone bindings when registering pre-created clones.
    legacy = await session.scalar(
        select(Account).where(
            Account.vmos_pad_code == device.provider_ref,
            Account.user_id == user.id,
            func.coalesce(Account.vmos_android_user_id, 0) == payload.android_user_id,
            func.coalesce(Account.vmos_app_package, "com.instagram.android")
            == payload.package_name,
            Account.platform == Platform.instagram,
        )
    )
    slot = AppInstance(
        user_id=user.id,
        device_id=device.id,
        **payload.model_dump(),
        assigned_account_id=legacy.id if legacy else None,
        status="ASSIGNED" if legacy else "FREE",
        app_version=(
            re.search(r"versionName=(\S+)", version).group(1)[:80]
            if re.search(r"versionName=(\S+)", version)
            else None
        ),
    )
    session.add(slot)
    await session.commit()
    return fields(
        slot, "id package_name android_user_id clone_index status assigned_account_id"
    )


@router.get("/accounts/{account_id}")
async def account_detail(account_id: str, user: CurrentUser, session: SessionDep):
    row = await owned(session, InstagramAccount, account_id, user.id)
    jobs = list(
        await session.scalars(
            select(InstagramAuthJob)
            .where(InstagramAuthJob.account_id == row.id)
            .order_by(InstagramAuthJob.created_at.desc())
            .limit(20)
        )
    )
    return {
        **await account_out(session, row),
        "authJobs": [
            fields(
                j,
                "id status step attempt events retry_counts started_at finished_at last_error_code last_error_message",
            )
            for j in jobs
        ],
        "geoEvents": [
            fields(e, "id event_type details created_at")
            for e in await session.scalars(
                select(AccountGeoEvent)
                .where(AccountGeoEvent.account_id == row.id)
                .order_by(AccountGeoEvent.created_at.desc())
                .limit(40)
            )
        ],
    }


@router.post("/accounts/{account_id}/assign")
async def manual_assign(
    account_id: str, payload: ManualAssignment, user: CurrentUser, session: SessionDep
):
    row = await owned(session, InstagramAccount, account_id, user.id)
    if row.device_id:
        raise Conflict("Сначала снимите прежнюю привязку", "ACCOUNT_ALREADY_ASSIGNED")
    result = await place_accounts(
        session, user.id, [row], "MANUAL", manual=payload.model_dump(by_alias=True)
    )
    await session.commit()
    return result[0]


@router.patch("/accounts/{account_id}/geo")
async def edit_account_geo(
    account_id: str, payload: AccountGeoPatch, user: CurrentUser, session: SessionDep
):
    row = await owned(session, InstagramAccount, account_id, user.id)
    if row.device_id:
        raise Conflict("Сначала снимите привязку", "ACCOUNT_ALREADY_ASSIGNED")
    if payload.geo_policy == "FLEXIBLE" and not payload.allowed_countries:
        raise Invalid("Укажите допустимые страны", "FLEXIBLE_COUNTRIES_REQUIRED")
    if payload.geo_policy == "STRICT" and (not payload.country or not payload.region):
        raise Invalid("Для STRICT нужны страна и регион")
    row.account_geo_country = payload.country
    row.account_geo_region = payload.region
    row.account_geo_city = payload.city
    row.geo_policy = payload.geo_policy
    row.allowed_countries = payload.allowed_countries
    row.onboarding_mode = payload.onboarding_mode
    row.status = "WAITING_PLACEMENT"
    row.placement_error = None
    await session.commit()
    return await account_out(session, row)


@router.patch("/accounts/{account_id}/credentials")
async def edit_credentials(
    account_id: str, payload: CredentialPatch, user: CurrentUser, session: SessionDep
):
    row = await owned(session, InstagramAccount, account_id, user.id)
    if await session.scalar(
        select(InstagramAuthJob.id)
        .where(
            InstagramAuthJob.account_id == row.id, InstagramAuthJob.status.in_(ACTIVE)
        )
        .limit(1)
    ):
        raise Conflict("Дождитесь завершения входа", "AUTH_IN_PROGRESS")
    canonical = await session.get(Account, row.id)
    for key, kind in (("password", "INSTAGRAM_PASSWORD"), ("totp_secret", "TOTP")):
        value = getattr(payload, key)
        if value is None:
            continue
        value = value.get_secret_value()
        if key == "totp_secret":
            try:
                value = clean_totp(value)
            except ValueError:
                raise Invalid("Проверьте TOTP secret", "INVALID_TOTP_SECRET") from None
        elif not value or len(value) > 512:
            raise Invalid("Проверьте пароль")
        secret = await session.get(
            CredentialSecret,
            getattr(row, key + "_secret_id" if key == "password" else "totp_secret_id"),
        )
        secret.ciphertext = encrypt(value)
        setattr(
            canonical,
            "password_encrypted" if key == "password" else "totp_secret_encrypted",
            secret.ciphertext,
        )
    await session.commit()
    return {"passwordConfigured": True, "totpConfigured": True}


@router.post("/accounts/{account_id}/actions")
async def account_action(
    account_id: str, payload: AccountAction, user: CurrentUser, session: SessionDep
):
    row = await owned(session, InstagramAccount, account_id, user.id)
    active_jobs = list(
        await session.scalars(
            select(InstagramAuthJob)
            .where(
                InstagramAuthJob.account_id == row.id,
                InstagramAuthJob.status.in_(ACTIVE),
            )
            .with_for_update()
        )
    )
    await session.execute(
        select(InstagramAccount.id)
        .where(InstagramAccount.id == row.id)
        .with_for_update()
    )
    if active_jobs and (
        payload.action != "disable" or any(j.status == "RUNNING" for j in active_jobs)
    ):
        raise Conflict("Вход уже выполняется или стоит в очереди", "AUTH_IN_PROGRESS")
    if payload.action == "disable":
        for job in active_jobs:
            job.status = "CANCELLED"
            job.finished_at = datetime.now(UTC)
        row.status = "DISABLED"
        row.auth_status = "DISABLED"
        canonical = await session.get(Account, row.id)
        canonical.status = AccountStatus.paused
    elif payload.action == "unassign":
        if row.status == "READY" and not payload.confirm_move:
            raise Conflict("Подтвердите перенос аккаунта", "CONFIRM_ACCOUNT_MOVE")
        if row.app_instance_id:
            slot = await session.get(AppInstance, row.app_instance_id)
            attempted = await session.scalar(
                select(InstagramAuthJob.id)
                .where(
                    InstagramAuthJob.account_id == row.id, InstagramAuthJob.attempt > 0
                )
                .limit(1)
            )
            slot.assigned_account_id = None
            slot.status = "DISABLED" if attempted else "FREE"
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
        row.device_id = None
        row.app_instance_id = None
        row.proxy_id = None
        row.geo_profile_id = None
        row.status = "WAITING_PLACEMENT"
        canonical = await session.get(Account, row.id)
        canonical.vmos_pad_code = None
        canonical.vmos_android_user_id = None
        canonical.vmos_app_package = None
        canonical.vmos_manual_login_verified_at = None
        canonical.status = AccountStatus.paused
    else:
        if not row.device_id:
            raise Conflict(
                "Сначала назначьте совместимые ресурсы", "PLACEMENT_REQUIRED"
            )
        if row.status == "READY":
            return await account_out(session, row)
        row.status = "ASSIGNED"
        await create_auth_jobs(
            session, [row], continue_session_only=payload.action == "continue"
        )
    await session.commit()
    return await account_out(session, row)


@router.post("/app-instances/{instance_id}/verify-free")
async def verify_free_instance(
    instance_id: str, user: CurrentUser, session: SessionDep
):
    from app.services import vmos_tasks
    from app.db.models import VmosTask
    from app.services.instagram_auth_phone import InstagramLoginPhone

    slot = await owned(session, AppInstance, instance_id, user.id)
    if slot.platform != "instagram":
        raise NotFound()
    if slot.assigned_account_id:
        raise Conflict("Клон назначен аккаунту", "APP_INSTANCE_ASSIGNED")
    device = await owned(session, OnboardingDevice, str(slot.device_id), user.id)
    anchor = await session.scalar(
        select(Account).where(Account.user_id == user.id).limit(1)
    )
    if not anchor:
        raise Invalid("Сначала импортируйте аккаунты")
    lock = VmosTask(
        id=vmos_tasks.direct_task_id(),
        account_id=anchor.id,
        pad_code=device.provider_ref,
        operation="ig_onboarding",
        status="processing",
    )
    try:
        await vmos_tasks.reserve_phone(session, lock)
    except Exception:
        raise Conflict("Устройство занято", "DEVICE_BUSY") from None
    success = False
    try:
        async with vmos_tiktok.client() as vmos:
            phone = InstagramLoginPhone(
                vmos,
                device.provider_ref,
                "nerra_check",
                android_user_id=slot.android_user_id,
                package_name=slot.package_name,
            )
            await phone._open_app()
            nodes = await phone.nodes()
            edits = [n for n in nodes if n.get("class") == "android.widget.EditText"]
            if len(edits) < 2 or not any(n.get("password") == "true" for n in edits):
                raise OnboardingError("APP_INSTANCE_NOT_EMPTY")
        slot.status = "FREE"
        success = True
    finally:
        lock.status = "success" if success else "failed"
        lock.finished_at = datetime.now(UTC)
        await session.commit()
    return fields(slot, "id package_name android_user_id clone_index status")
