"""Задача монтажа (ТЗ 1.2, тип `video_processing`).

Ведёт статус и прогресс проекта, зовёт нужный маршрут обработки из Фазы 2,
пишет результат в хранилище и уведомляет пользователя. Сам ffmpeg-конвейер
живёт в `composer.py`.

Маршрут выбирается по `videos.process_mode`: `full` — полный монтаж по
структуре проекта, `base` — только приведение к формату Reels. Читаем именно
колонку, а не параметр задачи: сюда попадают и заявки от `scan_pending_videos`,
которые несут один `video_id` (см. комментарий у `ProcessMode`).
"""

import asyncio
import os
import shutil
import uuid
from pathlib import Path

from sqlalchemy import select, update

from app.core.logging import db_log
from app.db.base import SessionMaker
from app.db.models import (
    Account,
    NotificationKind,
    OverlayAsset,
    ProcessMode,
    Video,
    VideoStatus,
)
from app.services import ffmpeg as ff
from app.services import image_overlays
from app.services import templating
from app.services.composer import ComposeError, compose_video, process_base
from app.services.notifications import notify
from app.services.storage import processed_key, storage
from app.services.tasks import enqueue, task

MODULE = "video_processing"

# Сколько монтажей идёт одновременно. Один — не перестраховка: нарезка
# перекодирует ролик целиком, и на четырёх ядрах пять параллельных проходов
# не ускоряют работу, а растягивают каждый впятеро, пробивая таймауты.
# Замерено на боевом сервере: при пяти задачах load average доходил до 22.
MAX_PARALLEL = max(1, int(os.getenv("VIDEO_RENDER_CONCURRENCY", os.getenv("MONTAGE_PARALLEL", "1"))))

# Семафор заводится под текущий цикл событий, а не один раз на импорте.
# `asyncio.Semaphore` привязывается к циклу в момент первого ожидания и потом
# отвергает чужой: «is bound to a different event loop». В бою цикл один и
# разницы нет, но каждый тест поднимает свой — и второй же ожидающий монтаж
# падал бы с этой ошибкой вместо того, чтобы честно встать в очередь.
_montage_slot: asyncio.Semaphore | None = None
_montage_loop: asyncio.AbstractEventLoop | None = None


def montage_slot() -> asyncio.Semaphore:
    """Очередь на монтаж текущего цикла событий."""
    global _montage_slot, _montage_loop
    loop = asyncio.get_running_loop()
    if _montage_slot is None or _montage_loop is not loop:
        _montage_slot = asyncio.Semaphore(MAX_PARALLEL)
        _montage_loop = loop
    return _montage_slot

# Ступени `progress`, по которым читается состояние очереди. Отдельного
# статуса под ожидание нет сознательно: `VideoStatus` уходит в API и в
# интерфейс, и новое значение пришлось бы разбирать во всех ветках, а здесь
# нужно различить два момента внутри одной обработки.
#
# 0 — заявка записана, её ещё не подобрал воркер (`scan_pending_videos`);
# 1 — подобрана, стоит в очереди за слотом монтажа;
# 5 и выше — слот получен, идёт работа.
#
# Почему не счётчик в памяти: при раздельном деплое (ТЗ 7.2) семафор живёт в
# процессе `poster`, а на запросы отвечает `app` — заглянуть в чужую память он
# не может. Очередь обязана читаться из базы.
ЗАЯВКА = 0
ПОДОБРАНО = 1
РАБОТА = 5
# Ступени, на которых ролик ещё не занял слот, — по ним считается очередь.
В_ОЧЕРЕДИ = (ЗАЯВКА, ПОДОБРАНО)


@task("video_processing")
async def process_video(video_id: int) -> None:
    async with SessionMaker() as session:
        video = await session.scalar(select(Video).where(Video.id == video_id))
        if video is None:
            await db_log(session, "WARNING", MODULE, f"Видео {video_id} не найдено")
            await session.commit()
            return

        # Идемпотентность: готовый проект повторным запуском не пересобираем.
        if video.status is VideoStatus.ready and video.processed_path:
            return

        video.status = VideoStatus.processing
        # Единица, а не пятёрка: до захвата слота работа ещё не началась.
        # Ступени прогресса читаются как состояние очереди (см. `В_ОЧЕРЕДИ`):
        # 0 — заявка не подобрана, 1 — подобрана и ждёт слот, дальше — работа.
        # Пятёрку ставит сам монтаж, уже внутри `_montage_slot`.
        video.progress = ПОДОБРАНО
        video.error_message = None
        structure = dict(video.structure_json or {})
        source_key = video.source_path
        name = video.name
        mode = video.process_mode
        # Надписи на видео умеют переменные (ТЗ 6.3). Имя аккаунта берём, если
        # проект к нему привязан; иначе оно подставится пустой строкой.
        account_login = None
        if video.account_id is not None:
            account = await session.get(Account, video.account_id)
            account_login = account.login if account else None
        variables = templating.collect(
            structure, project_name=name, account_login=account_login
        )
        assets = await _collect_assets(session, structure, video.user_id)
        await session.commit()

    target_key = processed_key(source_key, video_id)

    async def report(value: int) -> None:
        """Прогресс монтажа — его показывает карточка проекта."""
        async with SessionMaker() as progress_session:
            item = await progress_session.get(Video, video_id)
            if item is not None and item.status is VideoStatus.processing:
                item.progress = value
                await progress_session.commit()

    try:
        if not ff.ffmpeg_available():
            raise ComposeError(
                "ffmpeg не найден. Установите его (winget install Gyan.FFmpeg) "
                "или укажите путь в FFMPEG_PATH"
            )

        target = storage.path(target_key)
        workdir = target.parent / f".work_{video_id}"
        # Очередь на монтаж: ждём свободный слот, а не лезем кодировать вместе
        # со всеми. Ожидание здесь дешевле, чем пять проходов наперегонки.
        async with montage_slot():
            # Слот наш — с этого момента ролик считается работающим, а не
            # стоящим в очереди.
            await report(РАБОТА)
            if mode is ProcessMode.base:
                await process_base(
                    source_path=storage.path(source_key),
                    target_path=target,
                    workdir=workdir,
                    progress=report,
                    structure=structure,
                    assets=assets,
                )
            else:
                await compose_video(
                    source_path=storage.path(source_key),
                    structure=structure,
                    target_path=target,
                    workdir=workdir,
                    progress=report,
                    variables=variables,
                )
        info = await ff.probe(target)

        async with SessionMaker() as session:
            video = await session.get(Video, video_id)
            if video is None:
                storage.delete(target_key)
                return
            video.processed_path = target_key
            video.status = VideoStatus.ready
            video.progress = 100
            if info.duration:
                video.duration_sec = round(info.duration, 2)
            await notify(
                session,
                video.user_id,
                NotificationKind.success,
                "Ролик обработан" if mode is ProcessMode.base else "Проект смонтирован",
                f"«{video.name}» готов к публикации: {info.resolution}, "
                f"{info.duration:.0f} с, {info.size_mb:.1f} МБ.",
            )
            await db_log(
                session, "INFO", MODULE,
                f"Видео {video_id} обработано ({mode.value}) → {target_key}",
            )
            await session.commit()

    except Exception as exc:
        message = str(exc)
        _cleanup(target_key, video_id)
        async with SessionMaker() as session:
            video = await session.get(Video, video_id)
            if video is not None:
                video.status = VideoStatus.error
                video.error_message = message
                video.progress = 0
                await notify(
                    session,
                    video.user_id,
                    NotificationKind.error,
                    "Обработка не удалась",
                    f"«{name}»: {message}",
                )
            await db_log(session, "ERROR", MODULE, f"Видео {video_id}: {message}")
            await session.commit()
        raise


async def _collect_assets(
    session, structure: dict, user_id
) -> dict[str, image_overlays.Asset]:
    """Картинки-оверлеи проекта: `asset_id` из структуры → файл в хранилище.

    Разбираем здесь, а не в `composer`: сборка ролика в базу не ходит, ей
    отдают готовые пути — тем же приёмом, что и `variables`.

    И здесь же единственное место, где проверяется владелец. `asset_id` лежит
    в `structure_json`, то есть приходит от клиента и ничем не подтверждён;
    выборка ограничена ассетами хозяина проекта, поэтому чужая картинка просто
    не найдётся, а `image_overlays.plan` превратит это в внятную ошибку вместо
    тихого наложения чужого логотипа.
    """
    wanted = {overlay.asset_id for overlay in image_overlays.from_structure(structure)}
    if not wanted:
        return {}

    ids = []
    for raw in wanted:
        try:
            ids.append(uuid.UUID(raw))
        except ValueError:
            # Не UUID — искать нечего; ошибку выдаст `plan`, когда не найдёт.
            continue
    if not ids:
        return {}

    rows = await session.scalars(
        select(OverlayAsset).where(
            OverlayAsset.user_id == user_id, OverlayAsset.id.in_(ids)
        )
    )

    resolved: dict[str, image_overlays.Asset] = {}
    for row in rows:
        try:
            path = storage.path(row.storage_key)
        except ValueError:
            continue
        resolved[str(row.id)] = image_overlays.Asset(
            path=path, width=row.width, height=row.height
        )
    return resolved


def _cleanup(key: str, video_id: int) -> None:
    """Убрать недоделанный результат и рабочую папку ЭТОГО монтажа.

    Именно этого, а не всех подряд. Раньше здесь стоял
    `target.parent.glob(".work_*")`, и падение одного проекта сносило рабочие
    папки всех остальных — они лежат в одном каталоге. При одновременном
    монтаже это давало лавину: один сбой ронял соседей, их уборка роняла
    следующих. Поймано на боевом сервере 08.09.2026, когда пять роликов
    монтировались параллельно.
    """
    try:
        target = storage.path(key)
    except ValueError:
        return
    target.unlink(missing_ok=True)
    shutil.rmtree(target.parent / f".work_{video_id}", ignore_errors=True)


def cleanup_workdirs(root: Path) -> int:
    """Удалить рабочие папки, оставшиеся после аварийной остановки процесса."""
    removed = 0
    for work in root.rglob(".work_*"):
        if work.is_dir():
            shutil.rmtree(work, ignore_errors=True)
            removed += 1
    return removed


async def queue_positions(session, video_ids: list[int]) -> dict[int, int]:
    """Место в очереди на монтаж для перечисленных проектов.

    Очередь общая на весь воркер, а не на пользователя: слот один, и проект
    ждёт всех, кто встал раньше, чьи бы они ни были. Показывать место внутри
    своих проектов значило бы обещать срок, которого не будет.

    Наружу уходит только номер — ни чужих имён, ни идентификаторов.
    """
    if not video_ids:
        return {}
    ожидают = list(
        await session.scalars(
            select(Video.id)
            .where(
                Video.status == VideoStatus.processing,
                Video.progress.in_(В_ОЧЕРЕДИ),
            )
            .order_by(Video.created_at, Video.id)
        )
    )
    место = {vid: номер for номер, vid in enumerate(ожидают, start=1)}
    return {vid: место[vid] for vid in video_ids if vid in место}


async def scan_pending_videos() -> int:
    """Забрать проекты, поставленные на монтаж другим процессом (ТЗ 7.2).

    Сервис `app` только записывает `status=processing, progress=0` и идёт
    дальше — саму сборку делает `poster`. Здесь он и подбирает такие строки.

    Заявка снимается атомарным UPDATE по `progress = 0`: два процесса не
    возьмут один проект. Проект, брошенный на середине (progress > 0 после
    аварийной остановки), сюда не попадёт — его перезапускает владелец
    кнопкой, чтобы мы не начали второй рендер поверх живого.
    """
    async with SessionMaker() as session:
        pending = list(
            await session.scalars(
                select(Video.id)
                .where(Video.status == VideoStatus.processing, Video.progress == ЗАЯВКА)
                .limit(10)
            )
        )
        claimed: list[int] = []
        for video_id in pending:
            result = await session.execute(
                update(Video)
                .where(Video.id == video_id, Video.progress == ЗАЯВКА)
                .values(progress=ПОДОБРАНО)
            )
            if result.rowcount:
                claimed.append(video_id)
        await session.commit()

    for video_id in claimed:
        await enqueue("video_processing", video_id=video_id)
    return len(claimed)
