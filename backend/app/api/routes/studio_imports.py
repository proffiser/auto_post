"""Import Studio sources without routing remote file bytes through the browser."""

import asyncio
import uuid
from datetime import datetime

from fastapi import APIRouter, Query, status
from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.api.deps import CurrentUser, SessionDep
from app.core.errors import Conflict, Invalid, NotFound
from app.db.models import (
    ImportJob, ImportSourceType, ImportStatus, MediaAsset, StudioProject,
    StudioProjectAsset, utcnow,
)
from app.schemas.common import CamelModel
from app.services.studio_import_http import ImportDownloadError, inspect_url
from app.services.tasks import enqueue

router = APIRouter(prefix="/studio/imports", tags=["studio-imports"])
project_assets_router = APIRouter(prefix="/studio/projects", tags=["studio-imports"])


class UrlInput(CamelModel):
    url: str = Field(min_length=8, max_length=4096)


class ImportCreate(UrlInput):
    project_id: str | None = None
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=100)
    rights_confirmed: bool = False


class LibraryImport(CamelModel):
    project_id: str | None = None
    asset_ids: list[str] = Field(min_length=1, max_length=200)


class ProjectAssetsInput(CamelModel):
    asset_ids: list[str] = Field(min_length=1, max_length=200)


class ImportJobOut(CamelModel):
    id: str
    project_id: str | None
    source_type: ImportSourceType
    status: ImportStatus
    progress: int | None
    original_filename: str | None
    source_metadata_json: dict
    bytes_total: int | None
    bytes_downloaded: int | None
    media_asset_id: str | None
    error_code: str | None
    error_message: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None

    @classmethod
    def of(cls, job: ImportJob) -> "ImportJobOut":
        return cls(id=str(job.id), project_id=str(job.project_id) if job.project_id else None,
                   source_type=job.source_type, status=job.status,
                   progress=job.progress, original_filename=job.original_filename,
                   source_metadata_json=job.source_metadata_json or {}, bytes_total=job.bytes_total,
                   bytes_downloaded=job.bytes_downloaded,
                   media_asset_id=str(job.media_asset_id) if job.media_asset_id else None,
                   error_code=job.error_code, error_message=job.error_message,
                   created_at=job.created_at, started_at=job.started_at, finished_at=job.finished_at)


def _uuid(raw: str) -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise NotFound() from None


async def _project(session: SessionDep, user: CurrentUser, raw: str) -> StudioProject:
    project = await session.get(StudioProject, _uuid(raw))
    if project is None or project.user_id != user.id:
        raise NotFound("Проект Студии не найден")
    return project


async def _job(session: SessionDep, user: CurrentUser, raw: str) -> ImportJob:
    job = await session.get(ImportJob, _uuid(raw))
    if job is None or job.user_id != user.id:
        raise NotFound("Импорт не найден")
    return job


async def _inspect(url: str) -> dict:
    try:
        return await asyncio.to_thread(inspect_url, url)
    except ImportDownloadError as exc:
        raise Invalid(str(exc), exc.code) from None


@router.post("/url/inspect")
@router.post("/inspect", include_in_schema=False)
async def inspect_import(payload: UrlInput, user: CurrentUser) -> dict:
    return await _inspect(payload.url)


@router.post("/url", response_model=ImportJobOut, status_code=status.HTTP_202_ACCEPTED)
@router.post("", response_model=ImportJobOut, status_code=status.HTTP_202_ACCEPTED, include_in_schema=False)
async def create_import(payload: ImportCreate, user: CurrentUser, session: SessionDep) -> ImportJobOut:
    if not payload.rights_confirmed:
        raise Invalid("Подтвердите право использовать материал", "RIGHTS_REQUIRED")
    project = await _project(session, user, payload.project_id) if payload.project_id else None
    project_id = project.id if project else None
    if payload.idempotency_key:
        previous = await session.scalar(select(ImportJob).where(
            ImportJob.user_id == user.id, ImportJob.idempotency_key == payload.idempotency_key))
        if previous:
            if previous.source_url != payload.url or previous.project_id != project_id:
                raise Conflict("Ключ уже использован для другой ссылки", "IDEMPOTENCY_CONFLICT")
            return ImportJobOut.of(previous)
    metadata = await _inspect(payload.url)
    job = ImportJob(user_id=user.id, project_id=project_id,
                    source_type=ImportSourceType.direct_url, source_url=payload.url,
                    original_filename=metadata["filename"], source_metadata_json=metadata,
                    status=ImportStatus.queued, progress=None,
                    bytes_total=metadata["bytesTotal"], bytes_downloaded=0,
                    idempotency_key=payload.idempotency_key)
    session.add(job)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        if not payload.idempotency_key:
            raise
        previous = await session.scalar(select(ImportJob).where(
            ImportJob.user_id == user.id, ImportJob.idempotency_key == payload.idempotency_key))
        if previous and previous.source_url == payload.url and previous.project_id == project_id:
            return ImportJobOut.of(previous)
        raise Conflict("Ключ уже использован для другой ссылки", "IDEMPOTENCY_CONFLICT") from None
    await enqueue("studio_import", job_id=str(job.id))
    return ImportJobOut.of(job)


@router.get("", response_model=list[ImportJobOut])
async def list_imports(
    user: CurrentUser, session: SessionDep, project_id: str | None = None,
    status_filter: ImportStatus | None = Query(None, alias="status"),
    source_type: ImportSourceType | None = None,
) -> list[ImportJobOut]:
    query = select(ImportJob).where(ImportJob.user_id == user.id)
    if project_id:
        project = await _project(session, user, project_id)
        query = query.where(ImportJob.project_id == project.id)
    if status_filter is not None:
        query = query.where(ImportJob.status == status_filter)
    if source_type is not None:
        query = query.where(ImportJob.source_type == source_type)
    rows = await session.scalars(query.order_by(ImportJob.created_at.desc()).limit(100))
    return [ImportJobOut.of(row) for row in rows]


@router.get("/{job_id}", response_model=ImportJobOut)
async def get_import(job_id: str, user: CurrentUser, session: SessionDep) -> ImportJobOut:
    return ImportJobOut.of(await _job(session, user, job_id))


@router.post("/{job_id}/cancel", response_model=ImportJobOut)
async def cancel_import(job_id: str, user: CurrentUser, session: SessionDep) -> ImportJobOut:
    job = await _job(session, user, job_id)
    if job.status not in {ImportStatus.queued, ImportStatus.connecting, ImportStatus.downloading}:
        raise Conflict("Этот импорт уже нельзя отменить", "IMPORT_NOT_CANCELLABLE")
    job.status = ImportStatus.cancelled
    job.finished_at = utcnow()
    await session.commit()
    return ImportJobOut.of(job)


@router.post("/{job_id}/retry", response_model=ImportJobOut)
async def retry_import(job_id: str, user: CurrentUser, session: SessionDep) -> ImportJobOut:
    job = await _job(session, user, job_id)
    if job.status != ImportStatus.failed or job.media_asset_id is not None:
        raise Conflict("Повторить можно только неудачный импорт", "IMPORT_NOT_RETRYABLE")
    job.status = ImportStatus.queued
    job.progress = None
    job.bytes_downloaded = 0
    job.error_code = None
    job.error_message = None
    job.started_at = None
    job.finished_at = None
    await session.commit()
    await enqueue("studio_import", job_id=str(job.id))
    return ImportJobOut.of(job)


@router.post("/library", response_model=list[ImportJobOut])
async def import_library(payload: LibraryImport, user: CurrentUser, session: SessionDep) -> list[ImportJobOut]:
    project = await _project(session, user, payload.project_id) if payload.project_id else None
    ids = [_uuid(value) for value in payload.asset_ids]
    if len(set(ids)) != len(ids):
        raise Invalid("Файл выбран дважды", "DUPLICATE_ASSET")
    assets = list(await session.scalars(select(MediaAsset).where(MediaAsset.id.in_(ids), MediaAsset.user_id == user.id)))
    if len(assets) != len(ids):
        raise NotFound("Один из файлов медиатеки не найден")
    selected = set(await session.scalars(select(StudioProjectAsset.asset_id).where(
        StudioProjectAsset.project_id == project.id))) if project else set()
    position = await session.scalar(select(func.max(StudioProjectAsset.position)).where(
        StudioProjectAsset.project_id == project.id)) if project else None
    next_position = (position if position is not None else -1) + 1
    by_id = {asset.id: asset for asset in assets}
    jobs = []
    for identifier in ids:
        if identifier in selected:
            continue
        asset = by_id[identifier]
        if project:
            session.add(StudioProjectAsset(project_id=project.id, asset_id=asset.id, position=next_position))
        next_position += 1
        job = ImportJob(user_id=user.id, project_id=project.id if project else None,
                        source_type=ImportSourceType.media_library,
                        original_filename=asset.filename, source_metadata_json={},
                        status=ImportStatus.ready, progress=100,
                        bytes_total=asset.size_bytes, bytes_downloaded=asset.size_bytes,
                        media_asset_id=asset.id, started_at=utcnow(), finished_at=utcnow())
        session.add(job)
        jobs.append(job)
    await session.commit()
    return [ImportJobOut.of(job) for job in jobs]


@project_assets_router.post("/{project_id}/assets", response_model=list[ImportJobOut])
async def add_project_assets(project_id: str, payload: ProjectAssetsInput,
                             user: CurrentUser, session: SessionDep) -> list[ImportJobOut]:
    return await import_library(LibraryImport(project_id=project_id, asset_ids=payload.asset_ids), user, session)
