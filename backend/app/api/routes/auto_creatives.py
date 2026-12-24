import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from fastapi import APIRouter, File, Form, Header, Query, UploadFile
from sqlalchemy import func, select
from app.api.deps import CurrentUser, SessionDep
from app.core.errors import Invalid, Conflict, NotFound
from app.db.models import (
    Account, AccountSavedView, CreativeCandidate, CreativeDNA, MediaAsset, Post,
    StudioOutput, StudioMediaJob, StudioProject, utcnow,
)
from app.db.auto_creative_models import CreativeFlow, FlowItem, FlowSource, CreativeFlowJob, CreativeDistribution, DownloadSourceJob
from app.schemas.auto_creatives import FlowInput, SourceInput, ReviewInput, IdeaInput, MechanicInput, ItemSettings, PublishingSelection, CandidateCreation, BatchBannerInput, BatchSubmitInput
from app.services import auto_creatives as service
from app.db.auto_creative_models import CreativeSearchRun,VideoSuitabilityAnalysis,CandidateFeedback
from app.schemas.creative_search import CandidateFeedbackInput
from app.schemas.autopilot import AutopilotInput,AutopilotReview

router=APIRouter(prefix="/auto-creatives",tags=["auto-creatives"])


@router.post('/flows/{flow_id}/search',status_code=202)
async def search_flow(flow_id:uuid.UUID,user:CurrentUser,session:SessionDep):
    flow=await service.own_flow(session,user.id,flow_id)
    if flow.status!='ACTIVE':raise Invalid('Сначала запустите поток','FLOW_NOT_ACTIVE')
    job=await service.queue_job(session,flow,'DISCOVERY')
    await session.commit()
    return {'jobId':str(job.id),'status':job.status}


@router.get('/flows/{flow_id}/search-runs')
async def search_runs(flow_id:uuid.UUID,user:CurrentUser,session:SessionDep):
    flow=await service.own_flow(session,user.id,flow_id)
    rows=list(await session.scalars(select(CreativeSearchRun).where(CreativeSearchRun.creative_flow_id==flow.id)
        .order_by(CreativeSearchRun.created_at.desc()).limit(50)))
    return [{'id':str(r.id),'status':r.status,'result':r.result_json,'error':r.error_message,'createdAt':r.created_at} for r in rows]


@router.get('/search-runs/{run_id}')
async def search_run(run_id:uuid.UUID,user:CurrentUser,session:SessionDep):
    row=await session.get(CreativeSearchRun,run_id)
    if not row:raise NotFound('Поиск не найден')
    await service.own_flow(session,user.id,row.creative_flow_id)
    return {'id':str(row.id),'flowId':str(row.creative_flow_id),'status':row.status,'result':row.result_json,
        'error':row.error_message,'createdAt':row.created_at}


@router.get('/search-runs/{run_id}/candidates')
async def search_run_candidates(run_id:uuid.UUID,user:CurrentUser,session:SessionDep):
    run=await search_run(run_id,user,session)
    rows=await items(uuid.UUID(run['flowId']),user,session,include_rejected=True)
    return [r for r in rows if r.get('searchRunId')==str(run_id)]


@router.post('/candidates/{candidate_id}/analyze',status_code=202)
async def analyze_candidate(candidate_id:uuid.UUID,payload:CandidateCreation,user:CurrentUser,session:SessionDep):
    flow=await service.own_flow(session,user.id,payload.creative_flow_id)
    if flow.status!='ACTIVE':raise Invalid('Сначала запустите поток','FLOW_NOT_ACTIVE')
    candidate=await session.get(CreativeCandidate,candidate_id)
    if not candidate or candidate.user_id!=user.id:raise NotFound('Видео не найдено')
    item=await service.attach_idea(session,flow,candidate)
    from app.services.auto_creative_search import request_video_check
    from app.services.creative_understanding import SemanticAnalysisError
    previous_stage=item.stage
    try:gate=await request_video_check(session,flow,item,retry=payload.retry)
    except SemanticAnalysisError as exc:raise Invalid(str(exc),'AI_ANALYSIS_FAILED') from None
    if gate.status not in {'PASS','WARN'}:
        item.data_json={**item.data_json,'videoCheckPreviousStage':previous_stage}
        item.stage='CHECKING'
    elif not item.analysis_job_id:item.stage='IDEAS'
    await session.commit()
    return {'analysisId':str(gate.id),'status':gate.status}


@router.post('/candidates/{candidate_id}/feedback')
async def candidate_feedback(candidate_id:uuid.UUID,payload:CandidateFeedbackInput,user:CurrentUser,session:SessionDep):
    try:fid=uuid.UUID(payload.creative_flow_id)
    except ValueError:raise Invalid('Поток не найден','INVALID_FLOW') from None
    flow=await service.own_flow(session,user.id,fid)
    item=await session.scalar(select(FlowItem).where(FlowItem.creative_flow_id==flow.id,
        FlowItem.candidate_id==candidate_id,FlowItem.kind=='IDEA'))
    if not item:raise NotFound('Видео не найдено в потоке')
    session.add(CandidateFeedback(creative_flow_id=flow.id,candidate_id=candidate_id,created_by=user.id,
        feedback_type=payload.feedback_type,comment=payload.comment))
    from app.services.autopilot_config import is_autopilot,update_state,state
    editing_feedback=is_autopilot(flow) and payload.feedback_type in {'BAD_EDIT','BAD_AUDIO'}
    if editing_feedback:
        records=list(state(flow).get('editingFeedback',[]))
        update_state(flow,editingFeedback=[*records,{'type':payload.feedback_type,'comment':payload.comment}][-20:])
        await session.commit();return {'status':'RECORDED'}
    rejected=payload.feedback_type!='SUITABLE'
    item.data_json={**item.data_json,'feedbackRejected':rejected}
    item.stage='REJECTED' if rejected else 'CHECKING'
    # Existing variants keep their file and audit history, but lose permission
    # to publish a source which the operator has subsequently rejected.
    if rejected:
        children=list(await session.scalars(select(FlowItem).where(FlowItem.creative_flow_id==flow.id,
            FlowItem.candidate_id==candidate_id,FlowItem.kind=='VARIANT',FlowItem.stage.not_in(['PUBLISHED','WINNERS']))))
        for child in children:
            child.approved_at=None;child.error_message='Исходное видео отклонено оператором'
    await session.commit()
    return {'status':'RECORDED'}


async def counts(session,flow):
    data={stage:0 for stage in service.STAGES}
    rows=(await session.execute(select(FlowItem.stage,func.count()).where(
        FlowItem.creative_flow_id==flow.id).group_by(FlowItem.stage))).all()
    for stage,count in rows:data[stage]=count
    data["CREATING"]+=data.get("FULL_RENDER",0)
    data['CHECKING']=data.get('CHECKING',0)
    data["CREATING"]+=data.get("DOWNLOADING",0)
    data["REVIEW"]+=data.get("READY_TO_PUBLISH",0)
    return data


async def flow_data(session,flow):
    count=await counts(session,flow)
    configuration_error=None
    try:account_count=len(await service.accounts_for(session,flow))
    except (Invalid,NotFound) as exc:
        account_count=0;configuration_error=exc.detail
    today_start=utcnow().astimezone(service.ZoneInfo(service.config(flow).publishing_settings.timezone)).replace(hour=0,minute=0,second=0,microsecond=0).astimezone(UTC)
    found_today=await session.scalar(select(func.count()).select_from(FlowItem).where(
        FlowItem.creative_flow_id==flow.id,FlowItem.kind=="IDEA",FlowItem.created_at>=today_start))
    created_today=await session.scalar(select(func.count()).select_from(FlowItem).join(StudioOutput,StudioOutput.id==FlowItem.output_id).where(
        FlowItem.creative_flow_id==flow.id,StudioOutput.status=="ready",StudioOutput.created_at>=today_start))
    published_today=await session.scalar(select(func.count()).select_from(CreativeDistribution).join(Post).where(
        CreativeDistribution.creative_flow_id==flow.id,Post.status=="published",Post.actual_time>=today_start))
    winners_today=await session.scalar(select(func.count()).select_from(FlowItem).where(
        FlowItem.creative_flow_id==flow.id,FlowItem.winner_at>=today_start))
    suitable_today=await session.scalar(select(func.count()).select_from(VideoSuitabilityAnalysis).where(
        VideoSuitabilityAnalysis.creative_flow_id==flow.id,VideoSuitabilityAnalysis.status.in_(['PASS','WARN']),VideoSuitabilityAnalysis.finished_at>=today_start))
    running=await session.scalar(select(CreativeFlowJob).where(CreativeFlowJob.creative_flow_id==flow.id,
        CreativeFlowJob.status.in_(['RUNNING','QUEUED']),CreativeFlowJob.stage!='PERFORMANCE_COLLECTION')
        .order_by(CreativeFlowJob.started_at.desc(),CreativeFlowJob.created_at).limit(1))
    activity={'DISCOVERY':'Ищем видео','VIDEO_ACQUISITION':'Получаем видео для проверки','VIDEO_ANALYSIS':'Проверяем содержание видео',
        'SOURCE_DOWNLOAD':'Получаем исходник','VARIANT_PLANNING':'Создаём варианты','WINNER_MUTATION':'Создаём версии победителя','ADVANCE':'Обрабатываем ролики'}
    return {"id":str(flow.id),"name":flow.name,"status":flow.status,**flow.settings_json,
        "generationSettings":service.config(flow).generation_settings.model_dump(mode="json",by_alias=True),
        'activityLabel':activity.get(running.stage) if running and flow.status=='ACTIVE' else None,
        "lastError":flow.last_error or configuration_error,"lastRunAt":flow.last_run_at,"nextRunAt":flow.next_run_at,
        "createdAt":flow.created_at,"updatedAt":flow.updated_at,"counts":count,
        "accountCount":account_count,"today":{"ideas":found_today,"suitable":suitable_today,"created":created_today,"published":published_today,"winners":winners_today}}


@router.get("/options")
async def options(user:CurrentUser,session:SessionDep):
    from app.core.config import settings
    accounts=list(await session.scalars(select(Account).where(Account.user_id==user.id)))
    views=list(await session.scalars(select(AccountSavedView).where(AccountSavedView.user_id==user.id)))
    banners=list(await session.scalars(select(MediaAsset).where(MediaAsset.user_id==user.id,
        MediaAsset.type.in_(["image","banner","logo"]),MediaAsset.status=="ready").limit(100)))
    return {"accounts":[{"id":str(a.id),"name":a.display_name or a.login,"platform":a.platform.value,
        "group":a.group_tag,"status":a.status.value} for a in accounts],
        "groups":sorted({a.group_tag for a in accounts if a.group_tag}),
        "savedViews":[{"id":str(v.id),"name":v.name} for v in views],
        "bannerAssets":[{"id":str(a.id),"name":a.filename} for a in banners],
        "autoEnabled":settings.auto_creatives_auto_enabled,"localizationEnabled":True,"publishingEnabled":settings.posting_enabled,
        "sceneUnderstandingAvailable":bool(settings.creative_text_api_key)}


@router.get("/flows")
async def flows(user:CurrentUser,session:SessionDep,presentation:str='legacy'):
    rows=list(await session.scalars(select(CreativeFlow).where(CreativeFlow.user_id==user.id)
        .order_by(CreativeFlow.created_at.desc()).limit(100)))
    if presentation=='autopilot':
        from app.services.autopilot_service import require_enabled
        from app.services.autopilot_config import is_autopilot
        from app.services.autopilot_views import overview
        require_enabled()
        result=[]
        for row in rows:
            if is_autopilot(row):result.append(await overview(session,row))
            else:result.append({'id':str(row.id),'name':row.name,'version':1,'status':'MIGRATION_REVIEW_REQUIRED',
                'topic':service.config(row).topic_description,'lastRunAt':row.last_run_at,'nextRunAt':row.next_run_at})
        return {'items':result}
    items=[await flow_data(session,row) for row in rows]
    ids=[r.id for r in rows]
    today=utcnow().replace(hour=0,minute=0,second=0,microsecond=0)
    ideas=await session.scalar(select(func.count()).select_from(FlowItem).where(
        FlowItem.creative_flow_id.in_(ids),FlowItem.kind=="IDEA",FlowItem.created_at>=today)) if ids else 0
    published=await session.scalar(select(func.count()).select_from(CreativeDistribution).join(Post).where(
        CreativeDistribution.creative_flow_id.in_(ids),Post.actual_time>=today,Post.status=="published")) if ids else 0
    return {"items":items,"kpis":{"active":sum(r.status=="ACTIVE" for r in rows),"ideasToday":ideas,
        'suitableToday':sum(x['today']['suitable'] for x in items),
        "created":sum(x["counts"].get("READY_TO_PUBLISH",0)+x["counts"]["SCHEDULED"]+x["counts"]["PUBLISHED"]+x["counts"]["WINNERS"] for x in items),
        "publishedToday":published,"winners":sum(x["counts"]["WINNERS"] for x in items),
        "attention":sum(x["counts"].get("NEEDS_ATTENTION",0)+(x["status"] in {"ERROR","NEEDS_ATTENTION"}) for x in items)}}


@router.post("/flows",status_code=201)
async def create_flow(payload:AutopilotInput|FlowInput,user:CurrentUser,session:SessionDep):
    if isinstance(payload,AutopilotInput):
        from app.services.autopilot_service import save
        from app.services.autopilot_views import overview
        row=await save(session,user.id,payload);await session.commit()
        return await overview(session,row)
    cfg=payload.model_dump(mode="json",by_alias=True);cfg.pop("name")
    row=CreativeFlow(user_id=user.id,name=payload.name,settings_json=cfg)
    session.add(row);await session.flush()
    await service.accounts_for(session,row)
    await session.commit()
    return await flow_data(session,row)


@router.get("/flows/{flow_id}")
async def get_flow(flow_id:uuid.UUID,user:CurrentUser,session:SessionDep):
    return await flow_data(session,await service.own_flow(session,user.id,flow_id))


@router.patch("/flows/{flow_id}")
async def patch_flow(flow_id:uuid.UUID,payload:AutopilotInput|FlowInput,user:CurrentUser,session:SessionDep):
    flow=await service.own_flow(session,user.id,flow_id)
    if isinstance(payload,AutopilotInput):
        from app.services.autopilot_service import save
        from app.services.autopilot_views import overview
        row=await save(session,user.id,payload,flow);await session.commit()
        return await overview(session,row)
    if flow.settings_json.get('autopilot'):
        raise Invalid('Измените настройки в новом экране автопилота','AUTOPILOT_CONFIG_REQUIRED')
    if flow.status=="ACTIVE":raise Conflict("Сначала поставьте поток на паузу","FLOW_ACTIVE")
    running=await session.scalar(select(CreativeFlowJob.id).where(
        CreativeFlowJob.creative_flow_id==flow.id,CreativeFlowJob.status=="RUNNING").limit(1))
    if running:raise Conflict("Дождитесь завершения текущего шага","FLOW_BUSY")
    data=payload.model_dump(mode="json",by_alias=True);data.pop("name")
    flow.name=payload.name;flow.settings_json=data;flow.last_error=None
    await service.accounts_for(session,flow)
    pending=list(await session.scalars(select(FlowItem).where(FlowItem.creative_flow_id==flow.id,
        FlowItem.kind=="VARIANT",FlowItem.stage.in_(["REVIEW","READY_TO_PUBLISH","FULL_RENDER"]))))
    for item in pending:
        item.approved_at=None;item.stage="NEEDS_ATTENTION"
        item.error_message="Настройки изменились. Пересоздайте ролик и проверьте новое превью"
    await session.commit()
    return await flow_data(session,flow)


@router.post("/flows/{flow_id}/start")
async def start(flow_id:uuid.UUID,user:CurrentUser,session:SessionDep):
    flow=await service.own_flow(session,user.id,flow_id)
    if flow.settings_json.get('autopilot'):
        from app.services.autopilot_service import start as start_autopilot
        from app.services.autopilot_views import overview
        await start_autopilot(session,flow);await session.commit()
        return await overview(session,flow)
    if flow.status=="ARCHIVED":raise Invalid("Архивный поток можно дублировать","FLOW_ARCHIVED")
    await service.validate_start(session,flow)
    flow.status="ACTIVE";flow.last_error=None
    await service.queue_job(session,flow,"DISCOVERY",key="start:"+str(int(utcnow().timestamp()//300)))
    await session.commit()
    return await flow_data(session,flow)


@router.patch("/flows/{flow_id}/publishing")
async def select_accounts(flow_id:uuid.UUID,payload:PublishingSelection,user:CurrentUser,session:SessionDep):
    flow=await service.own_flow(session,user.id,flow_id)
    if flow.settings_json.get('autopilot'):raise Invalid('Выберите аккаунты в настройках автопилота','AUTOPILOT_CONFIG_REQUIRED')
    await session.execute(select(CreativeFlow.id).where(CreativeFlow.id==flow.id).with_for_update())
    await session.refresh(flow)
    pub=dict(flow.settings_json["publishingSettings"])
    pub.update(accountIds=[str(a) for a in payload.account_ids],
        savedViewId=str(payload.saved_view_id) if payload.saved_view_id else None)
    flow.settings_json={**flow.settings_json,"publishingSettings":pub,
        "accountGroupIds":payload.account_group_ids}
    await service.accounts_for(session,flow)
    await session.commit()
    return await flow_data(session,flow)


@router.post("/flows/{flow_id}/pause")
async def pause(flow_id:uuid.UUID,user:CurrentUser,session:SessionDep):
    flow=await service.own_flow(session,user.id,flow_id)
    flow.status="PAUSED";await session.commit()
    return await flow_data(session,flow)


@router.post("/flows/{flow_id}/archive")
async def archive(flow_id:uuid.UUID,user:CurrentUser,session:SessionDep):
    flow=await service.own_flow(session,user.id,flow_id)
    flow.status="ARCHIVED";await session.commit()
    return await flow_data(session,flow)


@router.post("/flows/{flow_id}/duplicate",status_code=201)
async def duplicate(flow_id:uuid.UUID,user:CurrentUser,session:SessionDep):
    old=await service.own_flow(session,user.id,flow_id)
    row=CreativeFlow(user_id=user.id,name=(old.name+" · копия")[:160],settings_json=dict(old.settings_json))
    if row.settings_json.get('autopilot'):
        from app.services.autopilot_config import update_state,state
        update_state(row,calibrationApprovals={},calibrationCompleted=0,events=[],migration=None)
    session.add(row);await session.flush()
    for source in await session.scalars(select(FlowSource).where(FlowSource.creative_flow_id==old.id)):
        session.add(FlowSource(creative_flow_id=row.id,asset_id=source.asset_id,usage_type=source.usage_type,
            rights_confirmed=source.rights_confirmed,evidence=source.evidence))
    await session.commit()
    return await flow_data(session,row)


@router.post("/flows/{flow_id}/run-now",status_code=202)
async def run_now(flow_id:uuid.UUID,user:CurrentUser,session:SessionDep,
                  idempotency_key:str|None=Header(None,min_length=8,max_length=120)):
    flow=await service.own_flow(session,user.id,flow_id)
    if flow.status!="ACTIVE":raise Invalid("Сначала запустите поток","FLOW_NOT_ACTIVE")
    if flow.settings_json.get('autopilot'):
        from app.services.autopilot_service import require_enabled
        from app.services.autopilot_config import update_state
        request_key=idempotency_key or str(uuid.uuid4())
        require_enabled()
        previous=await session.scalar(select(CreativeFlowJob).where(CreativeFlowJob.creative_flow_id==flow.id,
            CreativeFlowJob.key=='autopilot-now:'+request_key))
        if previous:return {'jobId':str(previous.id),'status':previous.status}
        from app.services import production_operations as operations
        if operations.enabled():
            operation,_=await operations.start(session,flow)
            if not await operations.preflight_queue(session,flow,operation):
                await session.commit()
                return {'jobId':None,'operationId':str(operation.id) if operation else None,
                    'status':operation.status if operation else 'CONTENT_BUFFER_FULL'}
            update_state(flow,forceDiscovery=True,manualRunKey=request_key)
        else:
            update_state(flow,forceDiscovery=True,manualRunKey=request_key,aiUnavailableUntil=None,providerUnavailableUntil=None)
        row=await service.queue_job(session,flow,'AUTOPILOT_RECONCILE',key='autopilot-now:'+request_key)
        await session.commit();return {'jobId':str(row.id),'status':row.status}
    row=await service.queue_job(session,flow,"DISCOVERY",key=idempotency_key)
    await session.commit()
    return {"jobId":str(row.id),"status":row.status}


@router.get("/flows/{flow_id}/stats")
async def stats(flow_id:uuid.UUID,user:CurrentUser,session:SessionDep):
    return await counts(session,await service.own_flow(session,user.id,flow_id))


@router.get("/flows/{flow_id}/sources")
async def sources(flow_id:uuid.UUID,user:CurrentUser,session:SessionDep):
    flow=await service.own_flow(session,user.id,flow_id)
    rows=(await session.execute(select(FlowSource,MediaAsset).join(MediaAsset,MediaAsset.id==FlowSource.asset_id)
        .where(FlowSource.creative_flow_id==flow.id))).all()
    return [{"id":str(row.id),"assetId":str(asset.id),"filename":asset.filename,"usageType":row.usage_type,
        "usageMode":row.usage_mode,"rightsStatus":row.rights_status,"origin":row.origin,
        "candidateId":str(row.candidate_id) if row.candidate_id else None,
        "rightsConfirmed":row.rights_confirmed,"duration":(asset.duration_ms or 0)/1000,
        "fileUrl":f"/api/studio/assets/{asset.id}/file","evidence":row.evidence} for row,asset in rows]


@router.post("/flows/{flow_id}/sources")
async def add_source(flow_id:uuid.UUID,payload:SourceInput,user:CurrentUser,session:SessionDep):
    flow=await service.own_flow(session,user.id,flow_id)
    asset=await session.get(MediaAsset,payload.asset_id)
    if not asset or asset.user_id!=user.id:raise NotFound("Исходник не найден")
    if payload.rights_confirmed and payload.usage_type not in service.USABLE:
        raise Invalid("Для референса нельзя подтвердить право на монтаж","REFERENCE_ONLY")
    if payload.rights_confirmed and await service.reference_only_asset(session,asset):
        raise Invalid("Это видео сохранено как референс. Выберите свой или лицензированный исходник","REFERENCE_ONLY")
    row=await session.scalar(select(FlowSource).where(FlowSource.creative_flow_id==flow.id,FlowSource.asset_id==asset.id))
    if row is None:row=FlowSource(creative_flow_id=flow.id,asset_id=asset.id);session.add(row)
    row.usage_type=payload.usage_type;row.rights_confirmed=payload.rights_confirmed;row.evidence=payload.evidence
    await session.commit()
    return await sources(flow_id,user,session)


@router.post("/flows/{flow_id}/sources/upload",status_code=201)
async def upload_source(flow_id:uuid.UUID,user:CurrentUser,session:SessionDep,file:UploadFile=File(...),
                        rights_confirmed:bool=Form(False),usage_type:str=Form("OWNED")):
    from app.api.routes.studio import create_uploaded_asset
    from app.db.models import StudioAssetType
    await service.own_flow(session,user.id,flow_id)
    if usage_type not in service.USABLE or not rights_confirmed:
        raise Invalid("Подтвердите права на загружаемый исходник","RIGHTS_REQUIRED")
    asset=await create_uploaded_asset(user,session,file,StudioAssetType.video)
    return await add_source(flow_id,SourceInput(asset_id=uuid.UUID(asset.id),
        usage_type=usage_type,rights_confirmed=True),user,session)


@router.post("/flows/{flow_id}/ideas")
async def add_idea(flow_id:uuid.UUID,payload:IdeaInput,user:CurrentUser,session:SessionDep):
    from app.api.routes.creative_mining import add_reference,ReferenceInput
    flow=await service.own_flow(session,user.id,flow_id)
    data=await add_reference(ReferenceInput(url=payload.url),user,session)
    item=await service.attach_idea(session,flow,await session.get(CreativeCandidate,uuid.UUID(data["id"])))
    await session.commit()
    return {"id":str(item.id)}


@router.post("/candidates/{candidate_id}/create-variants", status_code=202)
async def create_candidate_variants(candidate_id:uuid.UUID,payload:CandidateCreation,user:CurrentUser,session:SessionDep):
    from app.services.auto_creative_sources import request_creation
    flow=await service.own_flow(session,user.id,payload.creative_flow_id)
    item=await session.scalar(select(FlowItem).where(FlowItem.creative_flow_id==flow.id,
        FlowItem.candidate_id==candidate_id,FlowItem.kind=="IDEA",FlowItem.dedup_key=="reference:"+str(candidate_id)))
    if not item:raise NotFound("Найденное видео отсутствует в этом потоке")
    return await request_creation(session,flow,item,payload,user.id)


async def own_operation(session,user,operation_id):
    operation=await session.scalar(select(DownloadSourceJob).join(CreativeFlow).where(
        DownloadSourceJob.id==operation_id,CreativeFlow.user_id==user.id))
    if not operation:raise NotFound("Операция не найдена")
    return operation


@router.get("/operations/{operation_id}")
async def get_operation(operation_id:uuid.UUID,user:CurrentUser,session:SessionDep):
    from app.db.resource_models import AutoCreativeProductionOperation
    production=await session.get(AutoCreativeProductionOperation,operation_id)
    if production and production.user_id==user.id:
        from app.services.production_operations import describe
        return await describe(session,production)
    from app.db.models import StudioMediaJob
    from app.services.cache_recovery import operation_data as recovery_data
    recovery=await session.get(StudioMediaJob,operation_id)
    if recovery and recovery.kind=='cache_recovery' and recovery.user_id==user.id:
        return recovery_data(recovery)
    from app.services.auto_creative_sources import operation_data
    return await operation_data(session,await own_operation(session,user,operation_id))


@router.post("/operations/{operation_id}/upload",status_code=202)
async def upload_candidate_fallback(operation_id:uuid.UUID,user:CurrentUser,session:SessionDep,file:UploadFile=File(...)):
    from app.api.routes.studio import create_uploaded_asset
    from app.db.models import ImportJob,ImportStatus,ImportSourceType,StudioAssetType
    from app.services.auto_creative_sources import rights,DIRECT_RIGHTS,operation_data
    operation=await own_operation(session,user,operation_id)
    flow=await service.own_flow(session,user.id,operation.creative_flow_id)
    await session.execute(select(CreativeFlow.id).where(CreativeFlow.id==flow.id).with_for_update())
    await session.refresh(operation)
    candidate=await session.get(CreativeCandidate,operation.candidate_id)
    item=await session.get(FlowItem,operation.item_id)
    if flow.status!="ACTIVE":raise Invalid("Сначала запустите поток","FLOW_NOT_ACTIVE")
    if operation.status not in {"FAILED","BLOCKED"} or item.analysis_job_id:
        raise Conflict("Ручная загрузка доступна после ошибки скачивания","FALLBACK_NOT_REQUIRED")
    if not (await operation_data(session,operation))['manual_upload_required']:
        raise Invalid('Результат проверки нельзя обойти загрузкой другого файла','FALLBACK_NOT_REQUIRED')
    if rights(candidate) not in DIRECT_RIGHTS:raise Invalid("Подтвердите права на материал","RIGHTS_REQUIRED")
    uploaded=await create_uploaded_asset(user,session,file,StudioAssetType.video)
    imported=ImportJob(user_id=user.id,source_type=ImportSourceType.local_upload,source_url=candidate.url,
        status=ImportStatus.ready,media_asset_id=uuid.UUID(uploaded.id),bytes_downloaded=uploaded.size_bytes,
        source_metadata_json={"referenceId":str(candidate.id),"creativeFlowId":str(flow.id),"manualFallback":True})
    session.add(imported);await session.flush()
    if service.config(flow).search_brief:
        from app.services.auto_creative_search import request_video_check
        gate=await request_video_check(session,flow,item,asset=await session.get(MediaAsset,uuid.UUID(uploaded.id)),retry=True)
        gate.import_job_id=imported.id
    operation.import_job_id=imported.id;operation.status="DOWNLOADING";operation.error_code=None;operation.error_message=None
    item.stage="DOWNLOADING";item.error_message=None
    item.data_json={**item.data_json,"usageMode":"DIRECT_SOURCE"}
    await service.queue_job(session,flow,"ADVANCE",item=item)
    await session.commit()
    return await operation_data(session,operation)


@router.get("/flows/{flow_id}/items")
async def items(flow_id:uuid.UUID,user:CurrentUser,session:SessionDep,stage:str|None=None,include_rejected:bool=False):
    flow=await service.own_flow(session,user.id,flow_id)
    query=select(FlowItem).where(FlowItem.creative_flow_id==flow.id)
    if not include_rejected and stage!='REJECTED':query=query.where(FlowItem.stage!='REJECTED')
    if stage:
        stages={"CREATING":["DOWNLOADING","CREATING","FULL_RENDER"],"REVIEW":["REVIEW","READY_TO_PUBLISH"]}.get(stage,[stage])
        query=query.where(FlowItem.stage.in_(stages))
    rows=list(await session.scalars(query.order_by(FlowItem.created_at.desc()).limit(200)))
    result=[]
    for row in rows:
        candidate=await session.get(CreativeCandidate,row.candidate_id) if row.candidate_id else None
        preview=await session.get(StudioOutput,row.preview_output_id) if row.preview_output_id else None
        final=await session.get(StudioOutput,row.output_id) if row.output_id else None
        dna=await session.scalar(select(CreativeDNA).where(CreativeDNA.candidate_id==row.candidate_id)) if candidate else None
        posts=(await session.execute(select(Post,Account).join(CreativeDistribution,CreativeDistribution.post_id==Post.id)
            .join(Account,Account.id==Post.account_id).where(CreativeDistribution.item_id==row.id))).all()
        plan=(row.data_json or {}).get("plan") or {}
        score=candidate.trend_score if candidate else None
        from app.services.auto_creative_sources import rights,operation_data
        operation=await session.scalar(select(DownloadSourceJob).where(DownloadSourceJob.item_id==row.id)) if row.kind=="IDEA" else None
        result.append({"id":str(row.id),"kind":row.kind,"stage":row.stage,"title":row.title,"error":row.error_message,
            'searchRunId':row.data_json.get('searchRunId'),'semanticAnalysis':row.data_json.get('semanticAnalysis'),
            'videoCheck':row.data_json.get('videoGate'),'foundByQueries':row.data_json.get('foundByQueries',[]),
            "usageMode":(row.data_json or {}).get("usageMode","DIRECT_SOURCE"),
            "rightsStatus":rights(candidate) if candidate else None,
            "operation":await operation_data(session,operation) if operation else None,
            "publicationRequest":row.data_json.get('singlePublication'),
            "publicationCaption":row.data_json.get('publicationCaption'),
            "sceneSequence":plan.get("sceneSequence",[]),"sourceId":str(row.source_id) if row.source_id else None,
            "createdAt":row.created_at,"approved":bool(row.approved_at),"winner":bool(row.winner_at),
            "hook":plan.get("hookText"),"structure":plan.get("strategy"),"duration":plan.get("duration"),"language":plan.get("language"),
            "similarity":plan.get("maxSimilarity"),"qa":row.qa_json,
            "analysisMode":"AI" if (plan.get("semanticAnalysis") or {}).get("status")=="COMPLETED" else "RULES",
            "previewUrl":f"/api/studio/outputs/{preview.id}/file" if preview and preview.output_path else None,
            "previewOutputId":preview.id if preview else None,"banner":plan.get("bannerOverlay"),
            "bannerPreviewUrl":f"/api/studio/outputs/{row.data_json['bannerBasePreviewOutputId']}/file" if row.data_json.get("bannerBasePreviewOutputId") else None,
            "fileUrl":f"/api/studio/outputs/{final.id}/file" if final and final.output_path else None,
            "progress":(final or preview).progress if final or preview else None,
            "reference":service.creative_mining.candidate_data(candidate) if candidate else None,
            "potential":"HIGH" if score is not None and score>=70 else "MEDIUM" if score is not None and score>=40 else "LOW" if score is not None else None,
            "why":(plan.get("reason") if row.kind=="VARIANT" else None) or ((dna.data_json or {}).get("why_it_works") if dna else None) or ". ".join((row.data_json or {}).get("selectionReasons",[])) or None,
            "mechanicConfirmed":bool(dna and dna.confirmed_at),
            "posts":[{"id":post.id,"account":account.display_name or account.login,"platform":post.platform.value,
                "scheduledAt":post.scheduled_time,"publishedAt":post.actual_time,"status":post.status.value,
                "error":post.error_message,"url":post.post_url,
                "metrics":post.stats_json if (post.stats_json or {}).get("collected_at") else None} for post,account in posts]})
    result.sort(key=lambda r:((r.get('semanticAnalysis') or {}).get('overall_relevance_score',-1),
        (r.get('reference') or {}).get('viewsVelocity') or 0) if r['kind']=='IDEA' else (101,0),reverse=True)
    return result


@router.post("/items/{item_id}/create",status_code=202)
async def create_from_idea(item_id:uuid.UUID,payload:MechanicInput,user:CurrentUser,session:SessionDep):
    from app.api.routes.creative_mining import save_dna,DNAInput
    item,flow=await service.own_item(session,user.id,item_id)
    if flow.status!="ACTIVE":raise Invalid("Сначала запустите поток","FLOW_NOT_ACTIVE")
    if item.kind!="IDEA":raise Invalid("Выберите идею","NOT_AN_IDEA")
    if not payload.confirmed:raise Invalid("Подтвердите, что выбранный приём есть в референсе","MECHANIC_REVIEW_REQUIRED")
    if item.analysis_job_id:return {"status":item.stage}
    await service.usable_source(session,flow,item)
    await save_dna(item.candidate_id,DNAInput(hook_type="QUESTION" if payload.strategy=="QUESTION_HOOK" else payload.strategy,
        structure=payload.strategy,pacing="REVIEWED",emotion="UNSPECIFIED",why_it_works=payload.why,confirmed=True),user,session)
    item.stage="SELECTED";item.error_message=None
    await service.queue_job(session,flow,"VARIANT_PLANNING",item=item,key="plan:"+str(item.id))
    await session.commit()
    return {"status":item.stage}


@router.post("/items/{item_id}/approve")
async def approve(item_id:uuid.UUID,payload:AutopilotReview|ReviewInput,user:CurrentUser,session:SessionDep):
    from app.api.routes.studio import approve_output
    item,flow=await service.own_item(session,user.id,item_id)
    from app.services.autopilot_config import is_autopilot
    if is_autopilot(flow) and not item.data_json.get('autopilotLegacy'):
        if not isinstance(payload,AutopilotReview):raise Invalid('Откройте актуальное превью в автопилоте','CREATIVE_PREVIEW_STALE')
        from app.services.autopilot_actions import review
        await review(session,flow,item,payload.preview_output_id,payload.content_confirmed)
        await session.commit();return {'status':item.stage}
    if not isinstance(payload,ReviewInput):raise Invalid('Подтвердите проверки ролика','CONTENT_REVIEW_REQUIRED')
    if flow.status!="ACTIVE":raise Invalid("Сначала запустите поток","FLOW_NOT_ACTIVE")
    if item.kind!="VARIANT" or item.stage!="REVIEW" or item.qa_json.get("errors") or not item.preview_output_id:
        raise Invalid("Этот ролик пока нельзя одобрить","QA_FAILED")
    if not payload.content_confirmed or not service.REVIEW_CHECKS.issubset(set(payload.checks)):
        raise Invalid("Проверьте содержимое ролика по списку","CONTENT_REVIEW_REQUIRED")
    await service.usable_source(session,flow,item)
    await approve_output(item.preview_output_id,user,session)
    job=await session.get(StudioMediaJob,item.analysis_job_id)
    plan=next(p for p in job.result_json["plans"] if p.get("variantId")==str(item.variant_id))
    item.qa_json={**item.qa_json,"reviewChecks":sorted(set(payload.checks)),"reviewHash":service.render_identity(plan)}
    item.approved_at=utcnow();item.stage="FULL_RENDER"
    await session.commit()
    return {"status":item.stage}


@router.post("/flows/{flow_id}/items/banner",status_code=202)
async def batch_banner(flow_id:uuid.UUID,payload:BatchBannerInput,user:CurrentUser,session:SessionDep):
    from app.services.auto_creative_batch import apply_banner
    return await apply_banner(session,user.id,flow_id,payload)


@router.post("/flows/{flow_id}/items/submit",status_code=202)
async def batch_submit(flow_id:uuid.UUID,payload:BatchSubmitInput,user:CurrentUser,session:SessionDep):
    from app.services.auto_creative_batch import submit
    return await submit(session,user.id,flow_id,payload)


@router.patch("/items/{item_id}")
async def edit_item(item_id:uuid.UUID,user:CurrentUser,session:SessionDep,
                    payload:ItemSettings):
    from app.api.routes.studio import patch_creative_plan
    from app.schemas.studio import CreativePatch
    item,flow=await service.own_item(session,user.id,item_id)
    if item.kind!="VARIANT" or item.stage not in {"REVIEW","NEEDS_ATTENTION","READY_TO_PUBLISH"}:
        raise Invalid("Сейчас этот ролик нельзя редактировать","ITEM_NOT_EDITABLE")
    changes=CreativePatch.model_validate(payload.model_dump(by_alias=True))
    await patch_creative_plan(str(item.project_id),str(item.analysis_job_id),
        item.data_json["planIndex"],changes,user,session)
    job=await session.get(StudioMediaJob,item.analysis_job_id)
    plan=next(p for p in job.result_json["plans"] if p.get("variantId")==str(item.variant_id))
    item.data_json={**{k:v for k,v in item.data_json.items() if k not in {"scheduleAfterRender","distributionSnapshot","singlePublication"}},"plan":plan}
    item.stage="CREATING";item.preview_output_id=None;item.output_id=None
    item.approved_at=None;item.qa_json={};item.error_message=None
    await session.commit()
    return {"status":item.stage}


@router.post("/items/{item_id}/reject")
async def reject(item_id:uuid.UUID,user:CurrentUser,session:SessionDep):
    item,flow=await service.own_item(session,user.id,item_id)
    if item.stage in {"SCHEDULED","PUBLISHED","WINNERS"}:
        raise Invalid("Эта карточка уже связана с публикацией","ALREADY_DISTRIBUTED")
    item.stage="REJECTED";item.approved_at=None
    item.data_json={k:v for k,v in item.data_json.items() if k not in {"scheduleAfterRender","distributionSnapshot","singlePublication"}}
    await session.commit()
    return {"status":item.stage}


@router.post("/items/{item_id}/watch")
async def watch(item_id:uuid.UUID,user:CurrentUser,session:SessionDep):
    item,flow=await service.own_item(session,user.id,item_id)
    if item.kind!="IDEA":raise Invalid("Наблюдение доступно для идей","NOT_AN_IDEA")
    candidate=await session.get(CreativeCandidate,item.candidate_id)
    candidate.status="TRACKING";item.data_json={**item.data_json,"watching":True}
    await session.commit()
    return {"status":"TRACKING"}


@router.post("/items/{item_id}/publish")
async def publish(item_id:uuid.UUID,user:CurrentUser,session:SessionDep):
    item,flow=await service.own_item(session,user.id,item_id)
    return await service.publish_item(session,flow,item)


@router.post("/items/{item_id}/mark-winner")
async def mark_winner(item_id:uuid.UUID,user:CurrentUser,session:SessionDep):
    item,flow=await service.own_item(session,user.id,item_id)
    published=await session.scalar(select(Post.id).join(CreativeDistribution).where(
        CreativeDistribution.item_id==item.id,Post.status=="published").limit(1))
    if not published:raise Invalid("Победителем можно отметить опубликованный ролик","NOT_PUBLISHED")
    item.winner_at=utcnow();item.stage="WINNERS"
    item.data_json={**item.data_json,"winnerEvidence":{"source":"operator","at":utcnow().isoformat()}}
    await session.commit()
    return {"status":"WINNERS"}


async def new_interpretation(item_id,user,session,*,winner=False):
    item,flow=await service.own_item(session,user.id,item_id)
    if winner and not item.winner_at:raise Invalid("Сначала определите победителя","NOT_A_WINNER")
    if flow.status!="ACTIVE":raise Invalid("Сначала запустите поток","FLOW_NOT_ACTIVE")
    if not item.candidate_id:raise Invalid("Не найден исходный референс","REFERENCE_MISSING")
    await session.execute(select(CreativeFlow.id).where(CreativeFlow.id==flow.id).with_for_update())
    previous=list(await session.scalars(select(FlowItem).where(FlowItem.parent_id==item.id,FlowItem.kind=="IDEA")))
    pending=next((p for p in previous if p.stage=="CREATING" or p.stage=="SELECTED" and not p.analysis_job_id),None)
    if pending:return {"id":str(pending.id),"status":pending.stage}
    revision=1+max([int((item.data_json or {}).get("revision",0)),*[int(p.data_json.get("revision",0)) for p in previous]])
    child=FlowItem(creative_flow_id=flow.id,dedup_key="mutation:"+str(uuid.uuid4()),
        title=("Новые версии: "+item.title)[:500],stage="SELECTED",parent_id=item.id,
        candidate_id=item.candidate_id,source_id=item.source_id,data_json={"revision":revision,"mutation":winner})
    session.add(child);await session.flush()
    await service.queue_job(session,flow,"WINNER_MUTATION" if winner else "VARIANT_PLANNING",
        item=child,key="plan:"+str(child.id))
    await session.commit()
    return {"id":str(child.id),"status":child.stage}


@router.post("/items/{item_id}/regenerate",status_code=202)
async def regenerate(item_id:uuid.UUID,user:CurrentUser,session:SessionDep):
    return await new_interpretation(item_id,user,session)


@router.post("/items/{item_id}/mutate",status_code=202)
async def mutate(item_id:uuid.UUID,user:CurrentUser,session:SessionDep):
    return await new_interpretation(item_id,user,session,winner=True)


@router.get("/flows/{flow_id}/performance")
async def performance(flow_id:uuid.UUID,user:CurrentUser,session:SessionDep):
    flow=await service.own_flow(session,user.id,flow_id)
    rows=(await session.execute(select(FlowItem,Post,Account).join(CreativeDistribution,CreativeDistribution.item_id==FlowItem.id)
        .join(Post,Post.id==CreativeDistribution.post_id).join(Account,Account.id==Post.account_id)
        .where(FlowItem.creative_flow_id==flow.id,Post.status=="published"))).all()
    fields=["views","likes","comments","shares","saves","completion_rate","profile_visits","clicks","registrations","ftd","revenue"]
    measured=[r for r in rows if (r[1].stats_json or {}).get("collected_at")]
    totals={key:sum(p.stats_json[key] for _,p,_ in measured if isinstance(p.stats_json.get(key),(int,float)))
        if any(isinstance(p.stats_json.get(key),(int,float)) for _,p,_ in measured) else None for key in fields}
    retention=[p.stats_json["completion_rate"] for _,p,_ in measured if isinstance(p.stats_json.get("completion_rate"),(int,float))]
    totals["completion_rate"]=sum(retention)/len(retention) if retention else None
    dimensions={}
    for dim,key in [("Начало ролика","hookType"),("Структуры","strategy"),("Длительности","duration"),("Баннеры","bannerMode"),("CTA","ctaText"),("Аккаунты","account"),("GEO","targetGeo")]:
        groups={}
        for item,post,account in measured:
            value=account.display_name or account.login if key=="account" else (item.data_json or {}).get("plan",{}).get(key)
            label=str(value) if value is not None else "Не определено"
            bucket=groups.setdefault(label,{"name":label,"posts":0,"views":None,'measuredViews':[]})
            bucket["posts"]+=1
            if isinstance(post.stats_json.get("views"),(int,float)):
                bucket["views"]=(bucket["views"] or 0)+post.stats_json["views"]
                bucket['measuredViews'].append(post.stats_json['views'])
        for bucket in groups.values():
            values=bucket.pop('measuredViews')
            bucket['averageViews']=sum(values)/len(values) if values else None
            bucket['measuredPosts']=len(values)
        dimensions[dim]=list(groups.values())
    best=None
    hooks=dimensions.get('Начало ролика',[])
    for group in hooks:
        other=[g for g in hooks if g['name']!=group['name'] and g['measuredPosts']>=3 and g['averageViews'] is not None]
        count=sum(g['measuredPosts'] for g in other)
        baseline=sum(g['averageViews']*g['measuredPosts'] for g in other)/count if count else None
        if group['measuredPosts']>=3 and baseline and group['averageViews']>baseline:
            uplift=round((group['averageViews']/baseline-1)*100,1)
            if best is None or uplift>best['upliftPercent']:best={'name':group['name'],'upliftPercent':uplift,'posts':group['measuredPosts'],'baselinePosts':count}
    return {"published":len(rows),"measured":len(measured),"totals":totals,"comparisons":dimensions,
        'whatWorks':best,
        "note":"Недоступные площадке показатели остаются пустыми. Для сравнения нужны измеренные публикации."}


@router.get("/flows/{flow_id}/jobs")
async def jobs(flow_id:uuid.UUID,user:CurrentUser,session:SessionDep):
    await service.own_flow(session,user.id,flow_id)
    rows=list(await session.scalars(select(CreativeFlowJob).where(CreativeFlowJob.creative_flow_id==flow_id)
        .order_by(CreativeFlowJob.created_at.desc()).limit(50)))
    return [{"id":str(j.id),"stage":j.stage,"status":j.status,"progress":j.progress,
        "attempt":j.attempt,"errorCode":j.error_code,"errorMessage":j.error_message,
        "startedAt":j.started_at,"finishedAt":j.finished_at} for j in rows]
