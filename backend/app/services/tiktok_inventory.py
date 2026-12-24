"""Read installed TikTok instances without launching apps or changing sessions."""
import base64
import gzip
from contextlib import suppress
from datetime import UTC, datetime
import re
import uuid
import zlib
from sqlalchemy import select, text
from app.core.config import settings
from app.db.models import Account, Platform, VmosTask, User
from app.db.onboarding_models import AppInstance, AccountDeviceHistory
from app.services.app_instance_policy import TIKTOK_PACKAGES
from app.services.onboarding_geo import OnboardingError
from app.services.vmos_android_profiles import validate_package
from app.services import vmos_tasks
from app.services.vmos_cloud import VMOSCloudError


async def lock_device(session, device):
    """Share the phone lock namespace with placement and all native phone jobs."""
    # Keep placement's lock order: owner -> device -> phone -> app instance.
    await session.execute(select(User.id).where(User.id == device.user_id).with_for_update())
    await session.refresh(device, with_for_update=True)
    if session.get_bind().dialect.name == "postgresql":
        if not await session.scalar(text("SELECT pg_try_advisory_xact_lock(hashtext(:pad))"),
                                    {"pad": device.provider_ref}):
            raise OnboardingError("DEVICE_BUSY")
    await vmos_tasks.expire_live_controls(session, device.provider_ref)
    if await session.scalar(select(VmosTask.id).where(
        VmosTask.pad_code == device.provider_ref,
        VmosTask.status.not_in(vmos_tasks.TERMINAL),
    ).limit(1)):
        raise OnboardingError("DEVICE_BUSY")
    allowed = {s.strip() for s in settings.vmos_allowed_pad_codes.split(",") if s.strip()}
    if device.provider != "VMOS" or allowed and device.provider_ref not in allowed:
        raise OnboardingError("DEVICE_NOT_ALLOWED")


async def _shell_output(vmos, pad, script):
    # VMOS truncates a taskResult at about 2000 characters. Read one consistent
    # compressed snapshot in bounded chunks instead of silently losing packages.
    path = "/sdcard/nerra-inventory-" + uuid.uuid4().hex
    try:
        payload = base64.b64encode(gzip.compress(script.encode("utf-8"))).decode()
        if len(payload) > 128000:
            raise ValueError()
        # Submit bounded single-line commands. Providers can truncate or
        # reinterpret long multiline scriptContent even when output is short.
        for offset in range(0, len(payload), 1200):
            redirect = ">" if offset == 0 else ">>"
            await vmos.phone_command(pad,
                f"printf '%s' '{payload[offset:offset+1200]}' {redirect} {path}.script.b64")
        raw = await vmos.phone_command(pad,
            f"if base64 -d {path}.script.b64 | gzip -d > {path}.sh "
            f"&& sh {path}.sh > {path}.txt 2> {path}.err; then "
            f"gzip -c {path}.txt | base64 | tr -d '\\r\\n' > {path}.b64; "
            f"wc -c {path}.b64; head -c 1800 {path}.b64; fi",
            timeout=120)
        header, _, chunk = raw.partition("\n")
        size = int(header.split()[0])
        if not 0 < size <= 256000:
            raise ValueError()
        first_size = min(size, 1800)
        first = "".join(chunk.split())
        if len(first) < first_size:
            raise ValueError()
        # Some VMOS builds append shell diagnostics to taskResult. The
        # snapshot file's byte count frames the payload; gzip EOF/CRC below
        # still reject any corruption or incomplete data within that frame.
        encoded = first[:first_size]
        while len(encoded) < size:
            count = min(1800, size - len(encoded))
            chunk = await vmos.phone_command(pad,
                f"dd if={path}.b64 bs=1 skip={len(encoded)} count={count} 2>/dev/null")
            part = "".join(chunk.split())
            if len(part) < count:
                raise ValueError()
            encoded += part[:count]
        if len(encoded) != size:
            raise ValueError()
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        decoded = decoder.decompress(base64.b64decode(encoded, validate=True), 2 * 1024 * 1024)
        if not decoder.eof:
            raise ValueError()
        return decoded.decode("utf-8")
    except (ValueError, IndexError, UnicodeError, zlib.error):
        raise OnboardingError("APP_INVENTORY_UNAVAILABLE") from None
    finally:
        with suppress(Exception):
            await vmos.phone_command(pad,
                f"rm -f {path}.txt {path}.b64 {path}.err {path}.sh {path}.script.b64")


def inventory_script(user_id, known_packages):
    if type(user_id) is not int or user_id < 0:
        raise ValueError("Invalid Android user")
    packages = sorted({validate_package(p) for p in known_packages} | TIKTOK_PACKAGES)
    patterns = "|".join(packages)
    metadata_path = "/sdcard/nerra-inventory-meta-" + uuid.uuid4().hex
    # Also inspect arbitrary third-party package names: App Cloner can rename
    # the package while retaining TikTok activity classes. Heuristic discoveries
    # remain unmanaged until the operator adopts and checks them.
    return f"""
meta='{metadata_path}'
trap 'rm -f "$meta"' 0
# Binder-backed commands need pipe/null descriptors on this VMOS image.
packages="$(pm list packages --user {user_id} 2>/dev/null)" || exit 1
case "$packages" in *package:*) ;; *) exit 1;; esac
third_party="$(pm list packages --user {user_id} -3 2>/dev/null)" || exit 1
printf '%s\\n' "$packages" | sed -n 's/^package://p' | sort -u | while IFS= read -r pkg; do
  case "$pkg" in *[!A-Za-z0-9_.]*|'') continue;; esac
  candidate=0
  case "$pkg" in {patterns}|*tiktok*|*TikTok*) candidate=1;; esac
  if [ "$candidate" = 0 ] && ! printf '%s\\n' "$third_party" | grep -Fxq "package:$pkg"; then continue; fi
  if [ "$candidate" = 0 ]; then
    launcher="$(cmd package resolve-activity --user {user_id} --brief -a android.intent.action.MAIN -c android.intent.category.LAUNCHER -p "$pkg" 2>/dev/null)" || launcher=''
    case "$launcher" in */com.ss.android.ugc.aweme.*|*/com.ss.android.ugc.trill.*|*/com.zhiliaoapp.*) candidate=1;; esac
  fi
  if [ "$candidate" = 1 ]; then
    dumpsys package "$pkg" 2>/dev/null | cat > "$meta"
    version="$(sed -n '/versionName=/ {{ s/.*versionName=//; p; q; }}' "$meta" | cut -c 1-80)"
    label="$(sed -n '/nonLocalizedLabel=/ {{ s/.*nonLocalizedLabel=\\([^ ]*\\).*/\\1/; p; q; }}' "$meta")"
    if [ "$label" = null ]; then label=''; fi
    encoded="$(printf '%s' "$label" | base64 | tr -d '\\r\\n')"
    printf '%s\\t%s\\t%s\\n' "$pkg" "$version" "$encoded"
  fi
done
"""


async def read_inventory(vmos, pad, known_packages):
    raw = await vmos.phone_command(pad, "pm list users")
    users = sorted({int(i) for i in re.findall(r"UserInfo\{(\d+):", raw)})
    if not users or len(users) > 32:
        raise OnboardingError("APP_INVENTORY_UNAVAILABLE")
    found = {}
    for user_id in users:
        output = await _shell_output(vmos, pad, inventory_script(user_id, known_packages))
        for line in output.splitlines():
            parts = line.split("\t")
            if len(parts) != 3:
                raise OnboardingError("APP_INVENTORY_UNAVAILABLE")
            package, version, label = parts
            try:
                validate_package(package)
                label = base64.b64decode(label, validate=True).decode("utf-8").strip()[:160]
            except (ValueError, UnicodeError):
                raise OnboardingError("APP_INVENTORY_UNAVAILABLE") from None
            key = (user_id, package)
            if key in found:
                raise OnboardingError("APP_INVENTORY_UNAVAILABLE")
            found[key] = {"app_version": version[:80] or None,
                          "app_label": label or ("TikTok" if package in TIKTOK_PACKAGES else None)}
    return found


async def scan(session, device, vmos):
    await lock_device(session, device)
    slots = list(await session.scalars(select(AppInstance).where(
        AppInstance.device_id == device.id, AppInstance.platform == "tiktok",
    ).with_for_update()))
    known = {s.package_name for s in slots}
    known.update(p for p in await session.scalars(select(Account.vmos_app_package).where(
        Account.vmos_pad_code == device.provider_ref, Account.platform == Platform.tiktok,
    )) if p)
    try:
        found = await read_inventory(vmos, device.provider_ref, known)
    except (VMOSCloudError, TimeoutError, ValueError):
        raise OnboardingError("APP_INVENTORY_UNAVAILABLE") from None
    now = datetime.now(UTC)
    other_keys = {(s.android_user_id, s.package_name) for s in await session.scalars(
        select(AppInstance).where(AppInstance.device_id == device.id, AppInstance.platform != "tiktok")
    )}
    if other_keys.intersection(found):
        raise OnboardingError("APP_PLATFORM_MISMATCH")
    by_key = {(s.android_user_id, s.package_name): s for s in slots}
    next_index = max((s.clone_index for s in slots), default=0) + 1
    new_count = 0
    for (user_id, package), details in sorted(found.items()):
        slot = by_key.get((user_id, package))
        if slot is None:
            original = user_id == 0 and package in TIKTOK_PACKAGES
            slot = AppInstance(user_id=device.user_id, device_id=device.id, platform="tiktok",
                package_name=package, android_user_id=user_id,
                clone_index=0 if original else next_index,
                instance_type="ORIGINAL" if original else "CLONE",
                role="CONTROL" if original else "SPARE", status="DISCOVERED_UNMANAGED",
                session_status="UNKNOWN")
            if not original:
                next_index += 1
            session.add(slot)
            new_count += 1
        slot.app_label = details["app_label"] or slot.app_label
        slot.app_version = details["app_version"] or slot.app_version
        slot.launch_status = "INSTALLED"
        slot.last_seen_at = now
        if not slot.assigned_account_id:
            # An exact existing canonical binding is already managed. Preserve
            # it in inventory; arbitrary discoveries still need explicit adoption.
            await session.flush()  # New slots need an ID before writing history.
            await adopt_legacy_binding(session, slot, device)
            if slot.assigned_account_id and slot.instance_type != "ORIGINAL":
                slot.role = "PRODUCTION"
    for key, slot in by_key.items():
        if key not in found:
            slot.launch_status = "MISSING"
            if slot.status not in {"DISABLED", "QUARANTINED", "DISCOVERED_UNMANAGED"}:
                slot.status = "ERROR"
    await session.flush()
    return {"found": len(found), "newUnmanaged": new_count,
            "missing": sum(key not in found for key in by_key)}


async def adopt_legacy_binding(session, slot, device):
    """Only explicit adoption may reconcile an existing canonical binding."""
    package = slot.package_name
    from sqlalchemy import func
    accounts = list(await session.scalars(select(Account).where(
        Account.user_id == device.user_id, Account.platform == Platform.tiktok,
        Account.vmos_pad_code == device.provider_ref,
        func.coalesce(Account.vmos_android_user_id, 0) == slot.android_user_id,
        func.coalesce(Account.vmos_app_package, "com.zhiliaoapp.musically") == package,
    )))
    if len(accounts) > 1:
        raise OnboardingError("APP_INSTANCE_BINDING_AMBIGUOUS")
    if not accounts:
        return
    account = accounts[0]
    from app.db.tiktok_onboarding_models import TikTokOnboardingAccount
    if await session.get(TikTokOnboardingAccount, account.id):
        raise OnboardingError("ONBOARDING_PLACEMENT_REQUIRED")
    if await session.scalar(select(AppInstance.id).where(
        AppInstance.assigned_account_id == account.id, AppInstance.id != slot.id,
    )):
        raise OnboardingError("ACCOUNT_ALREADY_ASSIGNED")
    slot.assigned_account_id = account.id
    slot.status = "ACTIVE" if account.vmos_manual_login_verified_at else "ASSIGNED"
    slot.session_status = "SESSION_VALID" if account.vmos_manual_login_verified_at else "UNKNOWN"
    session.add(AccountDeviceHistory(user_id=device.user_id, account_id=account.id,
        device_id=device.id, app_instance_id=slot.id, reason="INVENTORY_ADOPTED_BINDING"))
