"""Validate video content before transferring it to a VMOS phone."""

from pathlib import Path
import re
import uuid

from app.services import ffmpeg as ff
from app.services.vmos_cloud import VMOSCloudError


async def prepare_clone_video(vmos, pad_code: str, filename: str, *,
                              android_user_id: int, package_name: str,
                              expected_sha256: str) -> None:
    """Make a verified transfer visible to the assigned Android clone."""
    from app.services.vmos_android_profiles import validate_package
    if (type(android_user_id) is not int or android_user_id < 0
            or not re.fullmatch(r"autopost-[1-9][0-9]*(?:-[1-9][0-9]*)?\.mp4", filename)
            or not re.fullmatch(r"[0-9a-f]{64}", expected_sha256)):
        raise ValueError("Недопустимые данные медиатеки копии")
    package_name = validate_package(package_name)
    focus = await vmos.phone_command(
        pad_code, "dumpsys activity activities | grep topResumedActivity | tail -1",
    )
    if not re.search(rf"\bu{android_user_id}\s+{re.escape(package_name)}/", focus):
        raise VMOSCloudError("Передача видео остановлена: открыта другая копия приложения")
    source = f"/data/media/0/DCIM/{filename}"
    target = f"/data/media/{android_user_id}/DCIM/{filename}"

    async def checksum(path):
        result = await vmos.phone_command(
            pad_code, f"if test -f {path}; then sha256sum {path}; fi",
        )
        return result.split()[0] if result.strip() else None

    existing = await checksum(target)
    if existing is not None and existing != expected_sha256:
        raise VMOSCloudError("Видео в медиатеке копии не совпало с исходным файлом")
    if existing is None:
        if await checksum(source) != expected_sha256:
            raise VMOSCloudError("Переданное видео не прошло проверку целостности")
        result = await vmos.phone_command(
            pad_code,
            f"mkdir -p /data/media/{android_user_id}/DCIM && "
            f"if ! test -e {target}; then cp -p {source} {target} && restorecon {target}; fi; "
            f"sha256sum {target}",
        )
        if not result.strip() or result.split()[0] != expected_sha256:
            raise VMOSCloudError("Не удалось передать видео в назначенную копию приложения")
    scan = await vmos.phone_command(
        pad_code, f"content call --user {android_user_id} --uri content://media "
                  f"--method scan_file --arg /storage/emulated/{android_user_id}/DCIM/{filename}",
    )
    if "android.intent.extra.STREAM=" not in scan or "Exception" in scan:
        raise VMOSCloudError("Медиатека назначенной копии не смогла прочитать видео")


async def is_mp4_video(path: Path) -> bool:
    """Check the container itself; older Unicode uploads may lack a .mp4 suffix."""
    if not path.is_file():
        return False
    try:
        with path.open("rb") as handle:
            header = handle.read(12)
    except OSError:
        return False
    if len(header) < 12 or header[4:8] != b"ftyp" or header[8:12] == b"qt  ":
        return False
    media = await ff.probe(path)
    return media.has_video and "mp4" in media.container.split(",")


async def prepare_publication_mp4(path: Path, *, post_id: int, account_id: str) -> Path:
    """Remux a legacy ready MOV once, keeping the transfer URL and bytes in sync."""
    from sqlalchemy import select
    from app.db.base import SessionMaker
    from app.db.models import Post, Video
    from app.services.storage import storage

    try:
        media = await ff.probe(path)
    except (ff.FfmpegError, OSError):
        raise VMOSCloudError("Не удалось проверить видео перед подготовкой MP4") from None
    if (not {"mov", "mp4"}.intersection(media.container.split(","))
            or media.video_codec != "h264" or (media.has_audio and media.audio_codec != "aac")):
        raise VMOSCloudError("Видео требует обработки в H.264/AAC перед публикацией")
    target = None
    committing = False
    try:
        async with SessionMaker() as session:
            post = await session.get(Post, post_id)
            if post is None or str(post.account_id) != str(account_id):
                raise VMOSCloudError("Не удалось подтвердить видео публикации")
            video = await session.scalar(select(Video).where(Video.id == post.video_id).with_for_update())
            if video is None or not video.processed_path or video.status.value != "ready":
                raise VMOSCloudError("Готовое видео публикации не найдено")
            current = storage.path(video.processed_path)
            # Another account can share this Video and have remuxed it first.
            if await is_mp4_video(current):
                return current
            if current.resolve() != path.resolve():
                raise VMOSCloudError("Видео публикации изменилось во время подготовки")
            key = f"processed-videos/{video.id}/publication-{uuid.uuid4().hex}.mp4"
            target = storage.path(key)
            target.parent.mkdir(parents=True, exist_ok=True)
            await ff.run([ff.ffmpeg_bin(), "-v", "error", "-i", str(current),
                "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", "-movflags", "+faststart",
                "-f", "mp4", "-n", str(target)], timeout=180, what="publication-remux")
            ready = await ff.probe(target)
            if (not await is_mp4_video(target) or ready.video_codec != media.video_codec
                    or ready.audio_codec != media.audio_codec
                    or (ready.width, ready.height) != (media.width, media.height)
                    or abs(ready.duration - media.duration) > 0.15):
                raise VMOSCloudError("Подготовленный MP4 не прошёл проверку")
            video.structure_json = {**(video.structure_json or {}), "publication_media": {
                "original_processed_path": video.processed_path, "normalized_path": key, "method": "REMUX_COPY"}}
            video.processed_path = key
            committing = True
            await session.commit()
            return target
    except BaseException as exc:
        if target is not None and not committing:
            target.unlink(missing_ok=True)
        if isinstance(exc, ff.FfmpegError):
            raise VMOSCloudError("Не удалось подготовить MP4. Исходное видео сохранено") from None
        raise
