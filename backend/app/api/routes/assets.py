"""Картинки-ассеты для наложения на кадр: логотипы, водяные знаки, баннеры.

Свой роутер, а не ручка внутри `/videos`: у ассета своё время жизни. Логотип
бренда загружается один раз и переживает десятки проектов, тогда как всё в
`/videos` привязано к конкретной загрузке ролика.

Проверка формата идёт через ffprobe, а не по расширению и не по `Content-Type`:
и то и другое присылает клиент. Переименованный в `.png` текстовый файл дошёл
бы до монтажа и уронил бы уже его — там, где пользователь не поймёт причину.
"""

import asyncio
import uuid
from pathlib import Path

from fastapi import APIRouter, File, Form, Query, Response, UploadFile, status
from sqlalchemy import select

from app.api.deps import CurrentUser, SessionDep
from app.core.config import settings
from app.core.errors import Invalid, NotFound
from app.db.models import OverlayAsset, Video
from app.schemas.projects import OverlayAssetOut
from app.services import ffmpeg as ff
from app.services.storage import OVERLAY_BUCKET, TooLarge, new_key, save_limited, storage

router = APIRouter(prefix="/overlay-assets", tags=["overlay-assets"])

ALLOWED_SUFFIXES = {".png", ".jpg", ".jpeg"}
# Как эти форматы называет ffprobe. jpeg он показывает как `mjpeg` —
# покадровый кодек, которым закодирован единственный кадр картинки.
ALLOWED_CODECS = {"png", "mjpeg"}


def _out(asset: OverlayAsset) -> OverlayAssetOut:
    return OverlayAssetOut(
        id=str(asset.id),
        file_name=asset.filename,
        width=asset.width,
        height=asset.height,
        size_mb=asset.size_mb,
        project_id=str(asset.video_id) if asset.video_id else None,
    )


@router.post("", response_model=OverlayAssetOut, status_code=status.HTTP_201_CREATED)
async def upload_asset(
    user: CurrentUser,
    session: SessionDep,
    file: UploadFile = File(...),
    # Наружу API говорит на camelCase (см. `schemas/common.CamelModel`), и
    # поля формы — не исключение.
    project_id: str | None = Form(None, alias="projectId"),
) -> OverlayAssetOut:
    """Принять картинку и вернуть `asset_id` для `structure_json["overlays"]`.

    `project_id` необязателен: без него ассет общий для всех проектов
    пользователя, с ним — привязан к одному и уходит вместе с ним.
    """
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in ALLOWED_SUFFIXES:
        raise Invalid(
            f"Формат {suffix or 'без расширения'} не поддерживается. "
            f"Допустимые: {', '.join(sorted(ALLOWED_SUFFIXES))}",
            "UNSUPPORTED_FORMAT",
        )

    video = await _own_project(session, user, project_id)

    key = new_key(user.id, file.filename or "overlay.png", prefix=OVERLAY_BUCKET)
    limit = settings.max_asset_mb * 1024 * 1024
    try:
        size_bytes = await asyncio.to_thread(save_limited, file.file, key, limit)
    except TooLarge:
        raise Invalid(
            f"Файл больше {settings.max_asset_mb} МБ", "FILE_TOO_LARGE"
        ) from None

    # Содержимое проверяем уже на диске: чтобы отличить картинку от файла с
    # картиночным расширением, её надо прочитать, а не поверить заголовку.
    media = await ff.probe(storage.path(key))
    if media.video_codec not in ALLOWED_CODECS or not (media.width and media.height):
        storage.delete(key)
        raise Invalid(
            "Файл не похож на картинку: прочитать его как PNG или JPEG не удалось",
            "UNSUPPORTED_FORMAT",
        )

    asset = OverlayAsset(
        user_id=user.id,
        video_id=video.id if video else None,
        storage_key=key,
        filename=file.filename or Path(key).name,
        image_codec=media.video_codec,
        width=media.width,
        height=media.height,
        size_mb=round(size_bytes / (1024 * 1024), 3),
    )
    session.add(asset)
    await session.commit()
    return _out(asset)


@router.get("", response_model=list[OverlayAssetOut])
async def list_assets(
    user: CurrentUser,
    session: SessionDep,
    project_id: str | None = Query(None, alias="projectId"),
) -> list[OverlayAssetOut]:
    """Ассеты пользователя. С `project_id` — общие плюс закреплённые за ним.

    Общие показываются всегда: логотип, загруженный в одном проекте, должен
    предлагаться и в следующем, иначе его пришлось бы грузить заново.
    """
    query = select(OverlayAsset).where(OverlayAsset.user_id == user.id)
    if project_id is not None:
        video = await _own_project(session, user, project_id)
        query = query.where(
            OverlayAsset.video_id.is_(None) | (OverlayAsset.video_id == video.id)
        )
    query = query.order_by(OverlayAsset.created_at.desc())
    return [_out(asset) for asset in await session.scalars(query)]


@router.delete("/{asset_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_asset(asset_id: str, user: CurrentUser, session: SessionDep) -> Response:
    """Удалить ассет вместе с файлом.

    Ссылки на него в `structure_json` не вычищаем: они разбросаны по проектам,
    а монтаж с пропавшей картинкой и так остановится внятной ошибкой — лучше
    так, чем молча переписывать чужие структуры.
    """
    asset = await _own_asset(session, user, asset_id)
    key = asset.storage_key
    await session.delete(asset)
    await session.commit()
    storage.delete(key)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def _own_project(session: SessionDep, user, project_id: str | None) -> Video | None:
    if not project_id:
        return None
    try:
        numeric = int(project_id)
    except ValueError:
        raise NotFound("Проект не найден") from None
    video = await session.get(Video, numeric)
    if video is None or video.user_id != user.id:
        raise NotFound("Проект не найден")
    return video


async def _own_asset(session: SessionDep, user, asset_id: str) -> OverlayAsset:
    try:
        key = uuid.UUID(asset_id)
    except ValueError:
        raise NotFound("Картинка не найдена") from None
    asset = await session.get(OverlayAsset, key)
    if asset is None or asset.user_id != user.id:
        raise NotFound("Картинка не найдена")
    return asset
