"""Local preflight never spends a provider request or AI token."""
import asyncio,importlib.util,shutil,tempfile
from pathlib import Path
from sqlalchemy import text
from app.core.config import settings
from app.services import ffmpeg as ff


def blocked_status(code):
    if code in {'AI_BUDGET_EXCEEDED','RESOURCE_BUDGET_EXHAUSTED'}:return 'BUDGET_EXHAUSTED'
    if code in {'YOUTUBE_QUOTA_WAIT','ACCOUNT_NOT_READY','CAMPAIGN_UNAVAILABLE','AI_PRICE_NOT_CONFIGURED',
            'AI_ENVIRONMENT_NOT_CONFIGURED','RESOURCE_CIRCUIT_BREAKER_OPEN'}:return 'DEPENDENCY_BLOCKED'
    return 'INFRASTRUCTURE_BLOCKED'


def storage_health(stage='DISCOVERY'):
    root=Path(settings.storage_path);temp=root/'studio/imports/temp'
    locations={'temp':(temp,settings.min_temp_storage_free_gb),'source':(root,settings.min_source_storage_free_gb),
        'preview':(root,settings.min_preview_storage_free_gb)}
    if stage=='FULL_RENDER':locations['render']=(root,settings.min_render_storage_free_gb)
    checks={}
    for name,(path,minimum) in locations.items():
        parent=path
        while not parent.exists() and parent!=parent.parent:parent=parent.parent
        try:
            free=shutil.disk_usage(parent).free
            checks[name]={'freeBytes':free,'requiredBytes':int(minimum*1024**3),'passed':free>=minimum*1024**3}
        except OSError:checks[name]={'passed':False,'code':'STORAGE_UNAVAILABLE'}
    passed=all(row['passed'] for row in checks.values())
    return {'passed':passed,'checks':checks,'code':None if passed else 'INSUFFICIENT_SPACE',
        'message':None if passed else 'Поиск остановлен: недостаточно свободного места для получения исходников и preview.'}


async def check(session,flow,*,stage='DISCOVERY'):
    health=await asyncio.to_thread(storage_health,stage)
    if not health['passed']:return health
    await session.execute(text('select 1'))
    from app.db.resource_models import ResourceWorkerHeartbeat
    from sqlalchemy import select
    from datetime import timedelta
    from app.db.models import utcnow
    workers=list(await session.scalars(select(ResourceWorkerHeartbeat).where(
        ResourceWorkerHeartbeat.last_seen_at>=utcnow()-timedelta(seconds=90))))
    capabilities=('scheduler','queue','render','analysis','downloader') if stage=='DISCOVERY' else ('queue','render','analysis')
    for capability in capabilities:
        if not any(row.capabilities_json.get(capability) for row in workers):
            return {'passed':False,'code':capability.upper()+'_WORKER_UNAVAILABLE',
                'message':'Поиск остановлен: недоступен необходимый worker ('+capability+').'}
    from app.services.autopilot_config import configuration,state,preview_only
    from app.db.autopilot_models import ContentCampaign,AutoCreativeException
    from sqlalchemy import select
    from app.db.models import utcnow
    cfg=configuration(flow);campaign=await session.get(ContentCampaign,cfg.campaign_id)
    if not campaign or campaign.user_id!=flow.user_id:
        return {'passed':False,'code':'CAMPAIGN_UNAVAILABLE','message':'Кампания недоступна.'}
    incidents=['RENDER_WORKER_UNAVAILABLE','RESOURCE_CIRCUIT_BREAKER_OPEN']
    if stage=='DISCOVERY':incidents.append('SOURCE_PROVIDER_ACCESS_REQUIRED')
    issue=await session.scalar(select(AutoCreativeException).where(AutoCreativeException.flow_id==flow.id,
        AutoCreativeException.status=='OPEN',AutoCreativeException.error_code.in_(incidents)).limit(1))
    if issue:return {'passed':False,'code':issue.error_code,'message':issue.user_message}
    if stage=='DISCOVERY' and not preview_only(flow):
        from app.services.autopilot_accounts import account_pool
        accounts,ready,_=await account_pool(session,flow)
        if not accounts or not ready:return {'passed':False,'code':'ACCOUNT_NOT_READY','message':'Нет доступных аккаунтов для этой операции.'}
    for name,executable in [('FFMPEG',ff.ffmpeg_bin()),('FFPROBE',ff.ffmpeg_bin('ffprobe'))]:
        if not shutil.which(executable) and not Path(executable).is_file():
            return {'passed':False,'code':name+'_UNAVAILABLE','message':'Недоступен инструмент обработки видео: '+name}
        try:
            process=await asyncio.create_subprocess_exec(executable,'-version',stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.DEVNULL)
            await asyncio.wait_for(process.wait(),timeout=5)
            if process.returncode:raise OSError('Media tool health check failed')
        except (OSError,asyncio.TimeoutError):
            if 'process' in locals() and process.returncode is None:
                process.kill();await process.wait()
            return {'passed':False,'code':name+'_UNAVAILABLE','message':'Инструмент обработки видео не прошёл проверку: '+name}
    if stage=='DISCOVERY' and not importlib.util.find_spec('yt_dlp'):
        return {'passed':False,'code':'DOWNLOADER_UNAVAILABLE','message':'Поиск остановлен: downloader недоступен.'}
    # No outbound "health probe": respect the already confirmed provider hold.
    from app.services.autopilot_orchestrator import _time
    until=_time(state(flow).get('providerUnavailableUntil'))
    if stage=='DISCOVERY' and until and until>utcnow():
        return {'passed':False,'code':'YOUTUBE_QUOTA_WAIT','message':'Поиск ожидает доступной квоты YouTube.'}
    unavailable=_time(state(flow).get('youtubeDownloadUnavailableUntil'))
    if stage=='DISCOVERY' and unavailable and unavailable>utcnow():
        return {'passed':False,'code':'DOWNLOADER_UNAVAILABLE','message':'Поиск остановлен: сначала восстановите получение исходников.'}
    if stage=='DISCOVERY':
        from app.services.ai_policy import configured
        if not configured():
            return {'passed':False,'code':'AI_ENVIRONMENT_NOT_CONFIGURED','message':'Поиск остановлен: AI-проверка недоступна.'}
        from app.services.ai_policy import AIModelRouter
        from app.services.ai_budget import price_for
        models=set()
        for operation in ('SEARCH_QUERY_GENERATION','METADATA_RERANK','VIDEO_GATE'):
            model=AIModelRouter().route(operation).primary_model
            models.add(model)
            if not await price_for(session,model,utcnow()):
                return {'passed':False,'code':'AI_PRICE_NOT_CONFIGURED','message':'Поиск остановлен: не настроен расчёт AI-бюджета.'}
        from app.db.ai_models import AIUsageEvent
        from app.services.ai_budget import CHARGED
        from decimal import Decimal
        day=utcnow().replace(hour=0,minute=0,second=0,microsecond=0)
        charged=list(await session.scalars(select(AIUsageEvent).where(AIUsageEvent.environment==settings.ai_environment,
            AIUsageEvent.started_at>=day,AIUsageEvent.status.in_(CHARGED),AIUsageEvent.cache_hit.is_(False))))
        cost=sum((r.estimated_cost_usd if r.estimated_cost_usd is not None else r.reserved_cost_usd for r in charged),Decimal(0))
        if settings.ai_daily_request_limit<=len(charged) or Decimal(str(settings.ai_daily_budget_usd))<=cost:
            return {'passed':False,'code':'AI_BUDGET_EXCEEDED','message':'Поиск остановлен: AI-бюджет исчерпан.'}
        from app.db.ai_models import AIBudgetPolicy
        from app.db.resource_models import OperationResourceBudget
        from app.services.resource_ledger import active_for_flow
        operation=await active_for_flow(session,flow.id)
        if operation:
            budget=await session.get(OperationResourceBudget,operation.ai_budget_id)
            if budget and any(budget.used_json.get('used_'+key,0)>=budget.limits_json['max_'+key]
                    for key in ('ai_requests','vision_requests','estimated_cost_usd')):
                return {'passed':False,'code':'AI_BUDGET_EXCEEDED','message':'Поиск остановлен: AI-бюджет операции исчерпан.'}
        daily=Decimal(str(cfg.optimization.daily_ai_budget_usd if cfg.optimization else 5))
        if cfg.optimization and cfg.optimization.max_ai_cost_per_source_usd<=0:
            return {'passed':False,'code':'AI_BUDGET_EXCEEDED','message':'Поиск остановлен: AI-бюджет исходника равен нулю.'}
        flow_cost=sum((r.estimated_cost_usd if r.estimated_cost_usd is not None else r.reserved_cost_usd
            for r in charged if r.flow_id==flow.id),Decimal(0))
        if flow_cost>=daily:return {'passed':False,'code':'AI_BUDGET_EXCEEDED','message':'Поиск остановлен: AI-бюджет потока исчерпан.'}
        for policy in await session.scalars(select(AIBudgetPolicy).where(AIBudgetPolicy.environment==settings.ai_environment)):
            if any(getattr(policy,k) is not None and getattr(policy,k)!=v for k,v in
                    [('user_id',flow.user_id),('flow_id',flow.id),('campaign_id',cfg.campaign_id)]):continue
            if policy.source_checksum:continue
            if policy.model and policy.model not in models:continue
            if policy.operation_type and policy.operation_type not in {'SEARCH_QUERY_GENERATION','METADATA_RERANK','VIDEO_GATE'}:continue
            rows=[r for r in charged if all(getattr(policy,k) is None or getattr(policy,k)==getattr(r,k) for k in
                ('user_id','flow_id','campaign_id','operation_type','model'))]
            spent=sum((r.estimated_cost_usd if r.estimated_cost_usd is not None else r.reserved_cost_usd for r in rows),Decimal(0))
            if not policy.enabled or len(rows)>=policy.daily_limit_requests or spent>=policy.daily_limit_usd:
                return {'passed':False,'code':'AI_BUDGET_EXCEEDED','message':'Поиск остановлен: исчерпан AI-лимит владельца или кампании.'}
    health['checkedAt']=utcnow().isoformat();return health
