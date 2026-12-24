"""Durable no-paid-AI recovery using Studio jobs, variants and the existing renderer."""
import json,secrets,uuid
import asyncio
import hashlib
from functools import wraps
from pathlib import Path
from sqlalchemy import select,func
from app.core.errors import Invalid,NotFound,Conflict
from app.db.models import (StudioMediaJob,MediaAsset,SceneDetectionResult,CreativeSource,
    CreativeVariant,StudioOutput,StudioProject,StudioProjectAsset,utcnow)
from app.db.auto_creative_models import CreativeFlow,FlowItem,FlowSource,VideoSuitabilityAnalysis
from app.db.base import SessionMaker
from app.services.storage import storage
from app.services.ai_policy import scoped_context
from app.services.cached_montage_planners import recover_plan

MESSAGES={'RECOVERING_FROM_CACHE':'Используем сохранённый исходник и анализ',
 'FALLBACK_PLANNER_RUNNING':'Пробуем визуальный монтаж без привязки к речи',
 'RECOVERY_PLAN_CREATED':'Монтажный план готов',
 'RECOVERY_PREVIEW_RENDERING':'Создаём preview из сохранённого исходника',
 'RECOVERY_PREVIEW_READY':'Preview готов',
 'ALL_PLANNERS_FAILED':'Сохранённый исходник требует внимания',
 'NEEDS_ATTENTION':'Не удалось завершить восстановление. Исходник и анализ сохранены.'}


def offline_evidence(function):
    @wraps(function)
    async def wrapped(*args,**kwargs):
        with scoped_context(allow_paid_ai_calls=False,cache_only_recovery=True):
            return await function(*args,**kwargs)
    return wrapped


@offline_evidence
async def inputs(session,flow,item):
    source=await session.get(FlowSource,item.source_id) if item.source_id else None
    asset=await session.get(MediaAsset,source.asset_id) if source else None
    if not source or source.creative_flow_id!=flow.id or not asset or asset.user_id!=flow.user_id:
        raise Invalid('Сохранённый исходник не найден','RECOVERY_CACHE_MISSING')
    from app.services.auto_creatives import usable_source
    await usable_source(session,flow,item)
    path=storage.path(asset.source_path)
    if not path.is_file():raise Invalid('Сохранённый файл недоступен','RECOVERY_CACHE_MISSING')
    gate=await session.scalar(select(VideoSuitabilityAnalysis).where(
        VideoSuitabilityAnalysis.creative_flow_id==flow.id,VideoSuitabilityAnalysis.asset_id==asset.id,
        VideoSuitabilityAnalysis.status.in_(['PASS','WARN'])).order_by(VideoSuitabilityAnalysis.created_at.desc()).limit(1))
    from app.services.ai_cache import file_checksum
    checksum=await file_checksum(path)
    if not gate or not (gate.result_json or {}).get('sampling_complete') or (gate.result_json or {}).get('checksum')!=checksum:
        raise Invalid('Нет актуальной сохранённой проверки этого файла','RECOVERY_CACHE_MISSING')
    detected=await session.get(SceneDetectionResult,asset.id)
    folder=storage.path(f'studio/scenes/{flow.user_id}/{asset.id}')
    from app.services.creative_content_type import ContentClassification
    classification=None
    # Files are retained legacy evidence, not a reason to run the classifier again.
    for p in sorted(folder.glob('content-type-*.json'),key=lambda p:p.stat().st_mtime,reverse=True):
        try:
            if p.stat().st_mtime+.5<path.stat().st_mtime:continue
            classification=ContentClassification.model_validate_json(p.read_text(encoding='utf8'));break
        except (ValueError,OSError):continue
    semantics=None
    for p in sorted(folder.glob('semantic-*.json'),key=lambda p:p.stat().st_mtime,reverse=True):
        try:
            if p.stat().st_mtime+.5<path.stat().st_mtime:continue
            data=json.loads(p.read_text(encoding='utf8'))
            if data.get('scenes'):semantics=data;break
        except (ValueError,OSError):continue
    metadata=asset.metadata_json or {}
    if not detected:
        from app.services.source_local_cache import cache_for
        from types import SimpleNamespace
        _,_,_,facts=await cache_for(path,flow.user_id)
        if facts:
            detected=SimpleNamespace(scenes_json=facts['scenes'])
            if not isinstance(metadata.get('videoGateWords'),list):metadata={**metadata,'videoGateWords':facts['words']}
    if not detected or not isinstance(metadata.get('videoGateWords'),list):
        raise Invalid('Сохранённого анализа недостаточно. Платная проверка не запускалась.','RECOVERY_CACHE_MISSING')
    from app.services.creative_understanding import video_extent
    duration,_=await video_extent(path,asset.id,flow.user_id)
    # Respect the last observed decoded frame when container/audio tails are longer.
    extent=max((float(s.get('end',0)) for s in detected.scenes_json),default=duration)
    if extent>0:duration=min(duration,extent)
    words=[w for w in metadata['videoGateWords'] if 0<=float(w['start'])<float(w['end'])<=duration+.002]
    from app.services.creative_diversity import scene_catalog
    catalog=scene_catalog(detected.scenes_json,words,duration)
    if classification is None:
        from app.schemas.autopilot import ContentType
        from app.services.local_montage import TYPES
        kind=TYPES.get(gate.result_json.get('content_type'),'UNKNOWN')
        classification=ContentClassification(content_type=ContentType(kind),confidence=.8 if kind!='UNKNOWN' else .4,
            audio_role='DIALOGUE' if words and kind in {'NARRATIVE','PODCAST','TALKING_HEAD','UGC'} else 'AMBIENCE',
            audio_role_confidence=.6,speech_essential=bool(words and kind in {'NARRATIVE','PODCAST','TALKING_HEAD','UGC'}),
            independent_scenes=False,important_scene_ids=[],episode_groups=[],explanation='Сохранённый Video Gate',warnings=[])
    if not semantics:
        # The optimized analyzer stores representative scene evidence in the DB,
        # not legacy semantic-*.json files. Reuse it without another model call.
        from app.services.scene_analysis_compact import cached_rows
        _,_,_,_,rows=await cached_rows(path,catalog,flow.user_id)
        if rows is not None:semantics={'scenes':[row.model_dump() for row in rows]}
    if not semantics and not gate.result_json.get('analysis_version','').startswith('unified-gate'):
        raise Invalid('Сохранённого анализа недостаточно. Платная проверка не запускалась.','RECOVERY_CACHE_MISSING')
    observed={s['scene_id']:s for s in (semantics or {}).get('scenes',[])}
    for scene in catalog:
        if scene['scene_id'] in observed:scene.update(observed[scene['scene_id']],classificationSource='ai')
    for evidence in gate.result_json.get('scene_observations',[]):
        scene=next((s for s in catalog if s['start']<=evidence['timestamp']<s['end']),None)
        if scene:scene.update(scene_type=evidence['scene_type'],confidence=evidence['confidence'],classificationSource='ai')
    if not any(s.get('classificationSource')=='ai' for s in catalog) and not gate.result_json.get('analysis_version','').startswith('unified-gate'):
        raise Invalid('Сохранённый анализ не содержит проверенных сцен','RECOVERY_CACHE_MISSING')
    previous=await session.get(StudioMediaJob,item.analysis_job_id) if item.analysis_job_id else None
    features=(previous.result_json or {}).get('audioFeatures') if previous else None
    features=features or {'complete':False,'hasAudio':True,'sourceChecksum':checksum,'phraseBoundaries':[0,duration]}
    return source,asset,catalog,words,classification,features,duration,checksum


def operation_data(job):
    result=job.result_json or {};status=result.get('recoveryStatus','RECOVERING_FROM_CACHE')
    if job.status=='failed':status=result.get('recoveryStatus','NEEDS_ATTENTION')
    return {'operation_id':str(job.id),'status':status,'user_status':MESSAGES.get(status,status),
        'paid_ai_calls_allowed':False,'progress':result.get('progress',0),'item_id':job.payload_json.get('itemId'),
        'preview_output_id':result.get('previewOutputId'),'preview_url':result.get('previewUrl'),
        'error':job.error_message,'diagnostics':result.get('localValidation')}


async def request_recovery(session,flow,item,payload,*,retry_failed=False):
    if item.creative_flow_id!=flow.id:raise NotFound('Ролик не найден')
    await session.execute(select(CreativeFlow.id).where(CreativeFlow.id==flow.id).with_for_update())
    await session.execute(select(FlowItem.id).where(FlowItem.id==item.id).with_for_update())
    key='cache-recovery:'+str(item.id)
    existing=await session.scalar(select(StudioMediaJob).where(StudioMediaJob.user_id==flow.user_id,
        StudioMediaJob.kind=='cache_recovery',StudioMediaJob.payload_json['recoveryKey'].as_string()==key))
    if existing:
        if retry_failed and existing.status=='failed':
            await inputs(session,flow,item)
            attempt=int(existing.payload_json.get('recoveryAttempt',0))+1
            if attempt>2:raise Invalid('Повторы восстановления исчерпаны. Проверьте причину ошибки.','RECOVERY_RETRY_EXHAUSTED')
            await prepare_operation(session,flow)
            existing.payload_json={**existing.payload_json,'recoveryAttempt':attempt,
                'productionOperationId':(flow.settings_json or {}).get('autopilot',{}).get('productionOperationId')}
            existing.status='queued';existing.error_message=None
            existing.result_json={**existing.result_json,'recoveryStatus':'RECOVERING_FROM_CACHE','progress':0}
            item.stage='RECOVERING_FROM_CACHE';item.error_message=None
            await session.commit()
            from app.services.tasks import enqueue
            await enqueue('studio_media',job_id=str(existing.id))
        return operation_data(existing)
    source,asset,*_=await inputs(session,flow,item)
    await prepare_operation(session,flow)
    job=StudioMediaJob(user_id=flow.user_id,project_id=item.project_id,asset_id=asset.id,kind='cache_recovery',
        payload_json={**payload.model_dump(),'creativeFlowId':str(flow.id),'itemId':str(item.id),'recoveryKey':key,
            'productionOperationId':(flow.settings_json or {}).get('autopilot',{}).get('productionOperationId')},
        result_json={'recoveryStatus':'RECOVERING_FROM_CACHE','progress':0})
    session.add(job);await session.flush()
    item.data_json={**item.data_json,'recoveryOperationId':str(job.id),'primaryPlannerFailed':True}
    item.stage='RECOVERING_FROM_CACHE';item.error_message=None
    from app.services.autopilot_config import update_state
    update_state(flow,montageRecoveryHold=True)
    from app.services.autopilot_orchestrator import event
    event(flow,'Основной стиль монтажа не подошёл. Используем сохранённый анализ.',item=item)
    await session.commit()
    from app.services.tasks import enqueue
    await enqueue('studio_media',job_id=str(job.id))
    return operation_data(job)


async def prepare_operation(session,flow):
    from app.services.production_operations import enabled,start
    if enabled():
        from app.services.resource_preflight import check
        from app.services.resource_policy import RUNNING,ResourceControlError
        from datetime import timedelta
        operation,_=await start(session,flow)
        if operation is None:raise Invalid('Календарь уже заполнен','CONTENT_BUFFER_FULL')
        health=await check(session,flow,stage='PROCESSING')
        if not health['passed']:raise ResourceControlError(health['code'],health['message'],status='INFRASTRUCTURE_BLOCKED')
        operation.metadata_json={**operation.metadata_json,'recoveryOnly':True}
        operation.status='PLANNING';operation.current_stage='PLANNING';operation.stop_reason=None
        operation.error_code=None;operation.error_message=None;operation.finished_at=None
        operation.expires_at=utcnow()+timedelta(minutes=30)


async def phase(job_id,status,progress,**extra):
    async with SessionMaker() as session:
        job=await session.get(StudioMediaJob,job_id)
        job.result_json={**(job.result_json or {}),**extra,'recoveryStatus':status,'progress':progress}
        await session.commit()


async def finish_review(session,flow,item):
    """An explicit review/skip releases only this source's recovery hold."""
    parent=await session.get(FlowItem,item.parent_id) if item.parent_id else item
    if not parent or not parent.data_json.get('primaryPlannerFailed'):return
    parent.data_json={**parent.data_json,'recoveryHandled':True}
    if parent.stage not in {'SKIPPED','REJECTED'}:parent.stage='RECOVERY_RESOLVED'
    await session.flush()
    unresolved=await session.scalar(select(FlowItem.id).where(FlowItem.creative_flow_id==flow.id,
        FlowItem.kind=='IDEA',FlowItem.id!=parent.id,
        FlowItem.data_json['primaryPlannerFailed'].as_boolean().is_(True),
        FlowItem.stage.not_in(['RECOVERY_RESOLVED','SKIPPED','REJECTED'])).limit(1))
    from app.services.autopilot_config import update_state
    update_state(flow,montageRecoveryHold=bool(unresolved))


async def release_finished_hold(session,flow,item):
    """A finished recovery stays reviewable without stopping unrelated sources."""
    from app.services.autopilot_config import update_state
    await session.flush()
    running=await session.scalar(select(FlowItem.id).where(FlowItem.creative_flow_id==flow.id,
        FlowItem.id!=item.id,FlowItem.kind=='IDEA',FlowItem.stage=='RECOVERING_FROM_CACHE').limit(1))
    update_state(flow,montageRecoveryHold=bool(running))


async def fail_operation(job_id,error):
    async with SessionMaker() as session:
        job=await session.get(StudioMediaJob,job_id)
        job.status='failed';job.error_message=getattr(error,'detail',None) or 'Не удалось создать preview из сохранённого анализа.'
        attempts=getattr(error,'recovery_attempts',[])
        code=getattr(error,'code','ALL_PLANNERS_FAILED' if attempts else 'RECOVERY_RENDER_FAILED')
        job.result_json={**(job.result_json or {}),'recoveryStatus':'ALL_PLANNERS_FAILED' if attempts else 'NEEDS_ATTENTION',
            'attempts':attempts,'errorCode':code}
        item=await session.get(FlowItem,uuid.UUID(job.payload_json['itemId']))
        flow=await session.get(CreativeFlow,uuid.UUID(job.payload_json['creativeFlowId']))
        if item:
            item.stage='NEEDS_ATTENTION';item.error_message=job.error_message
        if flow:
            from app.services.autopilot_exceptions import report
            await report(session,flow,code,job.error_message,item=item,category='EDITING',
                action='Проверить сохранённый исходник или выбрать другой материал',retry=False)
            if item:
                item.data_json={**item.data_json,'recoveryHandled':True}
                await release_finished_hold(session,flow,item)
            from app.services.production_operations import enabled,stop_and_report
            if enabled() and job.payload_json.get('productionOperationId') and flow:
                from app.db.resource_models import AutoCreativeProductionOperation
                operation=await session.get(AutoCreativeProductionOperation,uuid.UUID(job.payload_json['productionOperationId']))
                if operation:await stop_and_report(session,flow,operation,'NEEDS_ATTENTION',code,job.error_message)
        await session.commit()


async def execute(job):
    with scoped_context(allow_paid_ai_calls=False,cache_only_recovery=True):
        await phase(job.id,'FALLBACK_PLANNER_RUNNING',10)
        async with SessionMaker() as session:
            flow=await session.get(CreativeFlow,uuid.UUID(job.payload_json['creativeFlowId']))
            item=await session.get(FlowItem,uuid.UUID(job.payload_json['itemId']))
            if not flow or flow.user_id!=job.user_id or not item or item.creative_flow_id!=flow.id:raise NotFound('Ролик не найден')
            source,asset,catalog,words,classification,features,duration,checksum=await inputs(session,flow,item)
            from app.services.autopilot_config import configuration
            cfg=configuration(flow)
            plan,diagnostics=recover_plan(catalog,classification,features,words,duration,asset_id=asset.id,
                minimum=cfg.min_seconds,maximum=cfg.max_seconds,language=cfg.strategy.source_language,
                platform=cfg.publishing.platforms[0],strategy=job.payload_json.get('fallback_strategy','AUTO'))
            plan.update(sourceChecksum=checksum,semanticAnalysis={'status':'COMPLETED','source':'EXISTING_CACHE'},
                productionOperationId=job.payload_json.get('productionOperationId'),
                campaignRules={'minDurationSec':cfg.min_seconds,'caption':'','hashtags':[]},recoveryOperationId=str(job.id))
            await phase(job.id,'RECOVERY_PLAN_CREATED',30,localValidation=diagnostics)
            project=await session.get(StudioProject,item.project_id) if item.project_id else None
            if not project:
                project=StudioProject(user_id=flow.user_id,name='Восстановление · '+item.title[:160],
                    settings_json={'creativeFlowId':str(flow.id),'creativeVariationEnabled':True})
                session.add(project);await session.flush();item.project_id=project.id
            if project.user_id!=job.user_id:raise NotFound('Проект не найден')
            if not await session.get(StudioProjectAsset,(project.id,asset.id)):
                session.add(StudioProjectAsset(project_id=project.id,asset_id=asset.id,position=0))
            record=await session.scalar(select(CreativeSource).where(CreativeSource.user_id==job.user_id,CreativeSource.asset_id==asset.id))
            if not record:
                record=CreativeSource(user_id=job.user_id,asset_id=asset.id,license_type=source.rights_status)
                session.add(record);await session.flush()
            variant=await session.scalar(select(CreativeVariant).where(CreativeVariant.analysis_job_id==job.id,CreativeVariant.plan_index==0))
            if not variant:
                variant=CreativeVariant(user_id=job.user_id,project_id=project.id,source_id=record.id,
                    analysis_job_id=job.id,plan_index=0,plan_json=plan,generation_seed=secrets.randbits(63))
                session.add(variant);await session.flush()
            plan.update(variantId=str(variant.id),analysisJobId=str(job.id));variant.plan_json=plan
            output=await session.get(StudioOutput,variant.preview_output_id) if variant.preview_output_id else None
            if not output:
                last=await session.scalar(select(func.max(StudioOutput.variant_number)).where(StudioOutput.project_id==project.id)) or 0
                output=StudioOutput(project_id=project.id,variant_number=last+1,kind='preview',generation_seed=variant.generation_seed,
                    metadata_json={'creative':plan,'allow_paid_ai_calls':False})
                session.add(output);await session.flush();variant.preview_output_id=output.id
            elif output.status.value!='ready':
                output.status='queued';output.metadata_json={**output.metadata_json,'creative':plan,'allow_paid_ai_calls':False,
                    'resourceAttempt':job.payload_json.get('recoveryAttempt',0)}
            child=await session.scalar(select(FlowItem).where(FlowItem.creative_flow_id==flow.id,FlowItem.dedup_key=='recovery:'+str(job.id)))
            if not child:
                child=FlowItem(creative_flow_id=flow.id,parent_id=item.id,kind='VARIANT',dedup_key='recovery:'+str(job.id),
                    title=item.title,source_id=source.id,candidate_id=item.candidate_id,project_id=project.id,analysis_job_id=job.id,
                    variant_id=variant.id,preview_output_id=output.id,stage='CREATING',data_json={'plan':plan,'recoveryFromCache':True})
                session.add(child)
            current=await session.get(StudioMediaJob,job.id)
            current.project_id=project.id
            current.result_json={**current.result_json,'plans':[plan],'previewOutputId':output.id,'localValidation':diagnostics}
            await session.commit();output_id=output.id;child_id=child.id
        await phase(job.id,'RECOVERY_PREVIEW_RENDERING',55,previewOutputId=output_id)
        from app.services.studio_render import _render_one
        await _render_one(output_id)
        # Another shared renderer can claim the durable output first. Observe it;
        # never create a second preview or report its processing state as failure.
        for _ in range(300):
            async with SessionMaker() as pending_session:
                pending=await pending_session.get(StudioOutput,output_id)
                if pending.status.value!='processing':break
            await asyncio.sleep(2)
        async with SessionMaker() as session:
            output=await session.get(StudioOutput,output_id)
            if output.status.value!='ready' or not output.output_path:raise ValueError('Не удалось создать preview из сохранённого исходника')
            from app.services import ffmpeg as ff
            info=await ff.probe(storage.path(output.output_path))
            if not info.has_video or (info.width,info.height)!=(540,960) or abs(info.duration-plan['duration'])>.15:
                raise ValueError('Preview не прошёл локальную проверку формата и длительности')
            await ff.run([ff.ffmpeg_bin(),'-v','error','-xerror','-i',str(storage.path(output.output_path)),'-f','null','-'],timeout=180,what='проверка recovery preview')
            output_checksum=hashlib.sha256(storage.path(output.output_path).read_bytes()).hexdigest()
            current=await session.get(StudioMediaJob,job.id)
            audio_check=(current.result_json or {}).get('renderedAudioCheck')
            if not audio_check or audio_check.get('outputChecksum')!=output_checksum:
                from app.services.creative_audio import check_rendered_audio
                audio_check=await check_rendered_audio(storage.path(asset.source_path),storage.path(output.output_path),
                    plan,output.metadata_json['renderTimeline'])
                audio_check={**audio_check,'outputChecksum':output_checksum}
            if audio_check['status']=='FAIL':raise Invalid('Звук готового ролика не соответствует монтажу','RECOVERY_AUDIO_QA_FAILED')
            child=await session.get(FlowItem,child_id);item=await session.get(FlowItem,uuid.UUID(job.payload_json['itemId']))
            warnings=[w for w in plan['creationWarnings'] if audio_check['status']!='PASS' or w!='Проверка звука не завершена']
            child.stage='NEEDS_ATTENTION';child.qa_json={'status':'WARNINGS','errors':[],
                'warnings':warnings,'components':{'technical':{'status':'PASS'},'creative':{'status':'NOT_CHECKED'},
                    'audio':{'status':'WARN','synchronization':audio_check}}}
            item.stage='RECOVERY_PREVIEW_READY';item.error_message=None
            item.data_json={**item.data_json,'recoveryHandled':True}
            await release_finished_hold(session,flow,item)
            current=await session.get(StudioMediaJob,job.id)
            current.result_json={**current.result_json,'recoveryStatus':'RECOVERY_PREVIEW_READY','progress':100,
                'previewUrl':f'/api/studio/outputs/{output.id}/file','paidAiCalls':0,'errorCode':None,'attempts':[],
                'renderedAudioCheck':audio_check}
            from app.services.autopilot_exceptions import resolve
            await resolve(session,flow,code='RECOVERY_RENDER_FAILED',item=item)
            from app.services.production_operations import enabled,stop_and_report
            if enabled() and job.payload_json.get('productionOperationId'):
                from app.db.resource_models import AutoCreativeProductionOperation
                operation=await session.get(AutoCreativeProductionOperation,uuid.UUID(job.payload_json['productionOperationId']))
                if operation:await stop_and_report(session,flow,operation,'NEEDS_ATTENTION','RECOVERY_PREVIEW_READY',
                    'Preview создан из сохранённого анализа без AI. Просмотрите его перед публикацией.')
                if operation:
                    from app.services.production_operations import release_recovery_review
                    await release_recovery_review(session,flow,operation)
            await session.commit()
            return output.output_path,current.result_json
