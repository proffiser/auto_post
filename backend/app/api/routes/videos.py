"""Загрузка и обработка видео (ТЗ 1.3 /videos/*)."""

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

from fastapi import APIRouter, File, Query, UploadFile, status
from fastapi.responses import FileResponse

from app.api.deps import CurrentUser, SessionDep
from app.core.config import settings
from app.core.errors import Invalid, NotFound
from app.db.models import ProcessMode, Video, VideoStatus
from app.schemas.projects import ProcessRequest, UploadResult, VideoStatusOut
from app.services.storage import TooLarge, new_key, save_limited, storage
from app.services.tasks import restart

router = APIRouter(prefix="/videos", tags=["videos"])

ALLOWED_SUFFIXES = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}


def _probe(path: Path) -> tuple[float, str]:
    """Длительность и формат ролика через ffprobe.

    ffprobe ставится вместе с ffmpeg и обязателен для Фазы 2; если его ещё нет,
    возвращаем нули — загрузка от этого не ломается, длительность потом
    уточнит монтаж.
    """
    exe = shutil.which("ffprobe")
    if not exe:
        return 0.0, path.suffix.lstrip(".").upper()

    try:
        raw = subprocess.run(
            [
                exe,
                "-v", "error",
                "-select_streams", "v:0",
                "-show_entries", "format=duration:stream=width,height",
                "-of", "json",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        ).stdout
        data = json.loads(raw)
        duration = float(data.get("format", {}).get("duration", 0) or 0)
        stream = (data.get("streams") or [{}])[0]
        size = f"{stream.get('width', '?')}×{stream.get('height', '?')}"
        return round(duration, 2), f"{path.suffix.lstrip('.').upper()} · {size}"
    except (subprocess.SubprocessError, ValueError, KeyError):
        return 0.0, path.suffix.lstrip(".").upper()


@router.post("/upload", response_model=UploadResult, status_code=status.HTTP_201_CREATED)
async def upload_video(
    user: CurrentUser, session: SessionDep, file: UploadFile = File(...)
) -> UploadResult:
    """Приём файла целиком (multipart).

    ТЗ 1.3 предлагает resumable-загрузку либо ограничение размера — на MVP
    выбран второй вариант: потолок MAX_UPLOAD_MB, поток пишется на диск
    кусками, целиком в память файл не поднимается.
    """
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in ALLOWED_SUFFIXES:
        raise Invalid(
            f"Формат {suffix or 'без расширения'} не поддерживается. "
            f"Допустимые: {', '.join(sorted(ALLOWED_SUFFIXES))}",
            "UNSUPPORTED_FORMAT",
        )

    limit = settings.max_upload_mb * 1024 * 1024
    if file.size and file.size > limit:
        raise Invalid(
            f"Файл больше {settings.max_upload_mb} МБ", "FILE_TOO_LARGE"
        )

    key = new_key(user.id, file.filename or "video.mp4")
    try:
        # Заголовок выше — быстрый отказ, а настоящий предел держит запись:
        # `Content-Length` присылает клиент, и совпадать с потоком он не обязан.
        size_bytes = await asyncio.to_thread(save_limited, file.file, key, limit)
    except TooLarge:
        raise Invalid(
            f"Файл больше {settings.max_upload_mb} МБ", "FILE_TOO_LARGE"
        ) from None

    path = storage.path(key)
    duration, fmt = await asyncio.to_thread(_probe, path)

    video = Video(
        user_id=user.id,
        source_path=key,
        source_filename=file.filename or path.name,
        source_size_mb=round(size_bytes / (1024 * 1024), 3),
        duration_sec=duration,
        status=VideoStatus.uploaded,
    )
    session.add(video)
    await session.commit()

    return UploadResult(
        id=str(video.id),
        file_name=video.source_filename,
        size_mb=video.source_size_mb,
        duration_sec=duration,
        format=fmt,
    )


async def _get_own_video(session: SessionDep, user, video_id: int) -> Video:
    video = await session.get(Video, video_id)
    if video is None or video.user_id != user.id:
        raise NotFound("Видео не найдено")
    return video


@router.post("/{video_id}/process", response_model=VideoStatusOut)
async def process_video(
    video_id: int,
    user: CurrentUser,
    session: SessionDep,
    payload: ProcessRequest | None = None,
) -> VideoStatusOut:
    """Запустить обработку ролика: базовую или полный монтаж.

    Заявка сначала пишется в базу и только потом ставится в работу. Так надо
    из-за раздельного деплоя (ТЗ 7.2): в роли `api` фоновых задач нет, там
    `restart` ничего не запускает, и подхватить работу может только
    `scan_pending_videos` — а он ищет строки по `status=processing` и
    `progress=0`. Без этой записи кнопка в боевом compose молча ничего не
    делала бы.
    """
    video = await _get_own_video(session, user, video_id)
    if not video.source_path or not storage.exists(video.source_path):
        raise Invalid("Исходный файл уже удалён. Загрузите его снова для обработки.", "SOURCE_FILE_REMOVED")
    mode = payload.mode if payload else ProcessMode.full

    video.process_mode = mode
    video.status = VideoStatus.processing
    video.progress = 0
    video.error_message = None
    await session.commit()

    await restart("video_processing", video_id=video.id)
    return VideoStatusOut(
        id=str(video.id),
        status=VideoStatus.processing,
        progress=video.progress,
        error_message=None,
        process_mode=mode,
    )


@router.get("/{video_id}/file")
async def video_file(
    video_id: int,
    user: CurrentUser,
    session: SessionDep,
    variant: str = Query("processed", pattern="^(processed|source)$"),
) -> FileResponse:
    """Отдача файла из хранилища (ТЗ 2.3).

    Через собственный обработчик, а не StaticFiles: ключи в хранилище общие
    для всех пользователей, и права на файл надо проверять.
    """
    video = await _get_own_video(session, user, video_id)
    key = video.processed_path if variant == "processed" else video.source_path
    if not key or not storage.exists(key):
        raise NotFound(
            "Смонтированный файл ещё не готов" if variant == "processed"
            else "Исходный файл не найден"
        )
    return FileResponse(
        storage.path(key),
        media_type="video/mp4",
        filename=video.source_filename or f"{video.id}.mp4",
        # inline, а не attachment: файл открывает <video> в редакторе, и с
        # attachment браузер считает ответ загрузкой и не проигрывает его.
        content_disposition_type="inline",
    )


@router.get("/{video_id}/status", response_model=VideoStatusOut)
async def video_status(video_id: int, user: CurrentUser, session: SessionDep) -> VideoStatusOut:
    video = await _get_own_video(session, user, video_id)
    return VideoStatusOut(
        id=str(video.id),
        status=video.status,
        progress=video.progress,
        error_message=video.error_message,
        processed_path=video.processed_path,
        process_mode=video.process_mode,
    )
