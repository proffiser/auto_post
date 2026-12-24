"""Удаление файлов после монтажа и подтверждённой публикации.

Строки videos/posts остаются в БД: они нужны истории и сбору метрик. Исходник
обычного проекта больше не нужен после успешного монтажа. Готовый файл можно
удалить лишь после выхода всех публикаций, которым он назначен.
"""

from datetime import UTC, datetime, timedelta

from loguru import logger
from sqlalchemy import func, or_, select

from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import MediaAsset, Post, PostStatus, StudioOutput, Video, VideoStatus
from app.services.storage import RAW_BUCKET, storage


async def cleanup_ready_sources() -> int:
    """Освободить исходники, когда все проекты на данном файле уже готовы."""
    async with SessionMaker() as session:
        keys = list(await session.scalars(
            select(Video.source_path).where(
                Video.source_path.like(f"{RAW_BUCKET}/%"),
                Video.status == VideoStatus.ready,
                Video.processed_path.is_not(None),
            ).distinct()
        ))
        removed = 0
        for key in keys:
            if not storage.exists(key):
                continue
            references = list(await session.scalars(select(Video).where(Video.source_path == key)))
            if any(
                video.status is not VideoStatus.ready
                or not video.processed_path
                or not storage.exists(video.processed_path)
                for video in references
            ):
                continue
            # Studio assets are reusable. They are not owned by a legacy Video.
            if await session.scalar(select(MediaAsset.id).where(MediaAsset.source_path == key).limit(1)):
                continue
            if await session.scalar(select(StudioOutput.id).where(StudioOutput.output_path == key).limit(1)):
                continue
            try:
                storage.delete(key)
                removed += 1
            except OSError as exc:
                logger.bind(module="video_retention").warning("Не удалось удалить исходник {}: {}", key, exc)
        return removed


async def cleanup_published_videos(limit: int = 200, *, now: datetime | None = None) -> int:
    """Удалить готовый файл, когда все связанные посты подтверждённо вышли.

Не трогаем failed/cancelled: их можно вернуть в очередь. Не трогаем результаты
Студии и файлы медиатеки: они предназначены для повторного использования.
    """
    now = now or datetime.now(UTC)
    cutoff = now - timedelta(hours=settings.video_delete_after_publish_hours)
    async with SessionMaker() as session:
        ids = list(await session.scalars(select(Video.id).where(
            Video.status == VideoStatus.ready,
            Video.processed_path.is_not(None),
            Video.id.in_(select(Post.video_id).where(Post.status == PostStatus.published)),
            Video.id.not_in(select(Post.video_id).where(or_(
                Post.status != PostStatus.published,
                Post.post_url.is_(None),
                Post.post_url == "",
            ))),
            Video.id.not_in(select(Post.video_id).where(
                func.coalesce(Post.actual_time, Post.scheduled_time) > cutoff,
            )),
        ).limit(limit)))
    removed = 0
    for video_id in ids:
        async with SessionMaker() as session:
            video = await session.scalar(select(Video).where(Video.id == video_id).with_for_update())
            if video is None or video.status is not VideoStatus.ready or not video.processed_path:
                continue
            path = video.processed_path
            posts = list(await session.scalars(select(Post).where(Post.video_id == video_id)))
            if not posts or any(post.status is not PostStatus.published or not post.post_url for post in posts):
                continue
            from app.services.phone_media_retention import server_cleanup_allowed
            if not server_cleanup_allowed(posts):
                continue
            last_post = await session.scalar(select(func.max(func.coalesce(Post.actual_time, Post.scheduled_time))).where(
                Post.video_id == video_id,
            ))
            if last_post is None:
                continue
            last_post = last_post if last_post.tzinfo else last_post.replace(tzinfo=UTC)
            if last_post > cutoff:
                continue
            if video.source_path == path:
                continue
            if await session.scalar(select(StudioOutput.id).where(
                or_(StudioOutput.video_id == video_id, StudioOutput.output_path == path),
            ).limit(1)):
                continue
            if await session.scalar(select(MediaAsset.id).where(MediaAsset.source_path == path).limit(1)):
                continue
            if await session.scalar(select(Video.id).where(
                Video.id != video_id,
                or_(Video.source_path == path, Video.processed_path == path),
            ).limit(1)):
                continue
            try:
                storage.delete(path)
            except OSError as exc:
                logger.bind(module="video_retention").warning("Не удалось удалить готовый ролик {}: {}", video_id, exc)
                continue
            video.processed_path = None
            video.status = VideoStatus.archived
            await session.commit()
            removed += 1
    return removed


async def cleanup_video_storage() -> None:
    sources = await cleanup_ready_sources()
    published = await cleanup_published_videos()
    if sources or published:
        logger.bind(module="video_retention").info(
            "Удалено исходников: {}, опубликованных роликов: {}", sources, published,
        )
