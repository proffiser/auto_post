"""Shared deletion rules for Studio outputs visible in Studio and Projects."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict
from app.db.models import Post, StudioOutput, StudioOutputStatus, StudioProject, Video
from app.services.storage import storage


async def delete_studio_output(session: AsyncSession, row: StudioOutput) -> None:
    if row.status == StudioOutputStatus.processing:
        raise Conflict("Дождитесь завершения рендера", "OUTPUT_PROCESSING")
    if row.video_id and await session.scalar(
        select(Post.id).where(Post.video_id == row.video_id).limit(1)
    ):
        raise Conflict("Ролик связан с публикацией. Сначала удалите связанную запись публикации.", "OUTPUT_SCHEDULED")

    project = await session.get(StudioProject, row.project_id)
    if project is not None:
        project.output_count = max(0, project.output_count - 1)
        if row.status == StudioOutputStatus.ready:
            project.ready_count = max(0, project.ready_count - 1)
        if row.status == StudioOutputStatus.failed:
            project.failed_count = max(0, project.failed_count - 1)

    paths = {key for key in (row.output_path, row.thumbnail_path) if key}
    video = await session.get(Video, row.video_id) if row.video_id else None
    await session.delete(row)
    if video is not None:
        await session.delete(video)
    await session.commit()
    for key in paths:
        storage.delete(key)
