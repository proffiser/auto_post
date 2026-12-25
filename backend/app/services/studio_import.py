"""One MediaAsset pipeline for Studio uploads and server-side URL imports."""

import asyncio
import mimetypes
import os
import subprocess
import threading
import time
import uuid
from pathlib import Path

from loguru import logger
from sqlalchemy import func, select

from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import (
    ImportJob, ImportStatus, MediaAsset, StudioAssetStatus, StudioAssetType,
    StudioMediaJob, StudioProject, StudioProjectAsset, utcnow,
)
from app.services import ffmpeg as ff
from app.services.storage import new_key, storage
from app.services.studio_import_http import ImportDownloadError, SUFFIX_FAMILY, download_url
from app.services.tasks import enqueue, task

IMAGE_CODECS = {"mjpeg", "png", "webp"}
IMPORT_BUCKET = "studio/assets"
TEMP_BUCKET = "studio/imports/temp"
THUMBNAIL_BUCKET = "studio/thumbnails"
_import_slot = asyncio.Semaphore(settings.import_concurrency)


def analysis_options(project: StudioProject | None) -> dict[str, bool]:
    saved = (project.settings_json or {}).get("importAnalysis") if project else None
    choices = saved if isinstance(saved, dict) else {}
    return {"thumbnail": choices.get("thumbnail", True) is not False,
            "scenes": project is not None and choices.get("scenes", True) is not False,
            "transcription": project is not None and choices.get("transcription", False) is True}


async def enqueue_auto_analysis(asset: MediaAsset, options: dict[str, bool]) -> None:
    if options["scenes"] and asset.type == StudioAssetType.video:
        try:
            await enqueue("studio_scene_detection", asset_id=str(asset.id))
        except Exception:
            logger.exception(f"Scene analysis enqueue failed for imported asset {asset.id}")
    if options["transcription"] and asset.type in {StudioAssetType.video, StudioAssetType.audio}:
        try:
            async with SessionMaker() as session:
                job = StudioMediaJob(user_id=asset.user_id, asset_id=asset.id, kind="transcript",
                                     status="queued", payload_json={}, result_json={})
                session.add(job)
                await session.commit()
            await enqueue("studio_media", job_id=str(job.id))
        except Exception:
            logger.exception(f"Transcript enqueue failed for imported asset {asset.id}")


def family_for_name(filename: str) -> str | None:
    return SUFFIX_FAMILY.get(Path(filename).suffix.lower())


def _magic_family(path: Path) -> str | None:
    head = path.open("rb").read(16)
    if head.startswith((b"MZ", b"<html", b"<!DOCTYPE", b"%PDF", b"PK\x03\x04")):
        raise ImportDownloadError("INVALID_MEDIA", "Файл не является поддерживаемым медиа")
    if head.startswith(b"\x89PNG\r\n\x1a\n") or head.startswith(b"\xff\xd8\xff") or head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "image"
    if head[4:8] == b"ftyp" or head.startswith(b"\x1a\x45\xdf\xa3") or head.startswith(b"RIFF") and head[8:12] == b"AVI ":
        return "video"
    if head.startswith(b"ID3") or head.startswith(b"RIFF") and head[8:12] == b"WAVE" or head[:2] in {b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"}:
        return "audio"
    return None


async def media_details(path: Path, filename: str, family: str) -> dict:
    magic = await asyncio.to_thread(_magic_family, path)
    if magic is not None and magic != family:
        raise ImportDownloadError("INVALID_MEDIA", "Содержимое файла не соответствует формату")
    media = await ff.probe(path)
    valid = (media.has_video if family == "video" else
             media.video_codec in IMAGE_CODECS and media.width > 0 and media.height > 0 if family == "image" else
             media.has_audio)
    if not valid:
        raise ImportDownloadError("INVALID_MEDIA", "Не удалось прочитать файл как выбранный формат")
    return {
        "mime_type": mimetypes.guess_type(filename)[0] or "application/octet-stream",
        "duration_ms": round(media.duration * 1000) if family != "image" and media.duration else None,
        "width": media.width if family != "audio" else None,
        "height": media.height if family != "audio" else None,
        "fps": media.fps if family == "video" else None,
        "metadata_json": {"videoCodec": media.video_codec, "audioCodec": media.audio_codec,
                          "container": media.container, "rotation": media.rotation,
                          "videoStreams": media.video_streams, "audioStreams": media.audio_streams},
    }


async def create_thumbnail(asset: MediaAsset) -> None:
    if asset.type != StudioAssetType.video:
        return
    source = storage.path(asset.source_path)
    key = f"{THUMBNAIL_BUCKET}/{asset.id}.jpg"
    target = storage.path(key)
    target.parent.mkdir(parents=True, exist_ok=True)
    offset = max(0.1, min((asset.duration_ms or 0) / 1000 * 0.07, 600))
    command = [ff.ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-ss", f"{offset:.2f}",
               "-i", str(source), "-frames:v", "1", "-vf", "scale=320:-2", "-q:v", "3", "-y", str(target)]
    try:
        result = await asyncio.to_thread(subprocess.run, command, capture_output=True, timeout=90)
        if result.returncode == 0 and target.exists():
            asset.metadata_json = {**(asset.metadata_json or {}), "thumbnailPath": key}
        else:
            target.unlink(missing_ok=True)
    except (OSError, subprocess.SubprocessError):
        target.unlink(missing_ok=True)


async def _attach(session, project_id: uuid.UUID | None, asset_id: uuid.UUID) -> None:
    if project_id is None:
        return
    position = await session.scalar(select(func.max(StudioProjectAsset.position)).where(
        StudioProjectAsset.project_id == project_id))
    session.add(StudioProjectAsset(project_id=project_id, asset_id=asset_id,
                                   position=(position if position is not None else -1) + 1))


async def _progress(job_id: uuid.UUID, downloaded: int, total: int | None) -> bool:
    async with SessionMaker() as session:
        job = await session.get(ImportJob, job_id)
        if job is None or job.status == ImportStatus.cancelled:
            return False
        job.status = ImportStatus.downloading
        job.bytes_downloaded = downloaded
        job.bytes_total = total
        job.progress = min(99, round(downloaded / total * 100)) if total else None
        await session.commit()
    return True


async def _video_only_import(session, job: ImportJob) -> bool:
    """Resolve current flow policy again for queued/retried external imports."""
    metadata = job.source_metadata_json or {}
    video_only = metadata.get("acquisitionMode") == "VIDEO_ONLY"
    flow_id = metadata.get("creativeFlowId")
    if not flow_id:
        return video_only
    try:
        flow_id = uuid.UUID(str(flow_id))
    except (TypeError, ValueError, AttributeError):
        raise ImportDownloadError("SOURCE_FLOW_UNAVAILABLE", "Не удалось проверить поток исходника") from None
    from app.db.auto_creative_models import CreativeFlow
    flow = await session.scalar(select(CreativeFlow).where(
        CreativeFlow.id == flow_id, CreativeFlow.user_id == job.user_id))
    if flow is None:
        raise ImportDownloadError("SOURCE_FLOW_UNAVAILABLE", "Поток исходника недоступен владельцу загрузки")
    from app.services.autopilot_config import configuration, is_autopilot, state
    if not is_autopilot(flow):
        return video_only
    try:
        design = configuration(flow).design
        if design is None:
            from app.schemas.autopilot import CampaignProfile
            design = CampaignProfile.model_validate(state(flow).get("campaignSnapshot") or {}).design
        return video_only or design.preserve_original_audio is False
    except (TypeError, ValueError, KeyError, AttributeError):
        raise ImportDownloadError("SOURCE_AUDIO_POLICY_INVALID", "Не удалось проверить настройку звука исходника") from None


async def run_import_job(job_id: str) -> None:
    identifier = uuid.UUID(job_id)
    async with _import_slot:
        async with SessionMaker() as session:
            job = await session.scalar(select(ImportJob).where(ImportJob.id == identifier).with_for_update())
            if job is None or job.status != ImportStatus.queued or not (
                job.source_type.value == "direct_url" or
                (job.source_type.value == "external_provider" and job.provider == "youtube")
            ):
                return
            job.status = ImportStatus.connecting
            job.started_at = utcnow()
            await session.commit()
            source_url, user_id, project_id = job.source_url or "", job.user_id, job.project_id
            project = await session.get(StudioProject, project_id) if project_id else None
            options = analysis_options(project)
            provider = job.provider if job.source_type.value == "external_provider" else None
            reference_id = (job.source_metadata_json or {}).get("referenceId")

        temp = storage.path(f"{TEMP_BUCKET}/{identifier}.part")
        temp.parent.mkdir(parents=True, exist_ok=True)
        cancelled = threading.Event()
        state: dict[str, int | None] = {"downloaded": 0, "total": None}
        resource_event=None;production=None

        def on_progress(downloaded: int, total: int | None) -> None:
            state["downloaded"] = downloaded
            state["total"] = total

        try:
            from app.services.resource_processing import operation_id as production_id,claim
            production=await production_id((job.source_metadata_json or {}).get('creativeFlowId'),
                (job.source_metadata_json or {}).get('productionOperationId'),owner=job.user_id)
            async with SessionMaker() as policy_session:
                job = await policy_session.get(ImportJob, identifier)
                if job is None or job.status == ImportStatus.cancelled:
                    return
                video_only = await _video_only_import(policy_session, job)
                if video_only:
                    job.source_metadata_json = {**(job.source_metadata_json or {}), "acquisitionMode": "VIDEO_ONLY"}
                    await policy_session.commit()
            if video_only and provider != "youtube":
                raise ImportDownloadError("VIDEO_ONLY_SOURCE_UNSUPPORTED",
                    "Для этого источника нельзя гарантировать получение отдельной видеодорожки без аудио")
            if production:
                resource_event,admitted=await claim(production,'SOURCE_DOWNLOAD',{
                    'downloads':1,'download_bytes':min(settings.max_upload_mb,settings.max_import_mb)*1024*1024},
                    key='download:'+str(identifier))
                if not admitted:return
            if provider == "youtube":
                from app.services.mining_download import download_youtube
                download = download_youtube
                from app.services.youtube_source_connection import for_owner
                async with SessionMaker() as source_session:
                    connection = await for_owner(source_session, user_id)
                download_options = {"video_only": True} if video_only else {}
                if connection is not None:
                    download_options["connection"] = connection
                if download_options:
                    from functools import partial
                    download = partial(download_youtube, **download_options)
            else:
                download = download_url
            transfer = asyncio.create_task(asyncio.to_thread(download, source_url, temp, cancelled, on_progress))
            while not transfer.done():
                await asyncio.sleep(0.5)
                if not await _progress(identifier, int(state["downloaded"] or 0), state["total"]):
                    cancelled.set()
            result = await transfer
            if resource_event:
                from app.services.resource_ledger import settle
                await settle(resource_event,measured={'download_bytes':result['bytesDownloaded']})
            async with SessionMaker() as session:
                job = await session.get(ImportJob, identifier)
                if job is None or job.status == ImportStatus.cancelled:
                    return
                job.status = ImportStatus.validating
                job.bytes_downloaded = result["bytesDownloaded"]
                job.bytes_total = result["bytesTotal"] or result["bytesDownloaded"]
                job.progress = 100
                await session.commit()

            filename = result["filename"]
            family = result["family"]
            details = await media_details(temp, filename, family)
            if video_only:
                metadata = details["metadata_json"]
                if (family != "video" or metadata.get("audioStreams") != 0
                        or metadata.get("audioCodec") not in {None, "", "none"}):
                    raise ImportDownloadError("VIDEO_ONLY_VALIDATION_FAILED", "Полученный файл не подтверждён как видео без аудиодорожки")
                details["metadata_json"] = {**metadata, "acquisitionMode": "VIDEO_ONLY", "originalAudioAcquired": False}
            if family == "video" and options["scenes"]:
                details["metadata_json"]["sceneDetectionStatus"] = "processing"
            quarantined=bool((job.source_metadata_json or {}).get('quarantine'))
            key = new_key(user_id, filename, prefix='studio/quarantine' if quarantined else IMPORT_BUCKET)
            target = storage.path(key)
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(temp, target)
            try:
                async with SessionMaker() as session:
                    job = await session.get(ImportJob, identifier)
                    if job is None or job.status == ImportStatus.cancelled:
                        storage.delete(key)
                        return
                    asset = MediaAsset(user_id=user_id, source_path=key, filename=filename,
                                       type=StudioAssetType(family), size_bytes=result["bytesDownloaded"],
                                       status=StudioAssetStatus.ready, tags_json=[], **details)
                    if reference_id:
                        asset.metadata_json = {**(asset.metadata_json or {}), "miningReferenceId": reference_id,
                                               "sourceUrl": source_url, "provider": provider}
                    if quarantined:
                        asset.metadata_json={**(asset.metadata_json or {}),'quarantine':True,
                            'quarantineExpiresAt':(job.source_metadata_json or {}).get('quarantineExpiresAt')}
                    session.add(asset)
                    await session.flush()
                    if options["thumbnail"]:
                        await create_thumbnail(asset)
                    await _attach(session, project_id, asset.id)
                    if reference_id and project_id:
                        target_project = await session.get(StudioProject, project_id)
                        duration = (asset.duration_ms or 0) / 1000
                        if target_project and not (target_project.settings_json or {}).get("blocks"):
                            target_project.settings_json = {**(target_project.settings_json or {}), "blocks": [{
                                "type": "video", "name": "Скачанное видео", "durationMin": duration,
                                "durationMax": duration, "sourceIds": [str(asset.id)], "trimStart": 0,
                                "sceneDetection": False, "randomFragment": False, "transition": "cut"}]}
                        from app.services.creative_mining_audit import record_event
                        record_event(session, user_id, "source_downloaded", candidate_id=uuid.UUID(reference_id),
                                     details={"assetId": str(asset.id), "projectId": str(project_id)})
                    job.media_asset_id = asset.id
                    job.original_filename = filename
                    job.source_metadata_json = {**(job.source_metadata_json or {}),
                                                "host": result["host"], "contentType": result["contentType"]}
                    if video_only:
                        job.source_metadata_json = {**job.source_metadata_json, "originalAudioAcquired": False}
                    job.status = ImportStatus.ready
                    job.finished_at = utcnow()
                    await session.commit()
                    if not quarantined:
                        await enqueue_auto_analysis(asset, options)
                    if production:
                        from app.services.resource_processing import progress
                        await progress(production,'new_sources',asset.id)
            except BaseException:
                storage.delete(key)
                raise
        except ImportDownloadError as exc:
            if resource_event:
                from app.services.resource_ledger import settle
                await settle(resource_event,status='FAILED',error_code=exc.code,
                    measured={'download_bytes':int(state['downloaded'])} if state['downloaded'] else None)
            if production and exc.code in {'INSUFFICIENT_SPACE','DOWNLOADER_UNAVAILABLE','YOUTUBE_AUTH_REQUIRED',
                    'YOUTUBE_PROVIDER_CHALLENGE','SOURCE_PROXY_UNAVAILABLE','YOUTUBE_SOURCE_SESSION_UNAVAILABLE','YOUTUBE_SOURCE_SESSION_EXPIRED'}:
                from app.services.resource_processing import failure
                await failure(production,exc.code,str(exc))
            await _fail(identifier, exc.code, str(exc))
        except Exception as exc:
            logger.exception(f"Studio import failed: {identifier}")
            if production:
                from app.services.resource_processing import failure
                await failure(production,getattr(exc,'code','IMPORT_FAILED'),'Получение исходника остановлено; новый поиск заблокирован.')
            await _fail(identifier,getattr(exc,'code','IMPORT_FAILED'),getattr(exc,'detail','Не удалось импортировать файл'))
        finally:
            cancelled.set()
            temp.unlink(missing_ok=True)


async def _fail(job_id: uuid.UUID, code: str, message: str) -> None:
    async with SessionMaker() as session:
        job = await session.get(ImportJob, job_id)
        if job is not None and job.status not in {ImportStatus.cancelled, ImportStatus.ready}:
            job.status = ImportStatus.failed
            job.error_code = code
            job.error_message = message
            job.finished_at = utcnow()
            await session.commit()


@task("studio_import", retry_delays=())
async def studio_import(job_id: str) -> None:
    await run_import_job(job_id)


async def scan_pending_imports() -> None:
    async with SessionMaker() as session:
        ids = list(await session.scalars(select(ImportJob.id).where(ImportJob.status == ImportStatus.queued).limit(5)))
    for identifier in ids:
        await enqueue("studio_import", job_id=str(identifier))


async def recover_imports() -> None:
    async with SessionMaker() as session:
        rows = list(await session.scalars(select(ImportJob).where(ImportJob.status.in_((
            ImportStatus.connecting, ImportStatus.downloading, ImportStatus.validating, ImportStatus.processing,
        )))))
        for job in rows:
            job.status = ImportStatus.queued
            job.progress = None
        await session.commit()
    temp_root = storage.path(TEMP_BUCKET)
    if temp_root.exists():
        for path in temp_root.glob("*.part"):
            path.unlink(missing_ok=True)


async def cleanup_import_temp(max_age_hours: int = 24) -> int:
    """Remove abandoned partial downloads without touching active jobs."""
    root = storage.path(TEMP_BUCKET)
    if not root.exists():
        return 0
    async with SessionMaker() as session:
        active = set(await session.scalars(select(ImportJob.id).where(ImportJob.status.in_((
            ImportStatus.connecting, ImportStatus.downloading, ImportStatus.validating,
        )))))
    cutoff = time.time() - max_age_hours * 3600
    removed = 0
    for path in root.glob("*.part"):
        try:
            if uuid.UUID(path.stem) in active or path.stat().st_mtime >= cutoff:
                continue
            path.unlink()
            removed += 1
        except (ValueError, FileNotFoundError, OSError):
            continue
    return removed
