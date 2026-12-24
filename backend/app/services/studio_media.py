"""Background voice previews and editable transcript extraction for Studio."""

import asyncio
import secrets
import tempfile
import uuid
from pathlib import Path

from loguru import logger
from sqlalchemy import func, select, update

from app.core.config import settings
from app.services.ai_policy import job_context,configured
from app.db.base import SessionMaker
from app.db.models import CreativeCandidate, CreativeDNA, CreativeSource, CreativeVariant, MediaAsset, SceneDetectionResult, StudioAssetStatus, StudioAssetType, StudioMediaJob, StudioProjectAsset, StudioProject
from app.services import ffmpeg as ff
from app.services.storage import storage
from app.services.subtitles import source_timings, available as subtitles_available
from app.services.tasks import enqueue, task, выполняется
from app.services.tts import synthesize_speech
from app.services.video_processing import montage_slot


def _segments(words: list[dict]) -> list[dict]:
    result = []
    for index in range(0, len(words), 4):
        group = words[index:index + 4]
        result.append({"start": round(float(group[0]["start"]), 3),
                       "end": round(float(group[-1]["end"]), 3),
                       "text": " ".join(str(word["word"]).strip() for word in group)})
    return result


async def adjust_voice(raw: Path, target: Path, payload: dict) -> Path:
    speed = min(1.5, max(0.7, float(payload.get("speed", 1))))
    pitch = min(6, max(-6, float(payload.get("pitch", 0))))
    volume = min(2, max(0, float(payload.get("volume", 1))))
    pitch_ratio = 2 ** (pitch / 12)
    tempo = min(2, max(0.5, speed / pitch_ratio))
    effects = f"aresample=44100,asetrate={round(44100 * pitch_ratio)},aresample=44100,atempo={tempo:.4f},volume={volume:.3f}"
    await ff.run([ff.ffmpeg_bin(), "-i", str(raw), "-af", effects,
                  "-c:a", "libmp3lame", "-q:a", "3", "-y", str(target)], timeout=120, what="озвучка Студии")
    return target


async def _voice(job: StudioMediaJob) -> tuple[str, dict]:
    payload = job.payload_json or {}
    text = str(payload.get("text") or "").strip()
    if not text:
        raise ValueError("Введите текст озвучки")
    key = f"studio/voiceovers/{job.user_id}/{job.id}.mp3"
    target = storage.path(key)
    target.parent.mkdir(parents=True, exist_ok=True)
    storage.path("studio/temp").mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="studio-voice-", dir=storage.path("studio/temp")) as folder:
        raw = await synthesize_speech(text, payload.get("voiceId"), Path(folder) / "raw.mp3")
        if raw is None:
            raise ValueError("Не удалось создать озвучку")
        await adjust_voice(raw, target, payload)
    media = await ff.probe(target)
    async with SessionMaker() as session:
        position = await session.scalar(select(func.max(StudioProjectAsset.position)).where(
            StudioProjectAsset.project_id == job.project_id))
        asset = MediaAsset(user_id=job.user_id, type=StudioAssetType.voiceover, source_path=key,
            filename=f"voiceover-{str(job.id)[:8]}.mp3", mime_type="audio/mpeg", size_bytes=target.stat().st_size,
            duration_ms=round(media.duration * 1000), width=None, height=None, fps=None,
            metadata_json={"studioJobId": str(job.id)}, tags_json=[], status=StudioAssetStatus.ready)
        session.add(asset)
        await session.flush()
        session.add(StudioProjectAsset(project_id=job.project_id, asset_id=asset.id,
                                       position=(position if position is not None else -1) + 1))
        await session.commit()
        return key, {"assetId": str(asset.id), "durationMs": asset.duration_ms}


async def _transcript(job: StudioMediaJob) -> tuple[None, dict]:
    if not subtitles_available():
        raise ValueError("Модуль faster-whisper недоступен")
    async with SessionMaker() as session:
        asset = await session.get(MediaAsset, job.asset_id)
        if not asset:
            raise ValueError("Исходный файл не найден")
        path = storage.path(asset.source_path)
    words = await asyncio.to_thread(source_timings, path)
    if not words:
        raise ValueError("В исходнике не найдена речь")
    return None, {"segments": _segments(words)}


async def _smart_cut(job: StudioMediaJob) -> tuple[None, dict]:
    from app.services.studio_smart_cut import propose_clips

    if not subtitles_available():
        raise ValueError("Для поиска эпизодов необходим faster-whisper")
    async with SessionMaker() as session:
        asset = await session.get(MediaAsset, job.asset_id)
        if not asset or asset.user_id != job.user_id or asset.type != StudioAssetType.video:
            raise ValueError("Видеоисходник не найден")
        path = storage.path(asset.source_path)
        duration = (asset.duration_ms or 0) / 1000
        cached_scenes = await session.get(SceneDetectionResult, asset.id)
    # Speech is primary. Use already detected shots as a bonus; waiting for a
    # second full-film scene pass would unnecessarily block the user's job.
    scenes = cached_scenes.scenes_json if cached_scenes else []
    # Whisper is CPU-intensive and shares the render slot on the current host.
    try:
        async with montage_slot():
            words = await asyncio.to_thread(source_timings, path, language=None, allow_latin=True, strict=True)
    except Exception as exc:
        raise ValueError("Не удалось распознать речь в исходнике. Проверьте файл или повторите позже") from exc
    if not words:
        raise ValueError("Не удалось распознать речь. Пока можно искать только эпизоды с диалогом")
    payload = job.payload_json or {}
    clips = propose_clips(words, scenes, duration, count=int(payload["count"]),
                          min_seconds=float(payload["minSeconds"]), max_seconds=float(payload["maxSeconds"]))
    if not clips:
        raise ValueError("Не найдено законченных фрагментов нужной длительности. Попробуйте уменьшить минимум")
    return None, {"assetId": str(asset.id), "duration": duration, "scenesUsed": bool(scenes), "clips": clips}


async def _creative_analysis(job: StudioMediaJob) -> tuple[None, dict]:
    from app.services.creative_mining_audit import record_event
    from app.services.creative_factory import build_plans, moment_suggestions, score_visual_plans
    from app.services.studio_render import detect_scenes

    async def step(name):
        if (job.payload_json or {}).get("sourceCandidateId"):
            async with SessionMaker() as progress_session:
                current = await progress_session.get(StudioMediaJob, job.id)
                current.result_json = {**(current.result_json or {}), "processingStep": name}
                await progress_session.commit()

    payload = job.payload_json or {}
    semantic_required = payload.get("semanticAnalysis",False)
    caption_evidence = None
    async with SessionMaker() as session:
        asset = await session.get(MediaAsset, job.asset_id)
        if not asset or asset.user_id != job.user_id or asset.type != StudioAssetType.video:
            raise ValueError("Видеоисходник не найден")
        source = storage.path(asset.source_path)
        duration = (asset.duration_ms or 0) / 1000
        cached = await session.get(SceneDetectionResult, asset.id)
        project=await session.get(StudioProject,job.project_id) if job.project_id else None
        source_language=(project.settings_json or {}).get("sourceLanguage") if project else None
        source_language=None if source_language in {None,"auto"} else source_language
        cached_words = (asset.metadata_json or {}).get('videoGateWords')
        if payload.get('sourceCandidateId') and payload.get('creativeFlowId') and payload.get('sourceHasBakedCaptions'):
            from app.db.auto_creative_models import FlowItem,VideoSuitabilityAnalysis
            origin=await session.scalar(select(FlowItem).where(
                FlowItem.creative_flow_id==uuid.UUID(payload['creativeFlowId']),
                FlowItem.dedup_key=='reference:'+payload['sourceCandidateId']))
            gate=await session.get(VideoSuitabilityAnalysis,uuid.UUID(origin.data_json['videoGateId'])) if origin and origin.data_json.get('videoGateId') else None
            evidence=(gate.result_json or {}) if gate else {}
            if (gate and gate.asset_id==asset.id and gate.status in {'PASS','WARN'} and evidence.get('ocr_complete')
                and evidence.get('sampling_complete') and evidence.get('checksum')==(asset.metadata_json or {}).get('videoGateChecksum')):
                captions=[o for o in evidence.get('overlays',[]) if o.get('type')=='BAKED_CAPTIONS' and o.get('confidence',0)>=.85]
                times=evidence.get('frame_times') or []
                if times and min(times)<=.5 and max(times)>=duration-1:
                    caption_evidence={'captionSamples':[o.get('text','') for o in captions],
                        'checkedFrames':len(times),'sourceChecksum':evidence.get('checksum'),
                        'framePresence':max([o.get('frame_presence_ratio',0) for o in captions],default=0)}
        detected_language=(asset.metadata_json or {}).get('videoGateLanguage')
        if source_language and (not detected_language or source_language.lower().split('-')[0]!=detected_language.lower().split('-')[0]):
            cached_words=None
        previous=list(await session.scalars(select(StudioMediaJob).where(
            StudioMediaJob.user_id==job.user_id,StudioMediaJob.asset_id==asset.id,
            StudioMediaJob.kind=="creative_analysis",StudioMediaJob.status=="ready",StudioMediaJob.id!=job.id)
            .order_by(StudioMediaJob.created_at.desc()).limit(5)))
        for old in previous:
            old_project=await session.get(StudioProject,old.project_id) if old.project_id else None
            old_language=(old_project.settings_json or {}).get("sourceLanguage") if old_project else None
            if "sourceLanguage" in (old.result_json or {}):old_language=old.result_json["sourceLanguage"]
            old_language=None if old_language in {None,"auto"} else old_language
            if old_language==source_language and (old.result_json or {}).get("sourceWords"):
                cached_words=old.result_json["sourceWords"];break
    from app.services.source_local_cache import cache_for
    source_checksum,facts_cache,facts_key,local_facts=await cache_for(source,job.user_id,source_language)
    from app.services.resource_processing import operation_id as production_id,claim
    production=await production_id(payload.get('creativeFlowId'),payload.get('productionOperationId'),owner=job.user_id)
    if production:
        resource_event,admitted=await claim(production,'LOCAL_ANALYSIS',{'source_analyses':1},
            key='source-analysis:'+str(job.id),cache_hit=bool(local_facts))
        if not admitted and local_facts is None:
            from app.services.resource_processing import failure
            from app.services.resource_policy import ResourceControlError
            await failure(production,'SOURCE_ANALYSIS_OUTCOME_UNKNOWN','Анализ уже запускался, но сохранённый результат недоступен. Новый поиск остановлен.')
            raise ResourceControlError('SOURCE_ANALYSIS_OUTCOME_UNKNOWN',status='DEPENDENCY_BLOCKED')
    if local_facts:
        if cached is None:
            from types import SimpleNamespace
            cached=SimpleNamespace(scenes_json=local_facts['scenes'])
        if cached_words is None:cached_words=local_facts['words']
    media_info = await ff.probe(source)
    if payload.get('autopilot'):
        from app.services.creative_understanding import video_extent
        duration,_=await video_extent(source,asset.id,job.user_id,info=media_info)
        if duration<=0:raise ValueError('В исходнике не найден доступный видеофрагмент')
    await step("SCENE_DETECTION")
    speech_notice = None
    speech_checked = not media_info.has_audio
    async with montage_slot():
        scenes = cached.scenes_json if cached else await detect_scenes(asset.id)
        await step("TRANSCRIPTION")
        try:
            words = cached_words if cached_words is not None else (await asyncio.to_thread(source_timings, source, language=source_language, allow_latin=True, strict=True)
                     if media_info.has_audio and subtitles_available() else [])
            speech_checked = cached_words is not None or not media_info.has_audio or subtitles_available()
        except Exception as exc:
            logger.warning(f"Creative transcript unavailable for asset {asset.id}: {type(exc).__name__}")
            words = []
        if media_info.has_audio and not words:
            speech_notice = "Речь не распознана: проверьте звук и субтитры в превью."
    if local_facts is None and speech_checked:
        await facts_cache.put(facts_key,{'checksum':source_checksum,'scenes':scenes,'words':words})
    if payload.get('autopilot'):
        # Container duration and cached speech can include an audio-only tail.
        # Such a tail must never become a scene or a frozen video ending.
        words=[w for w in words if 0<=float(w['start'])<float(w['end'])<=duration+.002]
    payload = job.payload_json or {}
    understanding_notice = None
    narrative = None
    autopilot_result={}
    from app.services.production_operations import enabled as resource_control
    resource_mode=bool(resource_control() and payload.get('autopilot') and payload.get('productionOperationId'))
    if payload.get("variationMode"):
        from app.services.creative_diversity import build_diverse_plans, scene_catalog
        from app.services.creative_understanding import understand_scenes, understand_narrative, ground_hooks
        scenes = scene_catalog(scenes, words, duration)
        await step("SCENE_UNDERSTANDING")
        async with montage_slot():
            if payload.get("sourceCandidateId"):
                from app.services.auto_creative_sources import analyze_signals
                await analyze_signals(source, scenes, has_audio=media_info.has_audio)
            if not resource_mode:
                understanding_notice = await understand_scenes(source, scenes, asset.id, job.user_id,
                    required=semantic_required,enabled=semantic_required)
        await step("VARIANT_PLANNING")
        if semantic_required and not payload.get('autopilot'):
            narrative=await understand_narrative(source,scenes,words,duration,asset.id,job.user_id,
                minimum=float(payload['minSeconds']),maximum=float(payload['maxSeconds']))
        if payload.get('autopilot'):
            if resource_mode:
                from app.services.local_montage import generate
            else:
                from app.services.creative_autopilot import generate
            plans,autopilot_result=await generate(source,scenes,words,duration,asset.id,job.user_id,payload,
                speech_checked=speech_checked,has_audio=media_info.has_audio,step=step)
            narrative=autopilot_result.get('narrative')
        else:plans = build_diverse_plans(scenes, words, duration, count=int(payload["count"]),
                    minimum=float(payload["minSeconds"]), maximum=float(payload["maxSeconds"]),
                    asset_id=str(asset.id), mode=payload["variationMode"],
                    language=payload.get("language","auto"), platform=payload.get("platform","tiktok"),
                    threshold=payload.get("similarityThreshold",75), revision=payload.get("planningRevision",0),
                    strategies=payload.get("strategies"), banner_available=payload.get("bannerAvailable",False),
                    caption_style=payload.get("captionStyle","BOLD"),semantic=semantic_required,
                    narrative=narrative,source_has_captions=payload.get('sourceHasBakedCaptions',False),speech_checked=speech_checked,
                    caption_evidence=caption_evidence)
        if semantic_required and not payload.get('autopilot'):
            from app.services.creative_diversity import plan_scene_ids
            used_ids=set().union(*(plan_scene_ids(p) for p in plans))
            await ground_hooks(plans,[s for s in scenes if s["scene_id"] in used_ids],
                language=payload.get("language","auto"),rules=payload.get("campaignRules") or {})
            from app.services.creative_diversity import assess_diversity,assert_renderable
            assess_diversity(plans,payload.get("similarityThreshold",75))
            for plan in plans:assert_renderable(plan,plans,payload.get("similarityThreshold",75))
    else:
        plans = build_plans(words, scenes, duration, count=int(payload["count"]),
                        min_seconds=float(payload["minSeconds"]),
                        max_seconds=float(payload["maxSeconds"]), asset_id=str(asset.id),
                        strategies=payload.get("strategies"), platform=payload.get("platform", "tiktok"),
                        language=payload.get("language", "auto"), caption_style=payload.get("captionStyle", "BOLD"))
    if plans and plans[0]["analysisMethod"] == "visual" and not payload.get("variationMode"):
        async with montage_slot():
            await asyncio.to_thread(score_visual_plans, plans, source, has_audio=media_info.has_audio)
    for plan in plans:
        plan["campaignRules"] = payload.get("campaignRules") or {}
        plan["analysisVersion"] = str(job.id)
        if payload.get("referenceId"):
            plan["referenceId"] = payload["referenceId"]
            plan["creativeDnaId"] = payload.get("creativeDnaId")
            plan["referencePattern"] = payload.get("referencePattern") or {}
            plan["referenceApplied"] = plan["strategy"] == payload.get("referenceStrategy")
    async with SessionMaker() as session:
        source_record = await session.scalar(select(CreativeSource).where(
            CreativeSource.user_id == job.user_id, CreativeSource.asset_id == asset.id))
        if source_record is None:
            source_record = CreativeSource(user_id=job.user_id, asset_id=asset.id, category="OTHER",
                                           license_type="USER_PROVIDED", metadata_json={})
            session.add(source_record)
            await session.flush()
        if payload.get("sourceCandidateId"):
            from app.services.auto_creative_sources import record_analysis
            await record_analysis(session, source_record, payload["sourceCandidateId"], scenes, plans, job.user_id)
        existing = list(await session.scalars(select(CreativeVariant).where(
            CreativeVariant.analysis_job_id == job.id).order_by(CreativeVariant.plan_index)))
        if existing:
            plans = [{**row.plan_json, "variantId": str(row.id),
                      "generationSeed": str(row.generation_seed)} for row in existing]
        else:
            rows = [CreativeVariant(user_id=job.user_id, project_id=job.project_id,
                                    source_id=source_record.id, analysis_job_id=job.id,
                                    plan_index=plan["index"], status="planned", plan_json=plan,
                                    generation_seed=secrets.randbits(63)) for plan in plans]
            session.add_all(rows)
            await session.flush()
            if payload.get("referenceId") or payload.get("sourceCandidateId"):
                reference_id = uuid.UUID(payload.get("referenceId") or payload["sourceCandidateId"])
                for row in rows:
                    record_event(session, job.user_id, "variant_created", candidate_id=reference_id,
                                 details={"variantId": str(row.id), "creativeDnaId": payload.get("creativeDnaId")})
            plans = [{**plan, "variantId": str(row.id), "generationSeed": str(row.generation_seed)}
                     for plan, row in zip(plans, rows)]
            for row, plan in zip(rows, plans):
                row.plan_json = {key: value for key, value in plan.items() if key != "variantId"}
        source_record.analysis_status = "ready"
        source_record.analysis_job_id = job.id
        source_record.metadata_json = {**(source_record.metadata_json or {}), "analysisVersion": str(job.id),
                                       "duration": duration, "width": asset.width, "height": asset.height,
                                       "fps": asset.fps, "sceneCount": len(scenes), "transcriptWords": len(words),
                                       "semanticAnalysis":plans[0].get("semanticAnalysis",{"status":"NOT_RUN"})}
        await session.commit()
    notices = []
    if speech_notice:
        notices.append(speech_notice)
    if understanding_notice:
        notices.append(understanding_notice)
    if plans[0].get("analysisMethod") == "visual":
        notices.append("Фрагменты подобраны по границам сцен и требуют ручной проверки")
    if len(plans) < int(payload["count"]):
        notices.append(f"Подготовлено {len(plans)} из {payload['count']}: неповторяющихся эпизодов больше не найдено")
    if production:
        from app.services.resource_ledger import settle
        from app.services.resource_processing import progress
        if resource_event:await settle(resource_event)
        for plan in plans:await progress(production,'new_valid_variant_plans',plan['variantId'])
    return None, {"assetId": str(asset.id), "duration": duration,
                  "semanticAnalysis":plans[0].get("semanticAnalysis",{"status":"NOT_RUN"}),"transcriptReused":cached_words is not None,
                  "sourceLanguage":source_language or "auto",
                  "hookGenerationAvailable": configured(),
                  "metadata": {"duration": duration, "width": asset.width, "height": asset.height,
                               "fps": asset.fps, "codec": media_info.video_codec,
                               "audioPresence": media_info.has_audio},
                  "scenes": scenes[:500], "sourceWords": words if payload.get("variationMode") else [],'narrative':narrative,
                  "variationMode": payload.get("variationMode"), "moments": moment_suggestions(plans, scenes),
                  "sceneCount": len(scenes), "transcriptWords": len(words), "plans": plans,
                  "notice": ". ".join(notices) or None,**autopilot_result}


@task("studio_media", retry_delays=())
@job_context('studio')
async def run_media_job(job_id: str) -> None:
    identifier = uuid.UUID(job_id)
    async with SessionMaker() as session:
        job = await session.get(StudioMediaJob, identifier,with_for_update=True)
        if not job or job.status != "queued":
            return
        job.status = "processing"
        await session.commit()
    try:
        if job.kind == 'cache_recovery':
            from app.services.cache_recovery import execute
            key,result=await execute(job)
        elif job.kind == "voiceover":
            async with montage_slot():
                key, result = await _voice(job)
        elif job.kind == "transcript":
            key, result = await _transcript(job)
        elif job.kind == "smart_cut":
            key, result = await _smart_cut(job)
        elif job.kind == "creative_analysis":
            from app.services.creative_understanding import flow_ai_scope
            scope=flow_ai_scope.set((job.user_id,job.payload_json['creativeFlowId']) if job.payload_json.get('creativeFlowId') else None)
            try:key, result = await _creative_analysis(job)
            finally:flow_ai_scope.reset(scope)
        elif job.kind == "mining_analysis":
            from app.services.creative_mining_analysis import suggest_reference_dna

            async with SessionMaker() as session:
                candidate = await session.get(CreativeCandidate, uuid.UUID(job.payload_json["candidateId"]))
                if candidate is None or candidate.user_id != job.user_id:
                    raise ValueError("Референс не найден")
                result = await suggest_reference_dna(candidate)
            key = None
        else:
            raise ValueError("Неизвестная задача Студии")
        async with SessionMaker() as session:
            current = await session.get(StudioMediaJob, identifier)
            current.output_path, current.result_json, current.status = key, result, "ready"
            if job.kind == "mining_analysis":
                from app.services.creative_mining_audit import record_event
                candidate = await session.get(CreativeCandidate, uuid.UUID(job.payload_json["candidateId"]))
                if candidate:
                    dna = await session.scalar(select(CreativeDNA).where(CreativeDNA.candidate_id == candidate.id))
                    if dna is None:
                        dna = CreativeDNA(candidate_id=candidate.id)
                        session.add(dna)
                        await session.flush()
                    if dna.confirmed_at is None and dna.evidence_type != "downloaded_source_analysis":
                        dna.data_json = result
                        dna.evidence_type = "thumbnail_metadata_ai"
                        record_event(session, job.user_id, "candidate_analyzed", candidate_id=candidate.id,
                                     details={"evidence": "thumbnail_metadata_ai", "creativeDnaId": str(dna.id)})
                    if candidate.status == "ANALYZING":
                        candidate.status = (job.payload_json.get("priorStatus")
                                            if job.payload_json.get("priorStatus") == "SAVED" else "ANALYZED")
            await session.commit()
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        if job.kind=='cache_recovery':
            from app.services.cache_recovery import fail_operation
            await fail_operation(identifier,exc)
            return
        production=(job.payload_json or {}).get('productionOperationId')
        if production and job.kind=='creative_analysis':
            from app.db.resource_models import ResourceUsageEvent
            from app.services.resource_ledger import settle
            async with SessionMaker() as ledger:
                event_id=await ledger.scalar(select(ResourceUsageEvent.id).where(ResourceUsageEvent.operation_id==uuid.UUID(production),
                    ResourceUsageEvent.dedup_key=='source-analysis:'+str(job.id)))
            await settle(event_id,status='FAILED',error_code=getattr(exc,'code','PLANNER_FAILED'))
        from app.services.ai_policy import AIControlError
        if isinstance(exc,AIControlError):
            async with SessionMaker() as session:
                current=await session.get(StudioMediaJob,identifier)
                current.status='waiting_ai';current.error_message=exc.detail
                current.result_json={**(current.result_json or {}),'aiPause':{'code':exc.code,
                    'requestId':getattr(exc,'request_id',None)}}
                flow_id=(current.payload_json or {}).get('creativeFlowId')
                if flow_id:
                    from app.db.auto_creative_models import CreativeFlow
                    from app.services.autopilot_exceptions import report
                    from app.services.autopilot_config import update_state
                    flow=await session.get(CreativeFlow,uuid.UUID(flow_id))
                    if flow and flow.user_id==current.user_id:
                        winner=exc.code=='AI_BUDGET_EXCEEDED' and current.payload_json.get('aiBudgetBucket')=='winner_mutation'
                        if winner:
                            from app.db.auto_creative_models import FlowItem
                            parent=await session.scalar(select(FlowItem).where(FlowItem.creative_flow_id==flow.id,FlowItem.analysis_job_id==current.id))
                            if parent:
                                parent.data_json={**parent.data_json,'aiPausedPreviousStage':parent.stage}
                                parent.stage='NEEDS_ATTENTION';parent.error_message='Недостаточно отдельного AI-бюджета для новых версий победителя'
                        await report(session,flow,exc.code,exc.detail,category='WINNER' if winner else 'SETTINGS',severity='WARNING',
                            action='Проверьте бюджет и подключение AI. Результаты сохранены.',retry=False)
                        if not winner:update_state(flow,aiControlPause={'code':exc.code,'requestId':getattr(exc,'request_id',None)})
                await session.commit()
            return
        if job.kind == "voiceover":
            storage.delete(f"studio/voiceovers/{job.user_id}/{job.id}.mp3")
        logger.exception(f"Studio media job {job_id}: {exc}")
        async with SessionMaker() as session:
            current = await session.get(StudioMediaJob, identifier)
            current.status = "failed"
            current.error_message = (str(exc) if isinstance(exc, ValueError) else
                                     "AI_ANALYSIS_ERROR" if job.kind == "mining_analysis" else
                                     "Не удалось создать монтаж. Подробности доступны в диагностике" if job.kind=='creative_analysis' else
                                     "Не удалось обработать аудио")
            from app.services.creative_montage_strategies import MontagePlanningError
            if isinstance(exc, MontagePlanningError):
                current.result_json = {**(current.result_json or {}),
                                       'montageDiagnostics': exc.montage_diagnostics}
            if job.kind == "creative_analysis":
                source = await session.scalar(select(CreativeSource).where(
                    CreativeSource.user_id == job.user_id, CreativeSource.asset_id == job.asset_id))
                if source:
                    source.analysis_status = "failed"
            if job.kind == "mining_analysis":
                candidate = await session.get(CreativeCandidate, uuid.UUID(job.payload_json["candidateId"]))
                if candidate and candidate.status == "ANALYZING":
                    candidate.status = job.payload_json.get("priorStatus", "TRACKING")
            await session.commit()


async def scan_pending_media() -> int:
    from app.services.studio_workflow import advance_assemblies
    await advance_assemblies()
    async with SessionMaker() as session:
        ids = list(await session.scalars(select(StudioMediaJob.id).where(StudioMediaJob.status == "queued")
                                         .order_by(StudioMediaJob.created_at).limit(10)))
    for identifier in ids:
        if not выполняется("studio_media", job_id=str(identifier)):
            await enqueue("studio_media", job_id=str(identifier))
    return len(ids)


async def recover_media_jobs() -> None:
    async with SessionMaker() as session:
        await session.execute(update(StudioMediaJob).where(StudioMediaJob.status == "processing").values(status="queued"))
        await session.commit()
