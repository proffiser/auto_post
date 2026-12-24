"""Проекты — строки таблицы `videos` вместе с настройками монтажа.

Отдельного раздела в ТЗ у них нет: это тот же ресурс, что `/videos`, но в том
виде, в каком его показывает интерфейс (карточка проекта, редактор сцен).
"""

import asyncio
import shutil
from uuid import UUID

from fastapi import APIRouter, Query, Response, status
from sqlalchemy import func, or_, select

from app.api.deps import CurrentUser, SessionDep
from app.core.errors import Conflict, Invalid, NotFound
from app.db.models import Post, PostStatus, StudioOutput, Template, Video, VideoStatus
from app.schemas.common import Paginated
from app.schemas.projects import (
    BulkProjectPatch,
    ProjectCreate,
    ProjectOut,
    ProjectPatch,
)
from app.services.projects import build_structure
from app.services.studio_output_deletion import delete_studio_output
from app.services.storage import new_key, storage
from app.services.tasks import enqueue, restart
from app.services.video_processing import queue_positions

router = APIRouter(prefix="/projects", tags=["projects"])

# Статусы интерфейса → статусы таблицы videos.
_STATUS_FILTER = {
    "draft": VideoStatus.uploaded,
    "processing": VideoStatus.processing,
    "ready": VideoStatus.ready,
    "error": VideoStatus.error,
    "archived": VideoStatus.archived,
}


async def _get_own(session: SessionDep, user_id: UUID, project_id: int) -> Video:
    video = await session.get(Video, project_id)
    if video is None or video.user_id != user_id:
        raise NotFound("Проект не найден")
    return video


async def _template_for(session: SessionDep, user_id: UUID, template_id: str) -> Template | None:
    """Шаблон пользователя или системный. Чужой и несуществующий → None."""
    try:
        template = await session.get(Template, UUID(template_id))
    except ValueError:
        return None
    if template is None or template.user_id not in (None, user_id):
        return None
    return template


async def _scheduled_ids(session: SessionDep, video_ids: list[int]) -> set[int]:
    """Проекты, у которых есть запланированные публикации — в интерфейсе они
    показываются статусом «scheduled»."""
    if not video_ids:
        return set()
    rows = await session.scalars(
        select(Post.video_id)
        .where(Post.video_id.in_(video_ids), Post.status == PostStatus.scheduled)
        .distinct()
    )
    return set(rows)


@router.get("", response_model=Paginated[ProjectOut])
async def list_projects(
    user: CurrentUser,
    session: SessionDep,
    search: str = "",
    status_filter: str = Query("all", alias="status"),
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=500),
) -> Paginated[ProjectOut]:
    query = select(Video).where(Video.user_id == user.id)

    if search.strip():
        pattern = f"%{search.strip().lower()}%"
        query = query.where(
            or_(
                func.lower(Video.name).like(pattern),
                func.lower(Video.description).like(pattern),
            )
        )

    scheduled_only = status_filter == "scheduled"
    if status_filter in _STATUS_FILTER:
        query = query.where(Video.status == _STATUS_FILTER[status_filter])
    elif scheduled_only:
        query = query.where(
            Video.status == VideoStatus.ready,
            Video.id.in_(select(Post.video_id).where(Post.status == PostStatus.scheduled)),
        )

    total = await session.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = list(
        await session.scalars(
            query.order_by(Video.created_at.desc())
            .offset((page - 1) * per_page)
            .limit(per_page)
        )
    )
    scheduled = await _scheduled_ids(session, [v.id for v in rows])
    очередь = await queue_positions(session, [v.id for v in rows])

    return Paginated[ProjectOut](
        items=[
            ProjectOut.of(
                v,
                has_scheduled_posts=v.id in scheduled,
                queue_position=очередь.get(v.id),
            )
            for v in rows
        ],
        total=total,
        page=page,
        per_page=per_page,
    )


@router.get("/{project_id}", response_model=ProjectOut)
async def get_project(project_id: int, user: CurrentUser, session: SessionDep) -> ProjectOut:
    video = await _get_own(session, user.id, project_id)
    scheduled = await _scheduled_ids(session, [video.id])
    очередь = await queue_positions(session, [video.id])
    return ProjectOut.of(
        video,
        has_scheduled_posts=bool(scheduled),
        queue_position=очередь.get(video.id),
    )


@router.post("", response_model=ProjectOut, status_code=status.HTTP_201_CREATED)
async def create_project(
    payload: ProjectCreate, user: CurrentUser, session: SessionDep
) -> ProjectOut:
    """Превратить загруженный файл в проект и отправить его на монтаж.

    Файл к этому моменту уже лежит в хранилище: мастер сначала зовёт
    `/videos/upload`. Связываем по `videoId` из ответа загрузки, а если фронтенд
    его не передал — по имени файла берём последнюю незанятую загрузку.
    """
    video = None
    if payload.video_id:
        try:
            video = await _get_own(session, user.id, int(payload.video_id))
        except ValueError as e:
            raise Invalid("videoId должен быть числом", "INVALID_VIDEO_ID") from e
    elif payload.source_file_name:
        video = await session.scalar(
            select(Video)
            .where(
                Video.user_id == user.id,
                Video.source_filename == payload.source_file_name,
                Video.status == VideoStatus.uploaded,
                Video.name == "",
            )
            .order_by(Video.created_at.desc())
            .limit(1)
        )

    if video is None:
        raise Invalid(
            "Не найдена загрузка для проекта — сначала отправьте файл на /videos/upload",
            "UPLOAD_NOT_FOUND",
        )

    template = (
        await _template_for(session, user.id, payload.template_id)
        if payload.template_id
        else None
    )

    template_span = 0.0
    if template:
        template_span = max(
            (float(f.get("end_sec", 0)) for f in template.structure_json.get("fragments", [])),
            default=0.0,
        )
    duration = payload.duration_sec or video.duration_sec or template_span

    video.name = payload.name.strip()
    video.description = payload.description
    video.template_id = template.id if template else None
    video.account_id = UUID(payload.account_id) if payload.account_id else None
    video.duration_sec = duration
    structure = build_structure(template, duration, video.name)
    if payload.audio is not None:
        # Мастер выбирает музыку, озвучку и субтитры до запуска монтажа —
        # принимаем их здесь же, иначе сборка стартует со значениями шаблона.
        structure["audio"] = payload.audio.model_dump(by_alias=True)
    video.structure_json = structure
    if payload.source_size_mb and not video.source_size_mb:
        video.source_size_mb = payload.source_size_mb
    # Режим приходит из мастера: «опубликовать как есть» или «смонтировать».
    # Пишем его в строку, а не в параметры задачи, — причины у `ProcessMode`.
    video.process_mode = payload.process_mode
    video.status = VideoStatus.processing
    video.progress = 0
    await session.commit()

    await enqueue("video_processing", video_id=video.id)
    return ProjectOut.of(video)


@router.patch("/bulk", response_model=list[ProjectOut])
async def update_projects(
    payload: BulkProjectPatch, user: CurrentUser, session: SessionDep
) -> list[ProjectOut]:
    """Одна правка на несколько проектов (ТЗ 6.2).

    Смена шаблона пересобирает сцены заново — тайминги и надписи берутся из
    нового шаблона, поэтому ручные правки сцен при этом теряются. Остальные
    поля просто перезаписываются.
    """
    try:
        ids = [int(project_id) for project_id in payload.project_ids]
    except ValueError as e:
        raise Invalid("projectIds должны быть числами", "INVALID_PROJECT_ID") from e

    videos = list(
        await session.scalars(
            select(Video).where(Video.id.in_(ids), Video.user_id == user.id)
        )
    )
    missing = set(ids) - {video.id for video in videos}
    if missing:
        raise NotFound(f"Проекты не найдены: {', '.join(str(i) for i in sorted(missing))}")

    template: Template | None = None
    if payload.template_id:
        template = await _template_for(session, user.id, payload.template_id)
        if template is None:
            raise NotFound("Шаблон не найден")

    for video in videos:
        structure = dict(video.structure_json or {})
        if template is not None:
            rebuilt = build_structure(template, video.duration_sec, video.name)
            # Подпись и хештеги из шаблона не навязываем: их могли править
            # руками, а явные поля запроса всё равно перекроют.
            rebuilt["caption"] = structure.get("caption", rebuilt["caption"])
            rebuilt["hashtags"] = structure.get("hashtags", rebuilt["hashtags"])
            rebuilt["variables"] = structure.get("variables", {})
            for field in ("studioOutputId", "requiredHashtags", "minDurationSec"):
                if field in structure:
                    rebuilt[field] = structure[field]
            structure = rebuilt
            video.template_id = template.id
        if payload.caption is not None:
            structure["caption"] = payload.caption
        if payload.hashtags is not None:
            structure["hashtags"] = payload.hashtags
        if payload.variables is not None:
            structure["variables"] = {str(k): str(v) for k, v in payload.variables.items()}
        if payload.audio is not None:
            structure["audio"] = payload.audio.model_dump(by_alias=True)
        if "account_id" in payload.model_fields_set:
            video.account_id = UUID(payload.account_id) if payload.account_id else None
        video.structure_json = structure

    await session.commit()
    scheduled = await _scheduled_ids(session, [video.id for video in videos])
    return [
        ProjectOut.of(video, has_scheduled_posts=video.id in scheduled) for video in videos
    ]


@router.patch("/{project_id}", response_model=ProjectOut)
async def update_project(
    project_id: int, payload: ProjectPatch, user: CurrentUser, session: SessionDep
) -> ProjectOut:
    video = await _get_own(session, user.id, project_id)
    structure = dict(video.structure_json or {})

    if payload.name is not None:
        video.name = payload.name.strip()
    if payload.description is not None:
        video.description = payload.description
    if payload.duration_sec is not None:
        video.duration_sec = payload.duration_sec
    if "account_id" in payload.model_fields_set:
        # null означает «отвязать аккаунт», а не «оставить как было».
        video.account_id = UUID(payload.account_id) if payload.account_id else None
    if payload.scenes is not None:
        structure["scenes"] = [s.model_dump(by_alias=True) for s in payload.scenes]
    if payload.overlays is not None:
        structure["overlays"] = [o.model_dump(by_alias=True) for o in payload.overlays]
    if payload.audio is not None:
        structure["audio"] = payload.audio.model_dump(by_alias=True)
    if payload.caption is not None:
        structure["caption"] = payload.caption
    if payload.hashtags is not None:
        structure["hashtags"] = payload.hashtags
    if payload.variables is not None:
        structure["variables"] = {str(k): str(v) for k, v in payload.variables.items()}

    # JSON-поле меняем присваиванием: SQLAlchemy не отслеживает правки внутри dict.
    video.structure_json = structure
    await session.commit()

    scheduled = await _scheduled_ids(session, [video.id])
    return ProjectOut.of(video, has_scheduled_posts=bool(scheduled))


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(project_id: int, user: CurrentUser, session: SessionDep) -> Response:
    """Удалить проект вместе с его файлами.

    Файл сносится только если на него не ссылается никто больше. Копия проекта
    делит исходник с оригиналом, когда физически скопировать его не вышло
    (см. `duplicate_project`), и безусловное удаление уносило бы чужой файл —
    у соседней карточки оставалась бы битая ссылка.
    """
    video = await _get_own(session, user.id, project_id)
    studio_output = await session.scalar(
        select(StudioOutput).where(StudioOutput.video_id == video.id).limit(1)
    )
    if studio_output is not None:
        await delete_studio_output(session, studio_output)
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    keys = [k for k in (video.source_path, video.processed_path) if k]
    await session.delete(video)
    await session.commit()

    for key in keys:
        занят = await session.scalar(
            select(Video.id)
            .where((Video.source_path == key) | (Video.processed_path == key))
            .limit(1)
        )
        if занят is None:
            storage.delete(key)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{project_id}/duplicate", response_model=ProjectOut, status_code=status.HTTP_201_CREATED)
async def duplicate_project(project_id: int, user: CurrentUser, session: SessionDep) -> ProjectOut:
    source = await _get_own(session, user.id, project_id)
    if not source.source_path or not storage.exists(source.source_path):
        raise Conflict("Исходный файл уже удалён. Загрузите его снова, чтобы создать копию.", "SOURCE_FILE_REMOVED")

    # Копию делаем и на диске: иначе удаление одного проекта унесёт файл второго.
    copy_key = source.source_path
    if source.source_path and storage.exists(source.source_path):
        copy_key = new_key(user.id, source.source_filename or "video.mp4")
        await asyncio.to_thread(
            shutil.copyfile, storage.path(source.source_path), _prepared(copy_key)
        )

    copy = Video(
        user_id=user.id,
        account_id=source.account_id,
        template_id=source.template_id,
        name=f"{source.name} (копия)",
        description=source.description,
        source_path=copy_key,
        source_filename=source.source_filename,
        source_size_mb=source.source_size_mb,
        duration_sec=source.duration_sec,
        status=VideoStatus.uploaded,
        structure_json=dict(source.structure_json or {}),
    )
    session.add(copy)
    await session.commit()
    return ProjectOut.of(copy)


def _prepared(key: str):
    """Путь в хранилище с созданной родительской папкой."""
    target = storage.path(key)
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


@router.post("/{project_id}/process", response_model=ProjectOut)
async def process_project(project_id: int, user: CurrentUser, session: SessionDep) -> ProjectOut:
    """Перезапуск монтажа (ТЗ 2.1)."""
    video = await _get_own(session, user.id, project_id)
    if not video.source_path or not storage.exists(video.source_path):
        raise Conflict("Исходный файл уже удалён. Загрузите его снова для монтажа.", "SOURCE_FILE_REMOVED")
    video.status = VideoStatus.processing
    video.progress = 0
    video.error_message = None
    video.processed_path = None
    await session.commit()

    # Именно restart: пользователь просит пересобрать с новыми настройками,
    # и незаконченный прогон со старыми должен уступить место.
    await restart("video_processing", video_id=video.id)
    return ProjectOut.of(video)
