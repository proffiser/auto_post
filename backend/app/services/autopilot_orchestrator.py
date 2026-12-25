"""Lifecycle decisions over existing provider, editing, rendering and publication jobs."""
import math,uuid
from datetime import datetime,timedelta
from sqlalchemy import select
from app.core.config import settings
from app.core.errors import Invalid,Conflict
from app.db.models import CreativeCandidate,MediaAsset,StudioMediaJob,StudioOutput,utcnow
from app.db.auto_creative_models import CreativeFlow,CreativeFlowJob,FlowItem,FlowSource,DownloadSourceJob
from app.db.autopilot_models import AutoCreativePlacement
from app.services.autopilot_config import configuration,state,update_state,strategy_hash,calibrated,effective_approval_mode
from app.services.autopilot_exceptions import report,resolve


def event(flow,message,*,item=None):
    events=list(state(flow).get('events',[]))
    entry={'message':message,'at':utcnow().isoformat(),'itemId':str(item.id) if item else None}
    if events and events[-1]['message']==message and events[-1].get('itemId')==entry['itemId']:return
    update_state(flow,events=[*events,entry][-100:])


def _time(value):
    from app.services.auto_creatives import utc
    try:return utc(datetime.fromisoformat(value))
    except (ValueError,TypeError):return None


def job_allowed(flow,stage):
    if not settings.auto_creatives_v2_enabled:return False
    if state(flow).get('montageRecoveryHold') and stage in {'DISCOVERY','VIDEO_ANALYSIS','VIDEO_ACQUISITION','SOURCE_DOWNLOAD'}:return False
    if state(flow).get('aiControlPause') and stage in {'DISCOVERY','VIDEO_ANALYSIS','VARIANT_PLANNING','WINNER_MUTATION','FINAL_CAPTION'}:
        return False
    until=_time(state(flow).get('aiUnavailableUntil'))
    return not (until and until>utcnow() and stage in {'DISCOVERY','VIDEO_ANALYSIS','VARIANT_PLANNING','WINNER_MUTATION','FINAL_CAPTION'})


async def creation_need(session,flow):
    from app.services.autopilot_views import buffer_state
    buffer=await buffer_state(session,flow);cfg=configuration(flow)
    from app.services.autopilot_config import preview_only
    if not buffer['accountCount'] and not preview_only(flow):return 0
    needed=buffer['missingCount']
    # The calendar cap is absolute, including during calibration. Never buy
    # ten reviews for a three-slot calendar that is already fully covered.
    if needed<=0:return 0
    if not preview_only(flow) and not calibrated(flow):
        remaining=max(0,cfg.calibration_target-int(state(flow).get('calibrationCompleted',0)))
        awaiting=buffer['awaitingApprovalCount']+buffer['creatingCount']
        needed=max(0,min(remaining-awaiting,buffer['requiredCount']-buffer['readyCount']-buffer['scheduledCount']-awaiting))
    return needed


async def cached_sources(session,flow,needed):
    """Reuse this flow's explicitly permitted files, including a failed legacy source."""
    if needed<=0:return 0
    from app.services.auto_creative_search import request_video_check,current_gate,create_when_allowed
    from app.services.creative_mining_provider import ReferenceMetadata
    from app.services import auto_creatives as auto,creative_mining
    cfg=configuration(flow);count=0
    sources=list(await session.scalars(select(FlowSource).where(FlowSource.creative_flow_id==flow.id,
        FlowSource.rights_confirmed.is_(True),FlowSource.usage_mode=='DIRECT_SOURCE')))
    for source in sources:
        from app.services.autopilot_config import selected_files_only
        if selected_files_only(flow) and source.asset_id not in cfg.strategy.source_asset_ids:continue
        if source.metadata_json.get('autopilotSelectedAsset') and (source.asset_id not in cfg.strategy.source_asset_ids or not cfg.strategy.source_rights_confirmed):continue
        if count>=math.ceil(needed/cfg.variants_per_idea):break
        asset=await session.get(MediaAsset,source.asset_id)
        if not asset or asset.status!='ready' or (asset.duration_ms or 0)<cfg.min_seconds*1000:continue
        from app.services.storage import storage
        if not asset.source_path or not storage.path(asset.source_path).is_file():continue
        candidate=await session.get(CreativeCandidate,source.candidate_id) if source.candidate_id else None
        if candidate is None:
            meta=ReferenceMetadata('own_storage',str(asset.id),'nerra://asset/'+str(asset.id),asset.filename,'',None,None,
                None,round(asset.duration_ms/1000),None,None,None,None,cfg.strategy.source_language,None)
            candidate=await creative_mining.upsert_candidate(session,flow.user_id,meta)
            # Explicit, pre-existing processing rights are carried forward;
            # uploading an arbitrary reference never establishes these rights.
            status=source.rights_status if source.rights_status not in {'UNKNOWN','BLOCKED'} else source.usage_type
            if status not in auto.USABLE:continue
            candidate.metadata_json={**candidate.metadata_json,'rightsStatus':status,'ownedAssetId':str(asset.id)}
            source.candidate_id=candidate.id
        item=await auto.attach_idea(session,flow,candidate)
        if item.data_json.get('feedbackRejected') or item.stage=='SKIPPED':continue
        from app.services.autopilot_source_recovery import retire_unusable_montage
        if await retire_unusable_montage(session,flow,item):continue
        if not item.analysis_job_id:
            failed=await session.scalar(select(CreativeFlowJob).where(CreativeFlowJob.creative_flow_id==flow.id,
                CreativeFlowJob.entity_id==item.id,CreativeFlowJob.stage=='VARIANT_PLANNING',CreativeFlowJob.status=='FAILED')
                .order_by(CreativeFlowJob.created_at.desc()).limit(1))
            if failed and item.data_json.get('autopilotHandledPlanningFailure')!=str(failed.id):
                await job_failed(session,flow,failed,item,failed.error_message or 'Не удалось подготовить монтаж')
                continue
        retry_at=_time(item.data_json.get('autopilotRetryAt'))
        if retry_at and retry_at>utcnow():continue
        planning_retry=_time(item.data_json.get('autopilotPlanningRetryAt'))
        if planning_retry and planning_retry>utcnow():continue
        if int(item.data_json.get('autopilotPlanningAttempts',0))>=2:continue
        if item.data_json.get('autopilotPlanningRetryPending'):
            item.data_json={**item.data_json,'revision':int(item.data_json.get('revision',0))+1,
                'autopilotPlanningRetryAt':None,'autopilotPlanningRetryPending':False}
        if int(item.data_json.get('autopilotSourceAttempts',0))>=3:continue
        job=await session.get(StudioMediaJob,item.analysis_job_id) if item.analysis_job_id else None
        if job and job.status=='failed' and not item.data_json.get('autopilotLegacy') and int(item.data_json.get('autopilotPlanningAttempts',0))>=2:continue
        if job and job.status in {'queued','processing','ready'} and not item.data_json.get('autopilotLegacy'):continue
        if item.data_json.get('autopilotLegacy') or job and job.status in {'failed','cancelled'}:
            history=list(item.data_json.get('analysisAttempts',[]))
            if job:history.append({'jobId':str(job.id),'status':job.status,'error':job.error_message})
            item.data_json={**item.data_json,'autopilotLegacy':False,'analysisAttempts':history,
                'revision':int(item.data_json.get('revision',0))+1,'autopilotRetryPending':True,
                'autopilotPlanningAttempts':0 if item.data_json.get('autopilotLegacy') else int(item.data_json.get('autopilotPlanningAttempts',0))+1}
            item.analysis_job_id=None
        item.source_id=source.id;item.error_message=None
        item.data_json={**item.data_json,'studioCreationRequested':True,'autopilotSourceRequested':True}
        try:
            async with session.begin_nested():
                scoped=auto.AtomicSession(session)
                gate=await current_gate(scoped,flow,item)
                if gate and gate.status=='REJECT':continue
                if not gate or gate.status=='FAILED':gate=await request_video_check(scoped,flow,item,asset=asset,retry=bool(gate))
                if gate.status in {'PASS','WARN'}:await create_when_allowed(scoped,flow,item,gate)
                else:item.stage='CHECKING'
        except (Invalid,Conflict) as exc:
            await session.refresh(item)
            from app.services.autopilot_source_recovery import retire
            await retire(session,flow,item,exc.code,exc.detail)
            continue
        count+=1
    return count


async def advance_ready(session,flow,item):
    if not item:return False
    if item.kind=='VARIANT' and item.stage in {'CREATING','FULL_RENDER'}:
        ident=item.preview_output_id if item.stage=='CREATING' else item.output_id
        output=await session.get(StudioOutput,ident) if ident else None
        return not ident or not output or output.status.value in {'ready','failed','cancelled'}
    if item.kind=='IDEA' and item.stage=='CREATING':
        analysis=await session.get(StudioMediaJob,item.analysis_job_id) if item.analysis_job_id else None
        return not analysis or analysis.status in {'ready','failed','cancelled'}
    if item.kind=='IDEA' and item.stage=='DOWNLOADING':
        from app.services.auto_creative_search import current_gate
        gate=await current_gate(session,flow,item)
        if gate and gate.status not in {'PASS','WARN','FAILED','REJECT'}:return False
        operation=await session.scalar(select(DownloadSourceJob).where(DownloadSourceJob.item_id==item.id))
        if operation and operation.import_job_id:
            from app.db.models import ImportJob
            imported=await session.get(ImportJob,operation.import_job_id)
            return not imported or imported.status.value in {'ready','failed','cancelled'}
        return True
    return False


async def queue_ready_advance(session,flow,item):
    """Wake completed work without waiting for the flow's next discovery pass."""
    from app.services.autopilot_config import is_autopilot
    if (not settings.auto_creatives_v2_enabled or flow.status!='ACTIVE' or not is_autopilot(flow)
            or item.creative_flow_id!=flow.id or item.data_json.get('autopilotLegacy')):return None
    if await advance_ready(session,flow,item):
        from app.services.auto_creatives import queue_job
        return await queue_job(session,flow,'ADVANCE',item=item,key=f'advance:{item.id}:{int(utcnow().timestamp()//15)}')
    return None


async def reconcile(session,flow,*,search=True):
    from app.services import auto_creatives as auto
    from app.services.autopilot_accounts import account_pool
    from app.services.autopilot_views import buffer_state,flow_items,current_items
    from app.services.autopilot_schedule import reserve
    from app.services.autopilot_service import automatic_blockers
    if not settings.auto_creatives_v2_enabled or flow.status!='ACTIVE':return
    from app.services.production_operations import enabled as controlled
    if controlled():
        from app.services.resource_ledger import active_for_flow
        from app.services.resource_policy import RUNNING
        from app.services.production_operations import complete_if_ready
        operation=await active_for_flow(session,flow.id)
        if operation:
            await complete_if_ready(session,flow,operation)
            if operation.active_slot and operation.status not in RUNNING:return
    # Retain and recover paid-for evidence before purchasing replacements.
    pending=await session.scalar(select(FlowItem.id).where(FlowItem.creative_flow_id==flow.id,
        FlowItem.kind=='IDEA',FlowItem.stage=='RECOVERING_FROM_CACHE') .limit(1))
    if pending:search=False
    cfg=configuration(flow);s=state(flow)
    from app.services.autopilot_config import preview_only
    preview=preview_only(flow)
    from app.services.autopilot_campaigns import own_campaign
    campaign=await own_campaign(session,flow.user_id,cfg.campaign_id)
    from app.schemas.autopilot import CampaignProfile
    if CampaignProfile.model_validate(campaign.settings_json)!=CampaignProfile.model_validate(s.get('campaignSnapshot') or {}):
        await report(session,flow,'CAMPAIGN_SETTINGS_CHANGED','Требования кампании изменились. Проверьте настройки автопилота.',
            category='SETTINGS',severity='BLOCKING',action='Поставить на паузу и подтвердить актуальные настройки')
        return
    await resolve(session,flow,code='CAMPAIGN_SETTINGS_CHANGED')
    if s.get('confirmedStrategyHash')!=strategy_hash(cfg):
        await report(session,flow,'STRATEGY_CONFIRMATION_REQUIRED','Тема изменилась и требует подтверждения.',
            category='SETTINGS',severity='BLOCKING',action='Подтвердить понимание темы');return
    await resolve(session,flow,code='STRATEGY_CONFIRMATION_REQUIRED')
    from app.services.autopilot_accounts import refresh_selected_devices
    if not preview:await refresh_selected_devices(session,flow)
    accounts,ready,details=await account_pool(session,flow)
    if len(ready)!=len(accounts):
        await report(session,flow,'ACCOUNT_NOT_READY',f'Для публикации недоступны аккаунты: {len(accounts)-len(ready)}.',
            category='PUBLICATION',severity='BLOCKING',action='Проверить подключение аккаунтов и устройств',
            metadata={'accounts':[d for d in details if not d['ready']]})
    else:await resolve(session,flow,code='ACCOUNT_NOT_READY')
    if not accounts and not preview:await report(session,flow,'ACCOUNTS_REQUIRED','Не выбраны аккаунты для календаря.',category='SETTINGS',severity='BLOCKING',action='Выбрать аккаунты')
    else:await resolve(session,flow,code='ACCOUNTS_REQUIRED')
    items=current_items(await flow_items(session,flow))
    initial_buffer=await buffer_state(session,flow,accounts,items)
    allow_new_content=initial_buffer['missingCount']>0
    if allow_new_content:
        from app.services.autopilot_optimization import resume_deferred
        await resume_deferred(session,flow)
    else:update_state(flow,contentBufferStatus='CONTENT_BUFFER_FULL')
    for item in items:
        if item.kind=='IDEA' and not allow_new_content:continue
        from app.services.autopilot_source_recovery import refresh_changed_policy
        if await refresh_changed_policy(session,flow,item):continue
        retry_at=_time(item.data_json.get('autopilotRetryAt'))
        if (item.kind=='IDEA' and item.stage=='NEEDS_ATTENTION' and retry_at and retry_at<=utcnow()
                and int(item.data_json.get('autopilotSourceAttempts',0))<3 and job_allowed(flow,'VIDEO_ANALYSIS')):
            from app.services.auto_creative_search import request_video_check
            from app.services.autopilot_source_availability import defer_acquisition
            candidate=await session.get(CreativeCandidate,item.candidate_id) if item.candidate_id else None
            if candidate and await defer_acquisition(session,flow,candidate):continue
            try:
                asset=None
                if item.source_id:
                    source=await session.get(FlowSource,item.source_id)
                    asset=await session.get(MediaAsset,source.asset_id) if source else None
                operation=await session.scalar(select(DownloadSourceJob).where(DownloadSourceJob.item_id==item.id))
                if operation and operation.status in {'FAILED','BLOCKED'}:
                    from app.services.auto_creative_sources import request_creation
                    from app.schemas.auto_creatives import CandidateCreation
                    await request_creation(session,flow,item,CandidateCreation(creative_flow_id=flow.id,retry=True),flow.user_id)
                else:
                    async with session.begin_nested():await request_video_check(auto.AtomicSession(session),flow,item,asset=asset,retry=True)
                item.data_json={**item.data_json,'autopilotRetryAt':None}
                await resolve(session,flow,item=item)
            except (Invalid,Conflict) as exc:
                await session.refresh(item)
                item.data_json={**item.data_json,'autopilotRetryAt':None}
                from app.services.autopilot_source_recovery import retire
                await retire(session,flow,item,exc.code,exc.detail)
        await queue_ready_advance(session,flow,item)
        if item.kind=='IDEA' and item.stage=='IDEAS' and item.data_json.get('videoGate'):
            if await creation_need(session,flow)>0:
                from app.services.auto_creative_search import current_gate,create_when_allowed
                gate=await current_gate(session,flow,item)
                if gate:
                    try:
                        async with session.begin_nested():await create_when_allowed(auto.AtomicSession(session),flow,item,gate)
                    except (Invalid,Conflict) as exc:
                        await session.refresh(item)
                        from app.services.autopilot_source_recovery import retire
                        await retire(session,flow,item,exc.code,exc.detail)
        if (item.kind=='IDEA' and item.stage=='NEEDS_ATTENTION' and item.error_message
                and not item.data_json.get('autopilotRetryAt') and not item.data_json.get('autopilotPlanningRetryAt')):
            await report(session,flow,'ITEM_CREATION_FAILED',item.error_message,item=item,category='EDITING',
                action='Пересоздать или пропустить ролик',retry=True)
    mode=effective_approval_mode(flow)
    effective_auto=not preview and mode in {'WARNINGS_ONLY','AUTO'}
    if s.get('effectiveApprovalMode')!=mode:
        update_state(flow,effectiveApprovalMode=mode)
        if effective_auto:event(flow,'Калибровка завершена. Планируем прошедшие проверку ролики автоматически')
    blockers=await automatic_blockers(session,flow,accounts,ready) if effective_auto else []
    if effective_auto and blockers:
        await report(session,flow,'AUTO_NOT_READY','Автоматическое планирование пока недоступно: '+'. '.join(blockers),
            category='SETTINGS',severity='BLOCKING',action='Проверить готовность автопубликации')
    else:await resolve(session,flow,code='AUTO_NOT_READY')
    from app.services.autopilot_actions import auto_approve,queue_final_caption,publish_placement
    from app.services.autopilot_correction import repair_preview
    for item in items:
        if item.kind!='VARIANT':continue
        try:
            async with session.begin_nested():
                if await repair_preview(session,flow,item):continue
                if (not preview and item.stage=='REVIEW' and item.preview_output_id
                        and item.data_json.get('operatorApprovalIntent')==item.preview_output_id
                        and item.qa_json.get('status')=='PASSED' and not item.qa_json.get('warnings') and not item.qa_json.get('errors')):
                    from app.services.autopilot_actions import review
                    await review(session,flow,item,item.preview_output_id,True)
                    item.data_json={**item.data_json,'operatorApprovalIntent':None}
                if item.stage=='REVIEW' and effective_auto and not blockers:
                    if item.qa_json.get('status')=='PASSED' and not item.qa_json.get('warnings') and not item.qa_json.get('errors'):
                        await auto_approve(session,flow,item)
                if not preview and item.stage=='READY_TO_PUBLISH':await queue_final_caption(session,flow,item)
        except (Invalid,Conflict) as exc:
            await session.refresh(item);await session.refresh(flow)
            await report(session,flow,exc.code,exc.detail,item=item,category='QA',action='Проверить ролик',retry=False)
    available=[i for i in items if i.kind=='VARIANT' and i.stage=='READY_TO_PUBLISH' and i.approved_at
        and not i.qa_json.get('errors') and (not cfg.publishing.auto_description or cfg.publishing.caption.strip()
            or i.data_json.get('publicationCaption',{}).get('status')=='READY')]
    placements=await reserve(session,flow,ready,available)
    if placements:event(flow,f'В календарь добавлено {len(placements)} роликов')
    if not preview and not state(flow).get('trialOnly',True):
        for placement in await session.scalars(select(AutoCreativePlacement).where(AutoCreativePlacement.flow_id==flow.id,
                AutoCreativePlacement.status=='PLANNED')):
            try:
                async with session.begin_nested():await publish_placement(session,flow,placement)
            except (Invalid,Conflict) as exc:
                await session.refresh(placement);await session.refresh(flow)
                item=await session.get(FlowItem,placement.item_id)
                if not placement.post_id and exc.code in {'PUBLICATION_TIME_PASSED','PUBLICATION_TIME_CONFLICT','ACCOUNT_NOT_READY'}:
                    placement.status='CANCELLED';placement.version+=1
                    event(flow,'Аккаунт или время недоступны. Подбираем другое место в календаре',item=item)
                    continue
                await report(session,flow,exc.code,exc.detail,item=item,category='PUBLICATION',action='Проверить публикацию',retry=False)
    buffer=await buffer_state(session,flow,accounts,items)
    update_state(flow,bufferSnapshot={k:v.isoformat() if hasattr(v,'isoformat') else v for k,v in buffer.items()})
    needed=await creation_need(session,flow)
    from app.services.production_operations import enabled as resource_control,complete_if_ready,start as start_operation
    if resource_control():
        from app.services.resource_ledger import active_for_flow
        operation=await active_for_flow(session,flow.id)
        await complete_if_ready(session,flow,operation)
        if operation and operation.active_slot and operation.status not in {'CREATED','PREFLIGHT','SEARCHING','FILTERING','ANALYZING','ACQUIRING_SOURCE','PLANNING','RENDERING_PREVIEW','QA','READY'}:return
    if not search or needed<=0:return
    if resource_control():
        cooldown=_time(state(flow).get('productionCooldownUntil'))
        if cooldown and cooldown>utcnow():return
        operation,_=await start_operation(session,flow,automatic=True)
        if operation is None:return
        from app.services.resource_reuse import ready_preview,missing_preview
        if await missing_preview(session,flow,operation):return
        if await ready_preview(session,flow,operation):return
    # Calibration is a small review batch. Finish its queued renders before
    # starting a long discovery run that would hold this flow's job lock.
    if not calibrated(flow) and any(i.kind=='VARIANT' and i.stage in {'CREATING','FULL_RENDER'} for i in items):return
    if not job_allowed(flow,'DISCOVERY'):return
    added=await cached_sources(session,flow,needed)
    if added:
        await resolve(session,flow,code='SELECTED_SOURCES_EXHAUSTED')
        event(flow,f'Получены доступные исходники из хранилища: {added}');return
    from app.services.autopilot_config import selected_files_only
    if selected_files_only(flow):
        await report(session,flow,'SELECTED_SOURCES_EXHAUSTED',
            'Выбранных файлов недостаточно для запланированного объёма. Добавьте исходники или разрешите автоматический поиск.',
            category='SOURCE',action='Добавить файлы или изменить правила источников')
        return
    await resolve(session,flow,code='SELECTED_SOURCES_EXHAUSTED')
    from app.services.autopilot_discovery import continue_ranked
    if await continue_ranked(session,flow,needed):return
    source_until=_time(state(flow).get('youtubeDownloadUnavailableUntil'))
    if source_until and source_until>utcnow():return
    from app.services.autopilot_source_availability import discovery_blocked
    if await discovery_blocked(session,flow):return
    # Do not keep buying new rankings when the operator already has enough
    # unlicensed choices for this buffer. Permitted/deferred sources above
    # still advance; confirming rights or rejecting choices reopens discovery.
    permissions=sum(i.kind=='IDEA' and i.stage=='NEEDS_ATTENTION' and bool(i.data_json.get('needsSourceRights')) for i in items)
    if cfg.strategy.source_policy!='OPEN_LICENSES' and not cfg.strategy.source_channel_ids and permissions>=max(1,math.ceil(needed/cfg.variants_per_idea)*2):return
    pending=list(await session.scalars(select(FlowItem).where(FlowItem.creative_flow_id==flow.id,FlowItem.kind=='IDEA',
        FlowItem.stage.in_(['CHECKING','DOWNLOADING','CREATING']))))
    active_checks=any(not i.data_json.get('autopilotLegacy') and not i.data_json.get('videoCheckDeferred')
        and (i.stage!='CHECKING' or i.data_json.get('videoGateId')) for i in pending)
    if active_checks:return
    if resource_control():
        from app.services.production_operations import admit_discovery
        from app.db.resource_models import OperationResourceBudget
        operation=await admit_discovery(session,flow)
        if operation is None:return
        await auto.queue_job(session,flow,'DISCOVERY',key='production-discovery:'+str(operation.id)+':'+str(
            (await session.get(OperationResourceBudget,operation.youtube_budget_id)).used_json.get('used_search_cycles',0)))
        update_state(flow,forceDiscovery=False,manualRunKey=None)
        return
    due=not flow.next_run_at or auto.utc(flow.next_run_at)<=utcnow() or state(flow).get('forceDiscovery')
    provider_until=_time(state(flow).get('providerUnavailableUntil'))
    if provider_until and provider_until>utcnow() and not state(flow).get('forceDiscovery'):return
    if due:
        running=await session.scalar(select(CreativeFlowJob.id).where(CreativeFlowJob.creative_flow_id==flow.id,
            CreativeFlowJob.stage=='DISCOVERY',CreativeFlowJob.status.in_(['QUEUED','RUNNING'])).limit(1))
        if not running:
            intent=state(flow).get('manualRunKey') if state(flow).get('forceDiscovery') else None
            await auto.queue_job(session,flow,'DISCOVERY',key='autopilot-discovery:'+(intent or str(int(utcnow().timestamp()//300))))
            update_state(flow,forceDiscovery=False,manualRunKey=None,providerUnavailableUntil=None);flow.next_run_at=utcnow()+timedelta(minutes=15)
            event(flow,'Ищем материалы для незаполненных слотов календаря')


async def job_failed(session,flow,job,item,message,*,retry_after=None):
    """Bound retries and isolate an item; never turn a failed upload into a new publish attempt."""
    from app.services import auto_creatives as auto
    from app.services.production_operations import enabled as resource_control
    if resource_control() and getattr(job,'operation_id',None) and job.stage=='VARIANT_PLANNING' and item:
        from app.services.autopilot_source_recovery import retire_unusable_montage
        recovered=await retire_unusable_montage(session,flow,item)
        if recovered and item.stage=='RECOVERING_FROM_CACHE':return
        from app.db.resource_models import AutoCreativeProductionOperation as Operation
        from app.services.production_operations import stop_and_report
        operation=await session.get(Operation,job.operation_id)
        if operation:
            await stop_and_report(session,flow,operation,'NEEDS_ATTENTION','ALL_PLANNERS_FAILED',
                'Локальные способы монтажа не дали готового ролика. Исходник и анализ сохранены; новый поиск остановлен.')
        return
    if resource_control() and getattr(job,'operation_id',None) and (job.error_code in {'INSUFFICIENT_SPACE','WORKER_INTERRUPTED','FFMPEG_NOT_FOUND',
            'DOWNLOADER_UNAVAILABLE','RESOURCE_BUDGET_EXHAUSTED','OPERATION_DEADLINE_EXCEEDED'}):
        from app.db.resource_models import AutoCreativeProductionOperation as Operation
        from app.services.production_operations import stop_and_report
        operation=await session.get(Operation,job.operation_id)
        if operation:
            status='INFRASTRUCTURE_BLOCKED' if job.error_code in {'INSUFFICIENT_SPACE','FFMPEG_NOT_FOUND','DOWNLOADER_UNAVAILABLE'} else 'NO_PROGRESS'
            await stop_and_report(session,flow,operation,status,job.error_code,message)
        return
    transient_ai=job.error_code in {'AI_SERVICE_UNAVAILABLE','AI_CONNECTION_ERROR','AI_RATE_LIMITED'}
    ai_error=transient_ai or job.error_code in {'AI_AUTH_REQUIRED','AI_ACCESS_DENIED','AI_QUOTA_EXHAUSTED'} or any(
        v in message.casefold() for v in ('баланс ии','ключ ии','ключ модели','ии-сервис сейчас недоступен','ai-проверка не подключена'))
    blocked_ai=ai_error and not transient_ai
    wait_seconds=60
    if isinstance(retry_after,(int,float)) and not isinstance(retry_after,bool) and math.isfinite(retry_after):
        wait_seconds=max(wait_seconds,min(86400,retry_after))
    if ai_error:
        previous_until=_time(state(flow).get('aiUnavailableUntil'))
        if transient_ai and previous_until:
            wait_seconds=max(wait_seconds,(previous_until-utcnow()).total_seconds())
        update_state(flow,aiUnavailableUntil=(utcnow()+timedelta(seconds=wait_seconds if transient_ai else 3600)).isoformat())
        await report(session,flow,'AI_SERVICE_UNAVAILABLE',message,category='PIPELINE',severity='ERROR',
            action='Проверить доступ к AI-сервису; повтор будет после ожидания',retry=True)
    source_failure=job.stage in {'VIDEO_ACQUISITION','SOURCE_DOWNLOAD','VIDEO_ANALYSIS'}
    if item and job.stage in {'ADVANCE','VARIANT_PLANNING'} and not ai_error:
        from app.services.autopilot_source_recovery import retire_unusable_montage
        if await retire_unusable_montage(session,flow,item):
            flow.last_error=None;flow.next_run_at=utcnow()+timedelta(minutes=2)
            return
    if item:
        if item.kind=='VARIANT' and item.approved_at and job.stage=='ADVANCE':
            item.approved_at=None
            approvals=dict(state(flow).get('calibrationApprovals',{}));approvals.pop(str(item.id),None)
            update_state(flow,calibrationApprovals=approvals,calibrationCompleted=len(approvals))
        category='SOURCE' if source_failure else 'EDITING' if job.stage in {'VARIANT_PLANNING','ADVANCE'} else 'QA'
        if source_failure:
            attempts=int(item.data_json.get('autopilotSourceAttempts',0))+(0 if blocked_ai else 1)
            if job.error_code=='YOUTUBE_PROVIDER_CHALLENGE':
                from app.services.autopilot_source_availability import provider_challenged
                await provider_challenged(session,flow)
            elif job.error_code in {'YOUTUBE_SOURCE_SESSION_UNAVAILABLE','YOUTUBE_SOURCE_SESSION_EXPIRED'}:
                from app.services.autopilot_source_availability import session_unavailable
                await session_unavailable(session,flow)
            elif job.error_code in {'SOURCE_PROXY_INVALID','SOURCE_PROXY_UNAVAILABLE'}:
                from app.services.autopilot_source_availability import proxy_unavailable
                await proxy_unavailable(session,flow,job.error_code)
            retry=attempts<3 and not blocked_ai and job.error_code not in {'SOURCE_RIGHTS_BLOCKED','SOURCE_RIGHTS_REVOKED',
                'VIDEO_GATE_REJECTED','YOUTUBE_PROVIDER_CHALLENGE','YOUTUBE_AUTH_REQUIRED','VIDEO_TOO_LONG',
                'LIVE_UNSUPPORTED','FILE_TOO_LARGE','INVALID_MEDIA','SOURCE_TOO_SHORT','SOURCE_NOT_SELECTED',
                'SOURCE_PROXY_INVALID','SOURCE_PROXY_UNAVAILABLE','AI_REQUEST_REJECTED',
                'YOUTUBE_SOURCE_SESSION_UNAVAILABLE','YOUTUBE_SOURCE_SESSION_EXPIRED',
                'YOUTUBE_VIDEO_ONLY_UNAVAILABLE','VIDEO_ONLY_SOURCE_UNSUPPORTED','VIDEO_ONLY_VALIDATION_FAILED',
                'SOURCE_FLOW_UNAVAILABLE','SOURCE_AUDIO_POLICY_INVALID'}
            item.data_json={**item.data_json,'autopilotSourceAttempts':attempts,
                'autopilotRetryAt':(utcnow()+timedelta(seconds=max(60*2**attempts,wait_seconds))).isoformat() if retry else None}
            item.stage='NEEDS_ATTENTION' if retry or blocked_ai else 'SKIPPED'
            await report(session,flow,job.error_code or 'SOURCE_UNAVAILABLE',
                'Не удалось получить или проверить видеофайл. Nerra продолжит работу с другим кандидатом.',
                item=item,category=category,action='Повторяем автоматически' if retry else 'Выбрать другой источник или загрузить свой файл',retry=retry,
                automatic_retry=retry,metadata={'nextRetryAt':item.data_json.get('autopilotRetryAt')})
            if not retry and not blocked_ai:
                selected_source=await session.get(FlowSource,item.source_id) if item.source_id else None
                if not selected_source or not selected_source.metadata_json.get('autopilotSelectedAsset'):
                    await resolve(session,flow,item=item)
            event(flow,'Исходник недоступен — продолжаем работу с другими кандидатами',item=item)
        elif job.stage=='VARIANT_PLANNING' and item.kind=='IDEA' and not blocked_ai:
            attempts=int(item.data_json.get('autopilotPlanningAttempts',0))+1
            retry=attempts<2 and job.error_code not in {'SOURCE_RIGHTS_BLOCKED','SOURCE_RIGHTS_REVOKED','VIDEO_GATE_REJECTED'}
            item.data_json={**item.data_json,'autopilotPlanningAttempts':attempts,
                'autopilotHandledPlanningFailure':str(job.id) if getattr(job,'id',None) else None,
                'autopilotPlanningRetryPending':retry,'autopilotPlanningRetryAt':(utcnow()+timedelta(seconds=max(120,wait_seconds))).isoformat() if retry else None}
            item.stage='NEEDS_ATTENTION' if retry else 'SKIPPED'
            await report(session,flow,job.error_code or 'PLANNING_FAILED',message,item=item,category='EDITING',retry=retry,
                automatic_retry=retry,action='Повторяем автоматически' if retry else 'Выбрать другой источник или исправить настройки',
                metadata={'nextRetryAt':item.data_json['autopilotPlanningRetryAt']})
            event(flow,'Не удалось подготовить монтаж — продолжаем с другими материалами',item=item)
        else:
            await report(session,flow,job.error_code or 'ITEM_FAILED',message,item=item,category=category,
                action='Пересоздать или пропустить ролик',retry=job.stage not in {'PUBLICATION','PUBLISH'})
    elif not ai_error:
        await report(session,flow,job.error_code or 'FLOW_STEP_FAILED',message,category='PIPELINE',severity='ERROR',
            action='Проверить причину остановки',retry=True,metadata={'stage':job.stage})
    # A single rejected/download-failed candidate does not become the flow's
    # global fatal error. Its precise failure remains in its job and exception.
    if item and not ai_error:flow.last_error=None
    flow.next_run_at=utcnow()+timedelta(minutes=2)


class AutoCreativeFlowOrchestrator:
    reconcile=staticmethod(reconcile)
    job_failed=staticmethod(job_failed)
    creation_need=staticmethod(creation_need)
