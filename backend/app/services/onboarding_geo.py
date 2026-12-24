"""Fail-closed GEO checks and transactional placement for prepared clones."""

from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
import ipaddress, json, math, time, unicodedata
from urllib.parse import quote

from sqlalchemy import select, func, text
from app.core.config import settings
from app.core.crypto import decrypt
from app.core.errors import ApiError
from app.db.models import Account, User
from app.db.tiktok_onboarding_models import TikTokOnboardingAccount
from app.db.onboarding_models import (
    CredentialSecret,
    GeoProfile,
    OnboardingDevice,
    OnboardingProxy,
    AppInstance,
    InstagramAccount,
    AccountDeviceHistory,
    AccountProxyHistory,
    AccountGeoEvent,
)
from app.services.instagram_import import country
from app.services import proxy_check
from app.services.app_instance_policy import free_instance


class OnboardingError(ApiError):
    def __init__(self, code):
        self.code = code
        super().__init__(code, code, 422)


def utc(value):
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def norm(value):
    return " ".join(
        unicodedata.normalize("NFKC", value or "").casefold().replace("_", " ").split()
    )


def fresh(proxy):
    return (
        proxy.status == "HEALTHY"
        and proxy.real_ip
        and proxy.real_country
        and proxy.last_checked_at
        and utc(proxy.last_checked_at)
        > datetime.now(UTC) - timedelta(seconds=settings.instagram_proxy_check_ttl_sec)
    )


def geo_match(account, profile, proxy):
    if not profile or not proxy.real_country:
        return "GEO_MISMATCH"
    if account.geo_policy == "FLEXIBLE":
        allowed = set(account.allowed_countries or [])
        if not allowed:
            return "FLEXIBLE_COUNTRIES_REQUIRED"
    else:
        if not account.account_geo_country:
            return "ACCOUNT_GEO_REQUIRED"
        allowed = {account.account_geo_country}
    if profile.country not in allowed:
        return "DEVICE_GEO_MISMATCH"
    if proxy.real_country not in allowed or proxy.real_country != profile.country:
        return "PROXY_GEO_MISMATCH"
    if account.geo_policy == "STRICT":
        if not account.account_geo_region:
            return "STRICT_REGION_REQUIRED"
        if norm(profile.region) != norm(account.account_geo_region):
            return "DEVICE_GEO_MISMATCH"
        if norm(proxy.real_region) != norm(account.account_geo_region):
            return "PROXY_GEO_MISMATCH"
        if account.account_geo_city and (
            norm(profile.city) != norm(account.account_geo_city)
            or norm(proxy.real_city) != norm(account.account_geo_city)
        ):
            return "GEO_MISMATCH"
    return None


def environment_warnings(profile, observed):
    issues = []
    if observed.get("timezone") != profile.timezone:
        issues.append("TIMEZONE_MISMATCH")
    if norm(str(observed.get("locale", "")).replace("-", "_")) != norm(
        profile.locale.replace("-", "_")
    ):
        issues.append("LOCALE_MISMATCH")
    lat, lon = observed.get("gps_lat"), observed.get("gps_lon")
    if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
        issues.append("GPS_UNVERIFIED")
    else:
        a, b = math.radians(lat - profile.gps_lat), math.radians(lon - profile.gps_lon)
        h = (
            math.sin(a / 2) ** 2
            + math.cos(math.radians(lat))
            * math.cos(math.radians(profile.gps_lat))
            * math.sin(b / 2) ** 2
        )
        if (
            not math.isfinite(h)
            or 12742 * math.asin(math.sqrt(min(1, max(0, h))))
            > settings.instagram_gps_tolerance_km
        ):
            issues.append("GPS_MISMATCH")
    return issues


async def proxy_url(session, proxy):
    async def secret(sid):
        if not sid:
            return ""
        row = await session.get(CredentialSecret, sid)
        if row is None or row.user_id != proxy.user_id:
            raise OnboardingError("SECRET_UNAVAILABLE")
        return decrypt(row.ciphertext)

    username, password = await secret(proxy.username_secret_id), await secret(
        proxy.password_secret_id
    )
    auth = (
        (quote(username, safe="") + ":" + quote(password, safe="") + "@")
        if username
        else ""
    )
    host = f"[{proxy.host}]" if ":" in proxy.host else proxy.host
    return f"{proxy.proxy_type}://{auth}{host}:{proxy.port}"


def parse_geo_response(raw):
    try:
        data = json.loads(raw)
        ip = str(ipaddress.ip_address(data["ip"]))
        code = country(data.get("country_code"))
        if data.get("success") is not True or not code:
            raise ValueError()
        return {
            "real_ip": ip,
            "real_country": code,
            "real_region": data.get("region"),
            "real_city": data.get("city"),
            "real_lat": data.get("latitude"),
            "real_lon": data.get("longitude"),
            "timezone": (data.get("timezone") or {}).get("id"),
            "asn": str((data.get("connection") or {}).get("asn") or "") or None,
            "isp": (data.get("connection") or {}).get("isp"),
        }
    except (ValueError, KeyError, TypeError, AttributeError):
        raise OnboardingError("PROXY_GEO_UNAVAILABLE") from None


async def probe_proxy(proxy, url):
    """Network-only check: safe to run for several prepared proxy URLs together."""
    started = time.monotonic()
    proxy.status = "UNAVAILABLE"
    proxy.last_checked_at = datetime.now(UTC)
    try:
        ok, raw = await proxy_check._through(url, "geo")
        if not ok:
            raise OnboardingError("PROXY_UNAVAILABLE")
        values = parse_geo_response(raw)
        for key, value in values.items():
            setattr(proxy, key, value)
        proxy.latency_ms = round((time.monotonic() - started) * 1000)
        proxy.status = (
            "GEO_MISMATCH"
            if proxy.declared_country
            and proxy.declared_country != proxy.real_country
            or proxy.declared_region
            and norm(proxy.declared_region) != norm(proxy.real_region)
            or proxy.declared_city
            and norm(proxy.declared_city) != norm(proxy.real_city)
            else (
                "HIGH_LATENCY"
                if proxy.latency_ms > settings.instagram_proxy_max_latency_ms
                else "HEALTHY"
            )
        )
    except Exception as exc:
        # Never persist exception bodies/URLs: they can contain proxy passwords.
        if "407" in str(exc) or "authentication" in type(exc).__name__.casefold():
            proxy.status = "AUTH_FAILED"
    return proxy


async def check_proxy(session, proxy):
    try:
        url = await proxy_url(session, proxy)
    except OnboardingError:
        proxy.status = "UNAVAILABLE"
        proxy.last_checked_at = datetime.now(UTC)
    else:
        await probe_proxy(proxy, url)
    await session.flush()
    return proxy


async def resource_snapshot(session, user_id, lock=False):
    query = (
        select(OnboardingDevice)
        .where(OnboardingDevice.user_id == user_id)
        .order_by(OnboardingDevice.id)
    )
    devices = list(await session.scalars(query.with_for_update() if lock else query))
    if lock and session.get_bind().dialect.name == "postgresql":
        for device in sorted(devices, key=lambda d: d.provider_ref):
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:pad))"),
                {"pad": device.provider_ref},
            )
    query = (
        select(OnboardingProxy)
        .where(OnboardingProxy.user_id == user_id)
        .order_by(OnboardingProxy.id)
    )
    proxies = list(await session.scalars(query.with_for_update() if lock else query))
    slots = list(
        await session.scalars(
            select(AppInstance)
            .where(AppInstance.user_id == user_id)
            .order_by(AppInstance.clone_index, AppInstance.id)
        )
    )
    profiles = {
        p.id: p
        for p in await session.scalars(
            select(GeoProfile).where(GeoProfile.user_id == user_id)
        )
    }
    counts = Counter(
        code
        for code in await session.scalars(
            select(Account.vmos_pad_code).where(Account.vmos_pad_code.is_not(None))
        )
    )
    used = Counter(
        p
        for p in await session.scalars(
            select(InstagramAccount.proxy_id).where(
                InstagramAccount.proxy_id.is_not(None)
            )
        )
    )
    used.update(
        await session.scalars(
            select(TikTokOnboardingAccount.proxy_id).where(
                TikTokOnboardingAccount.proxy_id.is_not(None)
            )
        )
    )
    by_proxy = Counter(
        d.proxy_id for d in devices if d.proxy_id and counts[d.provider_ref] > 0
    )
    return devices, proxies, slots, profiles, counts, used, by_proxy


async def place_accounts(
    session, user_id, accounts, mode="BALANCED", dry_run=False, manual=None
):
    if mode not in {"BALANCED", "FILL_DEVICES", "MANUAL"}:
        raise OnboardingError("INVALID_PLACEMENT_MODE")
    if any(a.user_id != user_id for a in accounts):
        raise OnboardingError("ACCOUNT_OWNER_MISMATCH")
    if mode == "MANUAL" and not manual:
        raise OnboardingError("MANUAL_ASSIGNMENT_REQUIRED")
    # A user's assignments share device-wide proxies: serialize preview commits.
    if not dry_run:
        await session.execute(
            select(User.id).where(User.id == user_id).with_for_update()
        )
    devices, proxies, slots, profiles, counts, used, by_proxy = await resource_snapshot(
        session, user_id, not dry_run
    )
    allocations = []
    taken = set()
    pins = {d.id: d.proxy_id for d in devices}
    proxy_devices = defaultdict(set)
    ip_devices = defaultdict(set)
    exclusive_account_ips = set()
    exclusive_device_ips = defaultdict(set)
    proxy_by_id = {p.id: p for p in proxies}

    def reserve_ip(proxy, device_id):
        ip_devices[proxy.real_ip].add(device_id)
        if proxy.sharing_policy == "EXCLUSIVE_ACCOUNT":
            exclusive_account_ips.add(proxy.real_ip)
        elif proxy.sharing_policy == "EXCLUSIVE_DEVICE":
            exclusive_device_ips[proxy.real_ip].add(device_id)

    for device in devices:
        if device.proxy_id and counts[device.provider_ref]:
            proxy_devices[device.proxy_id].add(device.id)
            pinned = proxy_by_id.get(device.proxy_id)
            if pinned and pinned.real_ip:
                reserve_ip(pinned, device.id)
    for account in accounts:
        if account.device_id and account.app_instance_id and account.proxy_id:
            allocations.append(
                {"accountId": str(account.id), "assigned": True, "existing": True}
            )
            continue
        matches = []
        failure = "NO_COMPATIBLE_DEVICE"
        failure_stage = -1
        blockers = []
        platform = getattr(account, "onboarding_platform", "instagram")

        def blocked(device, code, stage):
            nonlocal failure, failure_stage
            if stage > failure_stage:
                failure, failure_stage = code, stage
            blockers.append({
                "deviceId": str(device.id), "deviceName": device.device_name,
                "code": code, "usedAccounts": counts[device.provider_ref],
                "capacity": device.account_capacity,
                "freeAppInstances": sum(s.device_id == device.id and s.platform == platform and free_instance(s) and s.id not in taken for s in slots),
            })

        for device in devices:
            from app.services.onboarding_network import scope_error
            if error := scope_error(device):
                blocked(device, error, 0)
                continue
            profile = profiles.get(device.geo_profile_id)
            if manual and str(device.id) != manual.get("deviceId"):
                continue
            if (
                device.status != "ONLINE"
                or device.health_status != "HEALTHY"
                or not device.last_seen_at
                or utc(device.last_seen_at)
                < datetime.now(UTC)
                - timedelta(seconds=settings.instagram_device_health_ttl_sec)
            ):
                blocked(device, "DEVICE_NOT_READY", 0)
                continue
            if not profile:
                blocked(device, "DEVICE_GEO_PROFILE_REQUIRED", 1)
                continue
            allowed_countries = set(account.allowed_countries or []) if account.geo_policy == "FLEXIBLE" else {account.account_geo_country}
            if account.account_geo_country and profile.country not in allowed_countries:
                blocked(device, "DEVICE_GEO_MISMATCH", 2)
                continue
            if counts[device.provider_ref] >= device.account_capacity:
                blocked(device, "DEVICE_CAPACITY_REACHED", 3)
                continue
            if device.provider != "VMOS":
                blocked(device, "DEVICE_PROVIDER_UNSUPPORTED", 3)
                continue  # unsupported adapters never receive automatic logins
            free = [
                s
                for s in slots
                if s.device_id == device.id
                and s.platform == getattr(account, "onboarding_platform", "instagram")
                and free_instance(s)
                and s.id not in taken
            ]
            if manual:
                free = [s for s in free if str(s.id) == manual.get("appInstanceId")]
            if not free:
                blocked(device, "NO_FREE_APP_INSTANCE", 4)
                continue
            # Never replace a phone-wide proxy under accounts already on it.
            if counts[device.provider_ref] and not pins[device.id]:
                blocked(device, "LEGACY_BINDING_REQUIRES_REVIEW", 5)
                continue
            proxy_failure = "NO_COMPATIBLE_PROXY"
            device_matches = len(matches)
            for proxy in proxies:
                if pins[device.id] and proxy.id != pins[device.id]:
                    continue
                if manual and str(proxy.id) != manual.get("proxyId"):
                    continue
                if not fresh(proxy):
                    proxy_failure = "NO_COMPATIBLE_PROXY"
                    continue
                error = geo_match(account, profile, proxy)
                if error:
                    proxy_failure = error
                    continue
                if proxy.real_ip in exclusive_account_ips or any(
                    d != device.id for d in exclusive_device_ips[proxy.real_ip]
                ):
                    continue
                if proxy.sharing_policy == "EXCLUSIVE_ACCOUNT" and used[proxy.id]:
                    continue
                if proxy.sharing_policy == "EXCLUSIVE_DEVICE" and any(
                    d != device.id
                    for d in proxy_devices[proxy.id] | ip_devices[proxy.real_ip]
                ):
                    continue
                if (
                    proxy.sharing_policy == "EXCLUSIVE_ACCOUNT"
                    and ip_devices[proxy.real_ip]
                ):
                    continue
                matches.append((device, free[0], proxy, profile))
            if len(matches) == device_matches:
                blocked(device, proxy_failure, 6)
        if not matches:
            error = (
                "ACCOUNT_GEO_REQUIRED"
                if not account.account_geo_country and account.geo_policy != "FLEXIBLE"
                else failure
            )
            allocations.append(
                {"accountId": str(account.id), "assigned": False, "code": error, "blockers": blockers}
            )
            if not dry_run:
                account.status = "WAITING_FOR_GEO_RESOURCE"
                account.placement_error = error
            continue
        matches.sort(
            key=lambda row: (
                (counts[row[0].provider_ref] / row[0].account_capacity)
                * (-1 if mode == "FILL_DEVICES" else 1),
                str(row[0].id),
                row[1].clone_index,
            )
        )
        device, slot, proxy, profile = matches[0]
        allocations.append(
            {
                "accountId": str(account.id),
                "assigned": True,
                "deviceId": str(device.id),
                "appInstanceId": str(slot.id),
                "proxyId": str(proxy.id),
            }
        )
        if not pins[device.id]:
            by_proxy[proxy.id] += 1
        pins[device.id] = proxy.id
        counts[device.provider_ref] += 1
        used[proxy.id] += 1
        taken.add(slot.id)
        proxy_devices[proxy.id].add(device.id)
        reserve_ip(proxy, device.id)
        if dry_run:
            continue
        account.device_id = device.id
        account.app_instance_id = slot.id
        account.proxy_id = proxy.id
        account.geo_profile_id = profile.id
        account.status = "ASSIGNED"
        account.placement_error = None
        device.proxy_id = proxy.id
        slot.assigned_account_id = account.id
        slot.proxy_id = proxy.id
        slot.status = "ASSIGNED"
        canonical = await session.get(Account, account.id)
        canonical.vmos_pad_code = device.provider_ref
        canonical.vmos_android_user_id = slot.android_user_id
        canonical.vmos_app_package = slot.package_name
        session.add(
            AccountDeviceHistory(
                user_id=user_id,
                account_id=account.id,
                device_id=device.id,
                app_instance_id=slot.id,
                reason="GEO_COMPATIBLE_ASSIGNMENT",
            )
        )
        session.add(
            AccountProxyHistory(
                user_id=user_id,
                account_id=account.id,
                proxy_id=proxy.id,
                real_ip=proxy.real_ip,
                country=proxy.real_country,
                region=proxy.real_region,
            )
        )
        session.add(
            AccountGeoEvent(
                user_id=user_id,
                account_id=account.id,
                device_id=device.id,
                proxy_id=proxy.id,
                event_type="ASSIGNED",
                details={
                    "country": proxy.real_country,
                    "region": proxy.real_region,
                    "realIp": proxy.real_ip,
                    "policy": account.geo_policy,
                },
            )
        )
    await session.flush()
    return allocations
