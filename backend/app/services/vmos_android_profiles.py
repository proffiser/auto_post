"""Address TikTok installed in a specific Android profile on a VMOS phone."""

from __future__ import annotations

import asyncio
import re

from app.services.vmos_cloud import VMOSCloudClient, VMOSCloudError
from app.services.vmos_screen import PhoneScreen, screen as read_screen

TIKTOK_PACKAGE = "com.zhiliaoapp.musically"
_USER = re.compile(r"UserInfo\{(\d+):")
_FOREGROUND = re.compile(r"topResumedActivity=.*? u(\d+) ([^/\s]+)/")

def validate_package(package_name: str) -> str:
    if not isinstance(package_name, str) or not re.fullmatch(
        r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)+", package_name
    ):
        raise ValueError("Invalid Android package")
    return package_name

def account_app_options(account) -> dict:
    options = {}
    if (user_id := getattr(account, "vmos_android_user_id", None)) is not None:
        options["android_user_id"] = user_id
    if package_name := getattr(account, "vmos_app_package", None):
        options["package_name"] = validate_package(package_name)
    return options


def _is_tiktok_notification_request(text: str) -> bool:
    text = re.sub(r"\s+", " ", text.casefold())
    return "tiktok" in text and (
        ("разрешить приложению" in text and "уведомлен" in text)
        or ("allow" in text and "notification" in text)
        or ("toestaan" in text and "meldingen" in text)
    )


def _is_tiktok_optional_permission_request(text: str) -> bool:
    normalized = re.sub(r"\s+", " ", text.casefold())
    contacts = "tiktok" in normalized and (
        "доступ к контактам" in normalized
        or "access your contacts" in normalized
        or "access contacts" in normalized
        or ("toegang" in normalized and "contacten" in normalized)
    )
    location = "tiktok" in normalized and (
        ("местоположени" in normalized and "доступ" in normalized)
        or ("location" in normalized and ("allow" in normalized or "access" in normalized))
        or ("locatie" in normalized and "toegang" in normalized)
    )
    return contacts or location or _is_tiktok_notification_request(text)


def _is_instagram_notification_request(text: str) -> bool:
    normalized = re.sub(r"\s+", " ", text.casefold())
    return "instagram" in normalized and (
        ("разрешить приложению" in normalized and "уведомлен" in normalized)
        or ("allow" in normalized and "notification" in normalized))


async def dismiss_notification_permission(
    vmos: VMOSCloudClient, pad_code: str, current: PhoneScreen | None = None,
    *, android_user_id: int | None = None, app_name: str = "TikTok",
) -> bool:
    """Deny optional app permissions; Instagram permits only notifications here."""
    if app_name not in {"TikTok", "Instagram"}:
        raise ValueError("Unsupported permission owner")
    request = (_is_instagram_notification_request if app_name == "Instagram"
               else _is_tiktok_optional_permission_request)
    if not callable(getattr(vmos, "screenshot", None)) or not callable(
        getattr(vmos, "phone_tap", None)
    ):
        return False
    if current is None:
        try:
            current = await read_screen(vmos, pad_code)
        except VMOSCloudError:
            # A temporarily unavailable screenshot must not prevent Android
            # from completing an otherwise healthy app launch.
            return False
    if not request(current.text):
        return False
    if android_user_id is not None:
        focus = await vmos.phone_command(
            pad_code, "dumpsys activity activities | grep topResumedActivity | tail -1",
        )
        match = re.search(r"\bu(\d+)\s+(com\.(?:google\.)?android\.permissioncontroller)/", focus)
        if not match or int(match[1]) != android_user_id:
            raise VMOSCloudError(f"Не удалось подтвердить запрос разрешений назначенной копии {app_name}")
    deny = next((line for label in (
        "ЗАПРЕТИТЬ", "НЕ РАЗРЕШАТЬ", "Don't allow", "Deny",
        "Nicht zulassen", "Ne pas autoriser",
        "NIET TOESTAAN",
    ) if (line := current.find(label, min_y=1000, max_y=2000))), None)
    if deny is None:
        raise VMOSCloudError(f"{app_name} показал необязательный запрос разрешений без кнопки отказа")
    await vmos.phone_tap(pad_code, *deny.center)
    await asyncio.sleep(1)
    after = await read_screen(vmos, pad_code)
    if request(after.text) and any(
        after.find(label, min_y=1000, max_y=2000)
        for label in ("ЗАПРЕТИТЬ", "НЕ РАЗРЕШАТЬ", "Don't allow", "Deny", "NIET TOESTAAN")
    ):
        raise VMOSCloudError(f"{app_name} не закрыл необязательный запрос разрешений")
    return True


async def installed_profiles(vmos: VMOSCloudClient, pad_code: str,
                             package_name: str = TIKTOK_PACKAGE) -> list[int]:
    """Return existing Android users with an enabled TikTok installation."""
    package_name = validate_package(package_name)
    users = await vmos.phone_command(pad_code, "pm list users")
    ids = sorted({int(match.group(1)) for match in _USER.finditer(users)})
    if not ids:
        raise VMOSCloudError("Не удалось определить профили телефона")
    result: list[int] = []
    for user_id in ids:
        packages = await vmos.phone_command(
            pad_code, f"pm list packages --user {user_id} {package_name}")
        if f"package:{package_name}" in packages.splitlines():
            result.append(user_id)
    return result


async def activate_profile_user(
    vmos: VMOSCloudClient, pad_code: str, user_id: int,
) -> None:
    """Display a full user, or the parent of a managed/clone profile, before launch."""
    current = (await vmos.phone_command(pad_code, "am get-current-user")).strip()
    if not current.isdigit():
        raise VMOSCloudError("Не удалось определить текущего пользователя Android")
    if int(current) == user_id:
        return
    listing = await vmos.phone_command(pad_code, "cmd user list -v")
    row = next((line for line in listing.splitlines()
                if re.search(rf"\bid={user_id},", line)), None)
    kind = re.search(r"\btype=(?:android\.os\.usertype\.)?(full|profile)\.", row or "")
    if kind is None:
        raise VMOSCloudError("Не удалось определить тип привязанного Android-профиля")
    target = user_id
    if kind[1] == "profile":
        parent = re.search(r"\bparentId=(\d+)", row)
        if parent is None:
            raise VMOSCloudError("Не удалось определить основной профиль Android")
        target = int(parent[1])
    if int(current) == target:
        return
    await vmos.phone_command(pad_code, f"am switch-user {target}")
    for _ in range(8):
        current = (await vmos.phone_command(pad_code, "am get-current-user")).strip()
        if current == str(target):
            return
        await asyncio.sleep(1)
    raise VMOSCloudError("Телефон не переключился на привязанный Android-профиль")


async def foreground_profile(vmos: VMOSCloudClient, pad_code: str,
                             package_name: str = TIKTOK_PACKAGE) -> int | None:
    package_name = validate_package(package_name)
    result = await vmos.phone_command(
        pad_code, "dumpsys activity activities | grep topResumedActivity | tail -1")
    match = _FOREGROUND.search(result)
    return int(match.group(1)) if match and match.group(2) == package_name else None


async def open_profile(vmos: VMOSCloudClient, pad_code: str, user_id: int,
                       package_name: str = TIKTOK_PACKAGE) -> None:
    """Bring the chosen user's TikTok to the display and verify Android focus."""
    package_name = validate_package(package_name)
    if type(user_id) is not int or user_id < 0:
        raise VMOSCloudError("Нужная копия TikTok больше не найдена на телефоне")
    installed = await vmos.phone_command(
        pad_code, f"pm list packages --user {user_id} {package_name}",
    )
    if f"package:{package_name}" not in installed.splitlines():
        raise VMOSCloudError("Нужная копия TikTok больше не найдена на телефоне")
    # A full secondary user can be stopped/locked after a device restart.
    # Android cannot resolve its launcher activity until that user is started.
    await activate_profile_user(vmos, pad_code, user_id)
    resolved = await vmos.phone_command(
        pad_code, f"cmd package resolve-activity --user {user_id} --brief "
                  f"-a android.intent.action.MAIN -c android.intent.category.LAUNCHER "
                  f"-p {package_name}")
    component = next((line.strip() for line in resolved.splitlines()
                      if re.fullmatch(re.escape(package_name) + r"/[A-Za-z0-9_.$]+", line.strip())), None)
    if component is None:
        raise VMOSCloudError("Не удалось найти приложение TikTok в нужной копии")
    await vmos.phone_command(pad_code, f"am start -W --user {user_id} -n {component}")
    for attempt in range(5):
        if await foreground_profile(vmos, pad_code, package_name) == user_id:
            return
        if attempt == 0 and await dismiss_notification_permission(vmos, pad_code, android_user_id=user_id):
            # A permission controller can keep the previous Android user on
            # screen even after am start. Launch the requested user once more.
            await vmos.phone_command(pad_code, f"am start -W --user {user_id} -n {component}")
        await asyncio.sleep(1)
    raise VMOSCloudError("Телефон не открыл нужную копию TikTok")
