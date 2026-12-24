"""Deliver an owned avatar to the bound Android user's gallery."""
from __future__ import annotations

import hashlib
import re

from app.services.vmos_cloud import VMOSCloudError


class AvatarError(VMOSCloudError):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


async def prepare_avatar(vmos, pad: str, url: str, filename: str, image: bytes,
                         android_user_id: int, *, package_name: str) -> None:
    if not re.fullmatch(r"avatar-[0-9a-f]{32}\.(?:png|jpe?g|webp)", filename):
        raise ValueError("Invalid avatar filename")
    if type(android_user_id) is not int or android_user_id < 0 or not image:
        raise ValueError("Invalid avatar destination")
    from app.services.vmos_avatar_match import load_image
    from app.services.vmos_android_profiles import validate_package
    load_image(image)
    package_name = validate_package(package_name)
    # Foreground activity, rather than am get-current-user, also supports
    # managed clones whose foreground Android user differs from their parent.
    # The caller has already verified the exact package/account. The media
    # operation additionally checks the foreground user before writing files.
    focus = await vmos.phone_command(pad, "dumpsys activity activities | grep topResumedActivity | tail -1")
    if not re.search(rf"\bu{android_user_id}\s+{re.escape(package_name)}/", focus):
        raise AvatarError("AVATAR_CLONE_MISMATCH", "Передача аватара остановлена: открыта другая копия приложения.")
    digest = hashlib.sha256(image).hexdigest()
    source = f"/data/media/0/DCIM/{filename}"
    target = f"/data/media/{android_user_id}/DCIM/{filename}"

    async def checksum(path):
        result = await vmos.phone_command(pad, f"if test -f {path}; then sha256sum {path}; fi")
        return result.split()[0] if result.strip() else None

    existing = await checksum(target)
    if existing is not None and existing != digest:
        raise AvatarError("AVATAR_FILE_MISMATCH", "Файл аватара на телефоне не совпадает с выбранным изображением.")
    if existing is None:
        original = await checksum(source)
        if original is None:
            # A transfer status can time out after the complete file arrived.
            # Re-read its actual checksum before deciding that delivery failed.
            try:
                await vmos.push_image_url(pad, url, filename)
            except VMOSCloudError:
                if await checksum(source) != digest:
                    raise AvatarError("AVATAR_TRANSFER_FAILED", "Не удалось доставить выбранный аватар на телефон.") from None
            original = await checksum(source)
        if original != digest:
            raise AvatarError("AVATAR_FILE_MISMATCH", "Переданный аватар не прошёл проверку целостности.")
        if target != source:
            command = (
                f"mkdir -p /data/media/{android_user_id}/DCIM && "
                f"if ! test -e {target}; then cp -p {source} {target} && restorecon {target}; fi; "
                f"sha256sum {target}"
            )
            result = await vmos.phone_command(pad, command)
            if not result.strip() or result.split()[0] != digest:
                raise AvatarError("AVATAR_CLONE_COPY_FAILED", "Аватар не появился в галерее назначенной копии приложения.")
    # Broadcast alone does not populate MediaStore on these VMOS clones.
    scan = await vmos.phone_command(
        pad, f"content call --user {android_user_id} --uri content://media "
             f"--method scan_file --arg /storage/emulated/{android_user_id}/DCIM/{filename}",
    )
    if "android.intent.extra.STREAM=" not in scan or "Exception" in scan:
        raise AvatarError("AVATAR_MEDIA_UNAVAILABLE", "Галерея выбранной копии приложения не смогла прочитать аватар.")

