"""Candidate-to-source orchestration. Download, analysis and rendering stay in Studio."""
import asyncio
import hashlib
import uuid
from sqlalchemy import select
from app.core.errors import Invalid, Conflict, NotFound
from app.db.models import (CreativeCandidate, CreativeSource, CreativeDNA, ImportJob, ImportStatus,
    ImportSourceType, MediaAsset, StudioMediaJob, StudioOutput, utcnow)
from app.db.auto_creative_models import CreativeFlow, FlowItem, FlowSource, DownloadSourceJob, SourceScene
from app.services import ffmpeg as ff
from app.services.storage import storage

DIRECT_RIGHTS = {"OWNED", "LICENSED", "PARTNER_CONTENT", "CREATIVE_COMMONS_VERIFIED",
    "STOCK", "PAID_UGC", "AI_GENERATED", "USER_CONFIRMED"}


class SourceTooShort(ValueError):
    code='SOURCE_TOO_SHORT'


def rights(candidate):
    meta = candidate.metadata_json or {}
    # Legacy REFERENCE_ONLY describes a mode, never evidence of blocked rights.
    return meta.get("rightsStatus") or (candidate.usage_type if candidate.usage_type in DIRECT_RIGHTS else "UNKNOWN")


def import_matches_flow(job,flow,candidate):
    """Only this flow's actual provider import may resume external acquisition."""
    metadata=job.source_metadata_json or {}
    if (job.user_id!=flow.user_id or job.source_url!=candidate.url
            or metadata.get('creativeFlowId')!=str(flow.id) or metadata.get('retainedAssetOnly')):
        return False
    return (candidate.provider=='youtube' and job.source_type==ImportSourceType.external_provider and job.provider=='youtube'
        or candidate.provider=='manual' and job.source_type==ImportSourceType.direct_url and not job.provider)


async def cached_import_asset(session,owner,url):
    """Retained bytes are reusable even when an old import attempt later failed."""
    rows=(await session.execute(select(ImportJob,MediaAsset).join(MediaAsset,MediaAsset.id==ImportJob.media_asset_id)
        .where(ImportJob.user_id==owner,ImportJob.source_url==url,
            ImportJob.status.in_([ImportStatus.ready,ImportStatus.failed]),MediaAsset.user_id==owner,
            MediaAsset.status=='ready',MediaAsset.type=='video').order_by(ImportJob.created_at.desc()))).all()
    def retained(values):
        return next(((job,asset) for job,asset in values if asset.source_path and not (asset.metadata_json or {}).get('quarantineExpired')
            and storage.path(asset.source_path).is_file() and storage.path(asset.source_path).stat().st_size),None)
    cached=retained(rows)
    if cached:return cached
    # Legacy retries could clear ImportJob.media_asset_id after a complete
    # gate. Its exact source/owner binding still identifies retained bytes.
    from app.db.auto_creative_models import VideoSuitabilityAnalysis
    rows=(await session.execute(select(ImportJob,MediaAsset)
        .join(VideoSuitabilityAnalysis,VideoSuitabilityAnalysis.import_job_id==ImportJob.id)
        .join(MediaAsset,MediaAsset.id==VideoSuitabilityAnalysis.asset_id)
        .join(CreativeFlow,CreativeFlow.id==VideoSuitabilityAnalysis.creative_flow_id)
        .join(CreativeCandidate,CreativeCandidate.id==VideoSuitabilityAnalysis.candidate_id)
        .where(ImportJob.user_id==owner,ImportJob.source_url==url,
            ImportJob.status.in_([ImportStatus.ready,ImportStatus.failed]),CreativeFlow.user_id==owner,
            CreativeCandidate.user_id==owner,CreativeCandidate.url==url,
            VideoSuitabilityAnalysis.status.in_(['PASS','WARN']),MediaAsset.user_id==owner,
            MediaAsset.status=='ready',MediaAsset.type=='video')
        .order_by(VideoSuitabilityAnalysis.created_at.desc()))).all()
    return retained(rows)


async def request_creation(session, flow, item, payload, owner):
    from app.services.autopilot_optimization import require_deficit
    await require_deficit(session,flow)
    from app.services import auto_creatives as service
    if flow.status != "ACTIVE":
        raise Invalid("Сначала запустите поток", "FLOW_NOT_ACTIVE")
    if item.kind != "IDEA":
        raise Invalid("Выберите найденное видео", "NOT_AN_IDEA")
    if item.stage=='REJECTED' or item.data_json.get('feedbackRejected'):
        raise Invalid('Это видео отклонено и не допускается к монтажу','CANDIDATE_REJECTED')
    # Serialize repeated clicks and cross-flow reuse of this owner's candidate.
    await session.execute(select(CreativeFlow.id).where(CreativeFlow.id == flow.id).with_for_update())
    candidate = await session.scalar(select(CreativeCandidate).where(
        CreativeCandidate.id == item.candidate_id, CreativeCandidate.user_id == owner).with_for_update())
    if not candidate:
        raise NotFound("Видео не найдено")
    await session.refresh(item)
    op = await session.scalar(select(DownloadSourceJob).where(
        DownloadSourceJob.creative_flow_id == flow.id, DownloadSourceJob.candidate_id == candidate.id))
    if payload.usage_mode == "REFERENCE_ONLY":
        if op and op.status not in {"FAILED", "BLOCKED"}:
            raise Conflict("Дождитесь завершения обработки видео", "SOURCE_BUSY")
        item.data_json = {**item.data_json, "usageMode": "REFERENCE_ONLY"}
        item.stage = "IDEAS"; item.error_message = None
        candidate.metadata_json = {**candidate.metadata_json, "usageMode": "REFERENCE_ONLY"}
        await session.commit()
        return {"operation_id": None, "candidate_id": str(candidate.id), "status": "REFERENCE_ONLY",
            "manual_upload_required": False}
    status = rights(candidate)
    if status == "BLOCKED":
        raise Invalid("Использование этого видео заблокировано", "SOURCE_RIGHTS_BLOCKED")
    service.validate_generation(flow)
    if status not in DIRECT_RIGHTS:
        if not payload.rights_confirmed:
            raise Invalid("Подтвердите, что у вас есть право использовать и перерабатывать этот материал", "RIGHTS_CONFIRMATION_REQUIRED")
        status = "USER_CONFIRMED"
        from app.services.creative_mining_audit import record_event
        candidate.metadata_json = {**candidate.metadata_json, "rightsStatus": status,
            "rightsConfirmedAt": utcnow().isoformat(), "rightsConfirmedBy": str(owner)}
        record_event(session, owner, "source_rights_confirmed", candidate_id=candidate.id,
            details={"rightsStatus": status, "creativeFlowId": str(flow.id)})
    candidate.metadata_json = {**candidate.metadata_json, "usageMode": "DIRECT_SOURCE"}
    gate=None;recover_ocr=False;recover_gate=False
    if service.config(flow).search_brief:
        from app.services.auto_creative_search import current_gate,stale_ocr_failure
        gate=await current_gate(session,flow,item)
        recover_ocr=bool(not item.analysis_job_id and not item.source_id and stale_ocr_failure(gate)
            and (not op or op.status in {'QUEUED','VALIDATING','FAILED','BLOCKED'}))
        recover_gate=bool(op and op.status in {'FAILED','BLOCKED'} and op.error_code=='VIDEO_GATE_REJECTED'
            and gate and gate.status in {'PASS','WARN'} and not item.analysis_job_id and not item.source_id)
    if op and not payload.retry and not (recover_ocr or recover_gate):
        await session.commit()
        return await operation_data(session, op)
    # Download completion is not montage completion. A failed analysis needs a
    # fresh analysis job, while the verified downloaded source stays in place.
    if op and payload.retry and op.status=='COMPLETED':
        previous=await session.get(StudioMediaJob,item.analysis_job_id) if item.analysis_job_id else None
        if (previous and previous.status=='failed') or (not item.analysis_job_id and item.stage=='NEEDS_ATTENTION'):
            children=await session.scalar(select(FlowItem.id).where(FlowItem.parent_id==item.id,
                FlowItem.kind=='VARIANT',FlowItem.analysis_job_id==item.analysis_job_id).limit(1))
            if children:
                raise Conflict('В этой попытке уже есть варианты. Повторите обработку нужного варианта в списке', 'VARIANT_RETRY_REQUIRED')
            await service.usable_source(session,flow,item)
            history=list(item.data_json.get('analysisAttempts',[]))
            if previous:history.append({'jobId':str(previous.id),'status':previous.status,'error':previous.error_message})
            item.data_json={**item.data_json,'analysisAttempts':history,
                'revision':int(item.data_json.get('revision',0))+1}
            item.analysis_job_id=None;item.error_message=None;item.stage='SELECTED'
            await service.queue_job(session,flow,'VARIANT_PLANNING',item=item,
                key='retry-plan:'+str(item.id)+':'+str(item.data_json['revision']))
            await session.commit()
            return await operation_data(session,op)
    if op and op.status not in {"FAILED", "BLOCKED"} and not recover_ocr:
        await session.commit()
        return await operation_data(session, op)
    if item.analysis_job_id:
        raise Conflict("Варианты уже создаются. Откройте их в ленте", "VARIANTS_ALREADY_CREATED")
    if not op:
        op = DownloadSourceJob(creative_flow_id=flow.id, candidate_id=candidate.id, item_id=item.id,
            provider=candidate.provider, source_url=candidate.url)
        session.add(op); await session.flush()
    elif op.error_code in {"SOURCE_FILE_INVALID", "SOURCE_VALIDATION_TIMEOUT"} and op.import_job_id and not (
            gate and gate.status in {'PASS','WARN'} and gate.asset_id and gate.import_job_id==op.import_job_id):
        broken_import = await session.get(ImportJob, op.import_job_id)
        if broken_import and broken_import.status == ImportStatus.ready:
            if not import_matches_flow(broken_import,flow,candidate):
                raise Invalid("Сохранённый файл нельзя превратить в новую внешнюю загрузку. Повторно выберите или загрузите локальный исходник", "SOURCE_FILE_INVALID")
            broken_import.status = ImportStatus.queued; broken_import.media_asset_id = None
            broken_import.progress = None; broken_import.finished_at = None
    op.status = "QUEUED"; op.error_code = None; op.error_message = None; op.finished_at = None
    item.data_json = {**item.data_json, "usageMode": "DIRECT_SOURCE", "operationId": str(op.id)}
    item.stage = "DOWNLOADING"; item.error_message = None
    if (payload.retry or recover_ocr) and service.config(flow).search_brief:
        from app.services.auto_creative_search import current_gate,request_video_check
        gate=await current_gate(session,flow,item)
        if gate and gate.status=='FAILED':
            try:await request_video_check(session,flow,item,retry=True)
            except Invalid as exc:
                if exc.code!='CANDIDATE_REJECTED':raise
                await fail_download(session,item,op,exc.code,exc.detail,blocked=True)
                item.stage='REJECTED';await session.commit()
                return await operation_data(session,op)
    await service.queue_job(session, flow, "SOURCE_DOWNLOAD", item=item,
        key="download:" + str(op.id) + ":" + str(op.attempt))
    await session.commit()
    return await operation_data(session, op)


async def prepare_download(session, flow, item):
    from app.services import auto_creatives as service
    if item.stage in {'SKIPPED','REJECTED'}:return
    op = await session.scalar(select(DownloadSourceJob).where(DownloadSourceJob.item_id == item.id))
    if not op or op.status in {"COMPLETED", "FAILED", "BLOCKED"}:
        return
    candidate = await session.scalar(select(CreativeCandidate).where(CreativeCandidate.id == item.candidate_id).with_for_update())
    if rights(candidate) not in DIRECT_RIGHTS:
        await fail_download(session, item, op, "RIGHTS_REQUIRED", "Недостаточно прав на обработку видео", blocked=True)
        return
    if service.config(flow).search_brief is not None:
        from app.services.auto_creative_search import current_gate,request_video_check,stale_ocr_failure
        gate=await current_gate(session,flow,item)
        if not gate:
            await request_video_check(session,flow,item)
            op.status='VALIDATING';op.progress=10;await session.commit();return
        if stale_ocr_failure(gate) and not item.analysis_job_id and not item.source_id:
            await request_video_check(session,flow,item,retry=True)
            op.status='VALIDATING';op.progress=20;await session.commit();return
        if gate.status in {'REJECT','FAILED'}:
            await fail_download(session,item,op,'VIDEO_GATE_REJECTED' if gate.status=='REJECT' else gate.error_code or 'AI_ANALYSIS_FAILED',
                '; '.join(gate.result_json.get('reasons',[])) or gate.error_message or 'Видео не прошло проверку',blocked=True)
            return
        if gate.status not in {'PASS','WARN'}:
            op.status='VALIDATING';op.progress=20;await session.commit();return
        if gate.asset_id:
            op.import_job_id=gate.import_job_id
            if not op.import_job_id:
                # Internal storage/user fallback still enters the SAME importer
                # completion path; no extra download or manual upload is needed.
                imported=ImportJob(user_id=flow.user_id,source_type=ImportSourceType.direct_url,source_url=candidate.url,
                    status=ImportStatus.ready,media_asset_id=gate.asset_id,source_metadata_json={'videoGateId':str(gate.id),
                        'creativeFlowId':str(flow.id),'referenceId':str(candidate.id),'retainedAssetOnly':True})
                session.add(imported);await session.flush();op.import_job_id=imported.id;gate.import_job_id=imported.id
            op.status='DOWNLOADING';await session.commit();await advance_download(session,flow,item);return
    op.attempt += 1; op.started_at = utcnow(); op.status = "RESOLVING_SOURCE"
    # Saved files remain reusable. Pending/retried acquisition must retain this
    # flow's policy and must not take over another flow's or Studio's import.
    previous = await session.scalar(select(ImportJob).where(
        ImportJob.user_id == flow.user_id, ImportJob.source_url == candidate.url,
        ImportJob.status != ImportStatus.cancelled).order_by(ImportJob.created_at.desc()).limit(1))
    if previous and previous.status!=ImportStatus.ready and not import_matches_flow(previous,flow,candidate):
        previous=None
    if previous and previous.status == ImportStatus.failed:
        previous.status = ImportStatus.queued; previous.error_code = None; previous.error_message = None
        previous.progress = None; previous.finished_at = None
    if not previous:
        if candidate.provider == "youtube":
            from app.services.creative_mining_provider import youtube_id_from_url
            youtube_id_from_url(candidate.url)
            kind = ImportSourceType.external_provider
        elif candidate.provider == "manual":
            # Shared importer validates public HTTP URLs and every redirect.
            kind = ImportSourceType.direct_url
        else:
            await fail_download(session, item, op, "DOWNLOAD_PROVIDER_UNSUPPORTED",
                "Источник не предоставляет подключённый способ скачивания")
            return
        previous = ImportJob(user_id=flow.user_id, source_type=kind,
            provider=candidate.provider if kind == ImportSourceType.external_provider else None,
            source_url=candidate.url, original_filename=candidate.title[:255], status=ImportStatus.queued,
            bytes_downloaded=0, source_metadata_json={"referenceId": str(candidate.id),
                "creativeFlowId": str(flow.id), "usageMode": "DIRECT_SOURCE", "rightsStatus": rights(candidate)})
        session.add(previous); await session.flush()
    op.import_job_id = previous.id; op.status = "DOWNLOADING"
    await session.commit()
    await advance_download(session, flow, item)


async def fail_download(session, item, op, code, message, *, blocked=False):
    op.status = "BLOCKED" if blocked else "FAILED"
    op.error_code = code; op.error_message = message; op.finished_at = utcnow()
    prefix="Не удалось завершить ИИ-проверку видео: " if code=='AI_ANALYSIS_FAILED' else "Не удалось использовать найденное видео как исходник: "
    item.stage = "NEEDS_ATTENTION"; item.error_message = prefix + message
    if code=='VIDEO_GATE_REJECTED':item.stage='REJECTED'
    flow=await session.get(CreativeFlow,item.creative_flow_id)
    from app.services.autopilot_config import is_autopilot
    if flow and is_autopilot(flow):
        from app.services.autopilot_orchestrator import job_failed
        from types import SimpleNamespace
        await job_failed(session,flow,SimpleNamespace(stage='SOURCE_DOWNLOAD',error_code=code),item,
            'Не удалось получить видеофайл. Продолжаем с другими материалами.')
    await session.commit()


async def validate_file(asset, minimum):
    path = storage.path(asset.source_path)
    if not path.is_file() or not path.stat().st_size or not (asset.mime_type or "").startswith("video/"):
        raise ValueError("Файл отсутствует, пуст или не является видео")
    media = await ff.probe(path)
    duration=getattr(media,'video_duration',0) or media.duration
    if media.has_video and duration<minimum:
        raise SourceTooShort(f'Исходник длится {duration:.1f} с. Для выбранного монтажа нужно не менее {minimum:g} с.')
    if (not media.has_video or not 16 <= media.width <= 8192
            or not 16 <= media.height <= 8192 or media.video_codec not in {"h264", "hevc", "vp8", "vp9", "av1", "mpeg4", "mpeg2video", "prores"}):
        raise ValueError("Видео слишком короткое или его формат не поддерживается")
    await ff.run([ff.ffmpeg_bin(), "-nostdin", "-v", "error", "-xerror", "-i", str(path),
        "-map", "0:v:0", "-f", "null", "-"], timeout=240, what="проверка скачанного видео")
    def checksum():
        with path.open("rb") as handle:
            return hashlib.file_digest(handle, "sha256").hexdigest()
    return media, await asyncio.to_thread(checksum), path.stat().st_size


def promote_checked_asset(asset,flow,gate,checksum):
    """Release bytes already admitted by this flow; callers verify source rights."""
    if not (asset.metadata_json or {}).get('quarantine'):return
    if (asset.metadata_json or {}).get('quarantineExpired'):
        raise Invalid('Срок хранения проверяемого файла истёк','SOURCE_FILE_INVALID')
    if (not gate or gate.creative_flow_id!=flow.id or gate.asset_id!=asset.id
            or asset.user_id!=flow.user_id or gate.status not in {'PASS','WARN'}
            or not gate.result_json.get('video_analyzed') or not gate.result_json.get('sampling_complete')):
        raise Invalid('Файл ещё не прошёл полную проверку этого потока','VIDEO_GATE_REQUIRED')
    if not checksum or gate.result_json.get('checksum')!=checksum:
        raise Invalid('Файл изменился после проверки. Повторите анализ','SOURCE_FILE_CHANGED')
    # Keep the existing file/cache. This changes neither rights nor approval.
    asset.metadata_json={**asset.metadata_json,'quarantine':False,'videoGateApprovedForFlow':str(flow.id)}


async def advance_download(session, flow, item):
    from app.services import auto_creatives as service
    if item.stage in {'SKIPPED','REJECTED'}:return
    gate=None
    op = await session.scalar(select(DownloadSourceJob).where(DownloadSourceJob.item_id == item.id))
    if not op or op.status in {"FAILED", "BLOCKED"}:
        return
    if service.config(flow).search_brief is not None:
        from app.services.auto_creative_search import current_gate
        gate=await current_gate(session,flow,item)
        if not gate or gate.status not in {'PASS','WARN'}:
            await prepare_download(session,flow,item)
            return
    if not op.import_job_id:
        if service.config(flow).search_brief is not None:await prepare_download(session,flow,item)
        return
    imported = await session.get(ImportJob, op.import_job_id)
    retained=bool(gate and gate.asset_id and gate.status in {'PASS','WARN'} and gate.result_json.get('checksum')
        and gate.result_json.get('video_analyzed') and gate.result_json.get('sampling_complete'))
    if not imported or imported.status==ImportStatus.cancelled or imported.status==ImportStatus.failed and not retained:
        code = imported.error_code if imported else "SOURCE_DOWNLOAD_FAILED"
        if code in {"INVALID_MEDIA", "INVALID_FORMAT", "UNSUPPORTED_FORMAT"}: code = "SOURCE_FILE_INVALID"
        await fail_download(session, item, op, code,
            imported.error_message if imported and imported.error_message else "Скачивание недоступно")
        return
    if imported.status != ImportStatus.ready and not (imported.status==ImportStatus.failed and retained):
        return
    candidate = await session.get(CreativeCandidate, item.candidate_id)
    if rights(candidate) not in DIRECT_RIGHTS:
        await fail_download(session, item, op, "RIGHTS_REQUIRED", "Недостаточно прав на обработку видео", blocked=True)
        return
    asset = await session.get(MediaAsset, imported.media_asset_id) if imported.media_asset_id else None
    if service.config(flow).search_brief is not None:
        from app.services.auto_creative_search import require_gate
        gate=await require_gate(session,flow,item)
        if gate.asset_id:asset=await session.get(MediaAsset,gate.asset_id)
    if not asset or asset.user_id != flow.user_id or asset.type.value != "video" or asset.status.value != "ready":
        await fail_download(session, item, op, "SOURCE_FILE_INVALID", "Скачанный видеофайл не найден")
        return
    op.status = "VALIDATING"; op.progress = 90
    await session.commit()
    try:
        media, checksum, size = await validate_file(asset, service.config(flow).generation_settings.min_seconds)
    except SourceTooShort as exc:
        await fail_download(session,item,op,exc.code,str(exc))
        return
    except ff.FfmpegError as exc:
        if "превышено время ожидания" in str(exc):
            await fail_download(session, item, op, "SOURCE_VALIDATION_TIMEOUT",
                "Проверка длинного видео заняла слишком много времени. Повторите загрузку в совместимом формате")
            return
        await fail_download(session, item, op, "SOURCE_FILE_INVALID", "Не удалось декодировать видеофайл")
        return
    except Exception:
        await fail_download(session, item, op, "SOURCE_FILE_INVALID",
            "Файл повреждён, имеет неподдерживаемый формат или короче минимальной длительности в настройках")
        return
    await session.refresh(item)
    if item.stage in {'SKIPPED','REJECTED'}:return
    if service.config(flow).search_brief is not None and gate.result_json.get('checksum')!=checksum:
        gate.status='FAILED';gate.error_code='SOURCE_FILE_CHANGED';gate.error_message='Файл изменился после проверки. Повторите анализ'
        await fail_download(session,item,op,'SOURCE_FILE_CHANGED',gate.error_message,blocked=True)
        return
    op.status = "STORING"; op.progress = 95
    promote_checked_asset(asset,flow,gate,checksum)
    meta = {"candidateId": str(candidate.id), "origin": "DISCOVERED_VIDEO", "provider": candidate.provider,
        "originalUrl": candidate.url, "providerReferenceId": candidate.provider_reference_id,
        "storageKey": asset.source_path, "fileSize": size, "checksum": checksum,
        "duration": media.duration, "width": media.width, "height": media.height,
        "fps": media.fps, "codec": media.video_codec}
    source = await session.scalar(select(FlowSource).where(FlowSource.creative_flow_id == flow.id, FlowSource.asset_id == asset.id))
    if not source:
        source = FlowSource(creative_flow_id=flow.id, asset_id=asset.id)
        session.add(source)
    source.candidate_id = candidate.id; source.origin = "DISCOVERED_VIDEO"; source.usage_mode = "DIRECT_SOURCE"
    source.usage_type = source.rights_status = rights(candidate); source.rights_confirmed = True
    confirmed = candidate.metadata_json.get("rightsConfirmedAt")
    from datetime import datetime
    source.rights_confirmed_at = datetime.fromisoformat(confirmed) if confirmed else utcnow()
    source.rights_confirmed_by = flow.user_id; source.metadata_json = meta
    record = await session.scalar(select(CreativeSource).where(CreativeSource.user_id == flow.user_id, CreativeSource.asset_id == asset.id))
    if not record:
        record = CreativeSource(user_id=flow.user_id, asset_id=asset.id, category="OTHER", analysis_status="queued")
        session.add(record)
    record.license_type = rights(candidate)
    record.metadata_json = {**(record.metadata_json or {}), **meta, "usageMode": "DIRECT_SOURCE", "rightsStatus": rights(candidate)}
    await session.flush()
    item.source_id = source.id; op.source_id = source.id
    op.storage_key = op.output_path = asset.source_path; op.file_size = size; op.mime_type = asset.mime_type
    op.checksum = checksum; op.duration = media.duration; op.width = media.width; op.height = media.height
    op.fps = media.fps; op.codec = media.video_codec
    op.status = "COMPLETED"; op.progress = 100; op.finished_at = utcnow()
    await session.commit()
    await service.plan_item(session, flow, item)


async def operation_data(session, op):
    item = await session.get(FlowItem, op.item_id)
    imported = await session.get(ImportJob, op.import_job_id) if op.import_job_id else None
    analysis = await session.get(StudioMediaJob, item.analysis_job_id) if item.analysis_job_id else None
    children = list(await session.scalars(select(FlowItem).where(FlowItem.parent_id == item.id, FlowItem.kind == "VARIANT",
        FlowItem.analysis_job_id == item.analysis_job_id)))
    ready = 0
    for child in children:
        preview = await session.get(StudioOutput, child.preview_output_id) if child.preview_output_id else None
        if preview and preview.status.value == "ready" and preview.output_path:
            ready += 1
    status = op.status
    error_code, error = op.error_code, op.error_message
    if op.status == "COMPLETED":
        status = "ANALYZING"
        if analysis and analysis.status == "ready": status = "PREVIEW_RENDER"
        if analysis and (analysis.payload_json or {}).get('autopilot'):
            expected=len((analysis.result_json or {}).get('plans',[])) if analysis.status=='ready' else int(analysis.payload_json.get('count',3))
        else:expected = max(5, int((analysis.payload_json or {}).get("count", 5))) if analysis else 5
        if len(children) >= expected and ready == len(children) and all(c.stage in {"REVIEW", "READY_TO_PUBLISH", "SCHEDULED", "PUBLISHED", "WINNERS"} for c in children):
            status = "COMPLETED"
        if item.stage == "NEEDS_ATTENTION" or any(c.stage == "NEEDS_ATTENTION" for c in children):
            status = "FAILED"; error = item.error_message or next(c.error_message for c in children if c.stage == "NEEDS_ATTENTION")
            error_code = "VARIANT_GENERATION_FAILED"
    if imported and status in {"QUEUED", "RESOLVING_SOURCE", "DOWNLOADING"}:
        status = {"queued": "QUEUED", "connecting": "RESOLVING_SOURCE", "downloading": "DOWNLOADING",
            "validating": "VALIDATING", "ready": "VALIDATING"}.get(imported.status.value, status)
    fallback = op.status in {"FAILED", "BLOCKED"} and error_code not in {
        'VIDEO_GATE_REJECTED','AI_ANALYSIS_FAILED','VIDEO_GATE_REQUIRED','RIGHTS_REQUIRED','SOURCE_RIGHTS_BLOCKED','CANDIDATE_REJECTED','SOURCE_FILE_CHANGED'}
    if error_code=='CANDIDATE_REJECTED':status='BLOCKED'
    video_check=None
    if item.data_json.get('videoGateId'):
        from app.db.auto_creative_models import VideoSuitabilityAnalysis
        gate=await session.get(VideoSuitabilityAnalysis,uuid.UUID(item.data_json['videoGateId']))
        if gate:
            video_check={**(gate.result_json or {}),'status':gate.status,
                'source_downloaded':bool(gate.asset_id),
                'file_validated':gate.status in {'ANALYZING','PASS','WARN','REJECT'}}
            if (gate.status=='FAILED' or gate.status=='REJECT') and op.error_code!='CANDIDATE_REJECTED':
                status='BLOCKED';error=gate.error_message or '; '.join(gate.result_json.get('reasons',[]))
                error_code=gate.error_code or 'VIDEO_GATE_REJECTED'
            elif gate.status not in {'PASS','WARN','FAILED','REJECT'} and op.error_code!='CANDIDATE_REJECTED':
                status='VIDEO_CHECK';error_code=error=None;fallback=False
    return {"operation_id": str(op.id), "candidate_id": str(op.candidate_id), "item_id": str(item.id),
        'video_check':video_check,
        "status": status, "download_status": op.status, "source_id": str(op.source_id) if op.source_id else None,
        "manual_upload_required": fallback, "error_code": error_code, "error_message": error,
        "progress": imported.progress if imported and op.status != "COMPLETED" else op.progress,
        "analysis_step": (analysis.result_json or {}).get("processingStep") if analysis else None,
        "analysis_notice": (analysis.result_json or {}).get("notice") if analysis and analysis.status == "ready" else None,
        "variants_planned": len((analysis.result_json or {}).get("plans", [])) if analysis else 0,
        "previews_ready": ready, "previews_total": len(children),
        "variant_item_ids": [str(c.id) for c in children], "usage_mode": (item.data_json or {}).get("usageMode", "DIRECT_SOURCE")}


async def record_analysis(session, source, candidate_id, scenes, plans, owner):
    """Persist observed scenes/DNA from the SAME local file, never thumbnail claims."""
    candidate = await session.get(CreativeCandidate, uuid.UUID(candidate_id))
    if not candidate or candidate.user_id != owner:
        raise ValueError("Источник не принадлежит пользователю")
    existing = {s.scene_index: s for s in await session.scalars(select(SourceScene).where(SourceScene.source_id == source.id))}
    for scene in scenes:
        index = int(scene["scene_id"])
        row = existing.get(index)
        if not row:
            row = SourceScene(source_id=source.id, scene_index=index); session.add(row)
        row.start_time = float(scene["start"]); row.end_time = float(scene["end"]); row.duration = row.end_time - row.start_time
        row.scene_type = scene.get("scene_type", "ACTION"); row.transcript = scene.get("transcript", "")
        row.ocr_text = scene.get("ocr", ""); row.preview_frame = scene.get("preview"); row.metadata_json = dict(scene)
        for name in ("hook_score", "reaction_score", "payoff_score", "motion_score", "emotion_score"):
            setattr(row, name, scene.get(name))
    dna = await session.scalar(select(CreativeDNA).where(CreativeDNA.candidate_id == candidate.id))
    if not dna:
        dna = CreativeDNA(candidate_id=candidate.id); session.add(dna); await session.flush()
    # These are proposals from actual scenes; no automatic human confirmation.
    if dna.confirmed_at is None:
        observed=[s for s in scenes if s.get("classificationSource")=="ai"]
        opening=max(observed,key=lambda s:s.get("payoff_score",0)*s.get("confidence",0)) if observed else scenes[0] if scenes else {}
        dna.evidence_type = "downloaded_source_analysis"
        dna.data_json = {"sourceId": str(source.id), "assetId": str(source.asset_id),
            "hook_type": opening.get("scene_type", "ACTION"), "structure": "SOURCE_SEQUENCE",
            "sceneCount": len(scenes), "confirmed": False,
            "semanticAnalysis":plans[0].get("semanticAnalysis",{"status":"NOT_RUN"}) if plans else {"status":"NOT_RUN"},
            "why_it_works": opening.get("summary") or "Монтаж предложен по правилам. Проверьте начало и развязку в превью."}
    for plan in plans:
        plan["referenceId"] = str(candidate.id); plan["creativeDnaId"] = str(dna.id)
        plan["creativeSourceId"] = str(source.id)
    await session.flush()


async def analyze_signals(source, scenes, *, has_audio):
    """Reuse bounded FFmpeg motion/audio sampling from the existing engine."""
    from app.services.creative_factory import score_visual_plans
    sampled = scenes if len(scenes) <= 20 else [scenes[round(i * (len(scenes) - 1) / 19)] for i in range(20)]
    probes = [{"index": s["scene_id"], "sceneId": s["scene_id"], "sourceStart": s["start"],
        "sourceEnd": s["end"], "sourceScore": s.get("score", 0) * 10} for s in sampled]
    await asyncio.to_thread(score_visual_plans, probes, source, has_audio=has_audio)
    signals = {p["sceneId"]: p.get("visualSignals", {}) for p in probes}
    for scene in sampled:
        measured = signals.get(scene["scene_id"], {})
        scene["motion_score"] = measured.get("motion")
        scene["audioPeakDb"] = measured.get("audioPeakDb")
        scene["signalsMethod"] = "sampled_ffmpeg"
        if scene.get("classificationSource") == "ai":
            kind = {"HOOK": "hook_score", "REACTION": "reaction_score", "PAYOFF": "payoff_score"}.get(scene.get("scene_type"))
            if kind: scene[kind] = scene.get("score")
