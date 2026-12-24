"""V2 projections and actions over existing /auto-creatives flows and items."""
import uuid
from fastapi import APIRouter,Query
from sqlalchemy import select
from app.api.deps import CurrentUser,SessionDep
from app.core.config import settings
from app.core.errors import Invalid
from app.db.models import Account,AccountSavedView,MediaAsset
from app.db.auto_creative_models import CreativeFlow
from app.schemas.autopilot import CampaignProfile,StrategyConfirmation,CalendarChange,BulkAutopilotAction,AutopilotFeedback,SourceChannelInput,CacheRecoveryRequest,PreviewBatchRequest
from app.services import autopilot_service as service,autopilot_campaigns as campaigns,autopilot_views as views
from app.services.autopilot_config import is_autopilot

router=APIRouter(prefix='/auto-creatives',tags=['auto-creatives'])


@router.post('/items/{item_id}/recover-from-cache',status_code=202)
async def recover_cached_item(item_id:uuid.UUID,payload:CacheRecoveryRequest,
                              user:CurrentUser,session:SessionDep):
    from app.db.auto_creative_models import FlowItem
    from app.core.errors import NotFound
    from app.services.cache_recovery import request_recovery
    item=await session.get(FlowItem,item_id)
    if not item:raise NotFound('Ролик не найден')
    flow=await flow_for(session,user,item.creative_flow_id)
    return await request_recovery(session,flow,item,payload,retry_failed=True)


@router.post('/source-channels/resolve')
async def resolve_source_channels(payload:SourceChannelInput,user:CurrentUser):
    service.require_enabled()
    import re
    from urllib.parse import urlsplit,unquote
    from app.services.creative_mining_provider import YouTubeProvider,MiningProviderError
    result=[]
    for raw in payload.values:
        value=raw.strip()
        if len(value)>500:raise Invalid('Ссылка на канал слишком длинная','INVALID_CHANNEL')
        if value.startswith(('https://','http://')):
            parsed=urlsplit(value)
            if parsed.scheme!='https' or parsed.netloc.lower() not in {'youtube.com','www.youtube.com','m.youtube.com'}:
                raise Invalid('Добавьте ссылку на YouTube-канал или его @имя','INVALID_CHANNEL')
            path=unquote(parsed.path).strip('/')
            value=path.split('/')[1] if path.startswith('channel/') else path.split('/')[0]
        if not re.fullmatch(r'UC[A-Za-z0-9_-]{22}',value):
            try:value=await YouTubeProvider(settings.youtube_api_key).resolve_channel(value)
            except MiningProviderError:
                raise Invalid('Не удалось определить YouTube-канал. Проверьте ссылку или @имя','CHANNEL_NOT_FOUND') from None
        result.append(value)
    return {'channelIds':list(dict.fromkeys(result))}


async def flow_for(session,user,ident):
    service.require_enabled();flow=await service.own_flow(session,user.id,ident)
    if not is_autopilot(flow):raise Invalid('Настройки старого потока нужно проверить перед переносом','MIGRATION_REVIEW_REQUIRED')
    return flow


@router.get('/campaigns')
async def list_campaigns(user:CurrentUser,session:SessionDep):
    service.require_enabled();rows=await campaigns.import_labels(session,user.id);await session.commit()
    return {'items':[campaigns.campaign_data(row) for row in rows]}


@router.post('/campaigns',status_code=201)
async def create_campaign(payload:CampaignProfile,user:CurrentUser,session:SessionDep):
    service.require_enabled();row=await campaigns.save_campaign(session,user.id,payload);await session.commit()
    return campaigns.campaign_data(row)


@router.patch('/campaigns/{campaign_id}')
async def update_campaign(campaign_id:uuid.UUID,payload:CampaignProfile,user:CurrentUser,session:SessionDep):
    service.require_enabled();row=await campaigns.save_campaign(session,user.id,payload,campaign_id);await session.commit()
    return campaigns.campaign_data(row)


@router.get('/flows/{flow_id}/overview')
async def overview(flow_id:uuid.UUID,user:CurrentUser,session:SessionDep):
    flow=await flow_for(session,user,flow_id)
    return await views.overview(session,flow)


@router.post('/flows/{flow_id}/preview-batch')
async def preview_batch(flow_id:uuid.UUID,payload:PreviewBatchRequest,user:CurrentUser,session:SessionDep):
    service.require_enabled()
    parent=await service.own_flow(session,user.id,flow_id,lock=True)
    if not is_autopilot(parent):raise Invalid('Сначала перенесите поток в новый режим.','MIGRATION_REVIEW_REQUIRED')
    from app.services.autopilot_preview_batch import prepare
    child=await prepare(session,parent,payload.count);await session.commit()
    return await views.overview(session,child)


@router.get('/flows/{flow_id}/migration-preview')
async def migration_preview(flow_id:uuid.UUID,user:CurrentUser,session:SessionDep):
    service.require_enabled();flow=await service.own_flow(session,user.id,flow_id)
    from app.services.autopilot_migration import migration_draft
    value=await migration_draft(session,flow);await session.commit()
    return {'configuration':value,'currentStatus':flow.status,'preservesExistingMedia':True}


@router.get('/flows/{flow_id}/buffer')
async def buffer(flow_id:uuid.UUID,user:CurrentUser,session:SessionDep):
    return await views.buffer_state(session,await flow_for(session,user,flow_id))


@router.get('/flows/{flow_id}/content')
async def content(flow_id:uuid.UUID,user:CurrentUser,session:SessionDep,status:str='default',include_legacy:bool=False):
    return await views.content(session,await flow_for(session,user,flow_id),status,include_legacy)


@router.get('/flows/{flow_id}/calendar')
async def calendar(flow_id:uuid.UUID,user:CurrentUser,session:SessionDep):
    return await views.calendar(session,await flow_for(session,user,flow_id))


@router.get('/flows/{flow_id}/exceptions')
async def exceptions(flow_id:uuid.UUID,user:CurrentUser,session:SessionDep):
    from app.services.autopilot_exceptions import list_open,exception_data
    flow=await flow_for(session,user,flow_id)
    return {'items':[exception_data(e) for e in await list_open(session,flow)]}


@router.post('/flows/{flow_id}/strategy/preview')
async def strategy_preview(flow_id:uuid.UUID,user:CurrentUser,session:SessionDep):
    flow=await flow_for(session,user,flow_id)
    await service.understand(session,flow);await session.commit()
    return service.config_data(flow)['strategyState']


@router.post('/flows/{flow_id}/strategy/confirm')
async def strategy_confirm(flow_id:uuid.UUID,payload:StrategyConfirmation,user:CurrentUser,session:SessionDep):
    flow=await flow_for(session,user,flow_id)
    await service.confirm(session,flow,payload.input_hash);await session.commit()
    return service.config_data(flow)['strategyState']


@router.get('/readiness')
async def readiness(user:CurrentUser,session:SessionDep):
    service.require_enabled()
    return {'enabled':True,'publishingEnabled':settings.auto_creatives_v2_publishing_enabled,
        'autoEnabled':settings.auto_creatives_v2_auto_enabled or settings.auto_creatives_auto_enabled,'platforms':[
            {'id':'tiktok','name':'TikTok','adapterReady':True},
            {'id':'instagram','name':'Instagram','adapterReady':True},
            {'id':'youtube','name':'YouTube Shorts','adapterReady':False,'reason':'Подключение каналов реализовано, публикационный adapter ещё не готов'}]}


@router.patch('/calendar/items/{placement_id}')
async def change_calendar(placement_id:uuid.UUID,payload:CalendarChange,user:CurrentUser,session:SessionDep):
    from app.db.autopilot_models import AutoCreativePlacement
    from app.services.autopilot_accounts import account_pool
    from app.services.autopilot_schedule import change_placement
    row=await session.get(AutoCreativePlacement,placement_id)
    if not row:raise Invalid('Публикация не найдена','PLACEMENT_NOT_FOUND')
    if payload.placement_id!=placement_id:raise Invalid('Обновите выбранную публикацию','PLACEMENT_MISMATCH')
    flow=await flow_for(session,user,row.flow_id)
    accounts,ready,_=await account_pool(session,flow)
    await change_placement(session,flow,payload,accounts if payload.paused is True else ready);await session.commit()
    return await views.calendar(session,flow)


@router.post('/calendar/rebuild')
async def rebuild_calendar(payload:dict,user:CurrentUser,session:SessionDep):
    from app.services.autopilot_orchestrator import reconcile
    try:ident=uuid.UUID(payload['flowId'])
    except (ValueError,KeyError,TypeError):raise Invalid('Выберите автопилот','FLOW_REQUIRED') from None
    flow=await flow_for(session,user,ident)
    await reconcile(session,flow,search=False);await session.commit()
    return await views.calendar(session,flow)


@router.post('/items/bulk-action')
async def bulk_action(payload:BulkAutopilotAction,user:CurrentUser,session:SessionDep):
    from app.services.autopilot_actions import bulk
    service.require_enabled();result=await bulk(session,user.id,payload);await session.commit();return result


@router.get('/examples')
async def available_examples(user:CurrentUser,session:SessionDep):
    from app.db.auto_creative_models import FlowItem
    service.require_enabled()
    publications=list(await session.scalars(select(FlowItem).join(CreativeFlow).where(
        CreativeFlow.user_id==user.id,FlowItem.kind=='VARIANT',FlowItem.stage.in_(['PUBLISHED','WINNERS']),
        FlowItem.preview_output_id.is_not(None)).order_by(FlowItem.created_at.desc()).limit(100)))
    assets=list(await session.scalars(select(MediaAsset).where(MediaAsset.user_id==user.id,
        MediaAsset.type=='video',MediaAsset.status=='ready').order_by(MediaAsset.created_at.desc()).limit(100)))
    return {'publications':[{'id':str(i.id),'title':i.title,'winner':bool(i.winner_at),
        'previewUrl':f'/api/studio/outputs/{i.preview_output_id}/file'} for i in publications],
        'assets':[{'id':str(a.id),'title':a.filename,'durationMs':a.duration_ms} for a in assets]}


@router.post('/items/{item_id}/feedback')
async def give_feedback(item_id:uuid.UUID,payload:AutopilotFeedback,user:CurrentUser,session:SessionDep):
    from app.services import auto_creatives as auto
    from app.services.autopilot_feedback import record
    item,flow=await auto.own_item(session,user.id,item_id)
    service.require_enabled()
    if not is_autopilot(flow):raise Invalid('Откройте настройки переноса старого потока','MIGRATION_REVIEW_REQUIRED')
    await record(session,flow,item,payload.reason,payload.comment);await session.commit()
    return {'saved':True}


@router.post('/items/{item_id}/source-rights')
async def confirm_source_rights(item_id:uuid.UUID,payload:dict,user:CurrentUser,session:SessionDep):
    from app.services import auto_creatives as auto
    from app.services.auto_creative_sources import rights,DIRECT_RIGHTS
    from app.db.models import CreativeCandidate,utcnow
    from app.services.autopilot_exceptions import resolve
    service.require_enabled();item,flow=await auto.own_item(session,user.id,item_id)
    if not is_autopilot(flow) or item.kind!='IDEA':raise Invalid('Выберите исходный материал','SOURCE_REQUIRED')
    if payload.get('confirmed') is not True:raise Invalid('Подтвердите право использовать этот материал','SOURCE_RIGHTS_REQUIRED')
    candidate=await session.get(CreativeCandidate,item.candidate_id,with_for_update=True)
    if not candidate or candidate.user_id!=user.id:raise Invalid('Материал недоступен','SOURCE_UNAVAILABLE')
    if rights(candidate)=='BLOCKED' or item.data_json.get('feedbackRejected') or item.stage=='REJECTED':
        raise Invalid('Отклонённый или запрещённый материал не допускается к монтажу','SOURCE_RIGHTS_BLOCKED')
    if rights(candidate) not in DIRECT_RIGHTS:
        candidate.metadata_json={**candidate.metadata_json,'rightsStatus':'USER_CONFIRMED',
            'rightsConfirmedAt':utcnow().isoformat(),'rightsConfirmedBy':str(user.id)}
        from app.services.creative_mining_audit import record_event
        record_event(session,user.id,'source_rights_confirmed',candidate_id=candidate.id,details={'creativeFlowId':str(flow.id),'rightsStatus':'USER_CONFIRMED'})
    item.data_json={**item.data_json,'needsSourceRights':False,'videoCheckDeferred':True,'autopilotRanked':True}
    if not item.analysis_job_id:item.stage='CHECKING'
    if flow.status=='ACTIVE':await auto.queue_job(session,flow,'AUTOPILOT_RECONCILE',key='rights-updated:'+str(int(utcnow().timestamp()//60)))
    await resolve(session,flow,item=item,code='SOURCE_RIGHTS_UNCONFIRMED');await session.commit()
    return {'status':'CHECKING','message':'Права сохранены. Nerra проверит материал и продолжит создание.'}


@router.get('/flows/{flow_id}/diagnostics')
async def diagnostics(flow_id:uuid.UUID,user:CurrentUser,session:SessionDep):
    from app.core.errors import NotFound
    from app.db.auto_creative_models import CreativeFlowJob
    allowed={v.strip() for v in settings.auto_creatives_diagnostic_user_ids.split(',') if v.strip()}
    if str(user.id) not in allowed:raise NotFound()
    flow=await flow_for(session,user,flow_id)
    jobs=list(await session.scalars(select(CreativeFlowJob).where(CreativeFlowJob.creative_flow_id==flow.id)
        .order_by(CreativeFlowJob.created_at.desc()).limit(100)))
    return {'jobs':[{'id':str(j.id),'stage':j.stage,'status':j.status,'attempt':j.attempt,'errorCode':j.error_code,
        'error':j.error_message,'startedAt':j.started_at,'finishedAt':j.finished_at} for j in jobs]}
