"""Owner-scoped optimization and explicit-admin financial controls."""
from datetime import UTC,datetime,timedelta
from decimal import Decimal
from uuid import UUID
from fastapi import APIRouter,Query
from sqlalchemy import select,or_
from app.api.deps import CurrentUser,SessionDep
from app.core.config import settings
from app.core.errors import ApiError,Invalid,NotFound,Conflict
from app.db.ai_models import AIUsageEvent,AIBudgetPolicy,AICircuitBreaker,AIPriceProfile
from app.db.auto_creative_models import FlowItem
from app.db.models import utcnow
from app.schemas.ai_operations import BudgetCreate,BudgetUpdate,PriceCreate
from app.schemas.autopilot import OptimizationSettings
from app.services.ai_policy import digest,mode_profile
from app.services.ai_usage_views import usage_report

router=APIRouter(tags=['ai-operations'])


def admin_allowed(user):
    ids={v.strip() for v in settings.ai_admin_user_ids.split(',') if v.strip()}
    # User.role is a self-editable profile label, not a permission claim.
    return str(user.id) in ids


def require_admin(user):
    if not admin_allowed(user):raise ApiError('Доступно администратору','FORBIDDEN',403)


def period(start,end):
    end=end or utcnow();start=start or end.replace(hour=0,minute=0,second=0,microsecond=0)
    if start.tzinfo is None or end.tzinfo is None or end<=start or end-start>timedelta(days=93):
        raise Invalid('Укажите период до 93 дней с часовым поясом','INVALID_PERIOD')
    return start,end


@router.get('/admin/ai-access')
async def admin_access(user:CurrentUser):return {'allowed':admin_allowed(user)}


@router.get('/admin/ai-usage')
async def admin_usage(user:CurrentUser,session:SessionDep,start:datetime|None=None,end:datetime|None=None,
        environment:str|None=None,flow_id:UUID|None=None,campaign_id:UUID|None=None,user_id:UUID|None=None,
        operation_type:str|None=None,model:str|None=None,cache_hit:bool|None=None,retry:bool|None=None,
        limit:int=Query(100,ge=1,le=500),offset:int=Query(0,ge=0)):
    require_admin(user);start,end=period(start,end)
    return await usage_report(session,start=start,end=end,environment=environment,owner=user_id,flow_id=flow_id,
        campaign_id=campaign_id,operation_type=operation_type,model=model,cache_hit=cache_hit,retry=retry,limit=limit,offset=offset)


@router.get('/auto-creatives/flows/{flow_id}/ai-usage')
async def flow_usage(flow_id:UUID,user:CurrentUser,session:SessionDep,start:datetime|None=None,end:datetime|None=None):
    from app.api.routes.autopilot import flow_for
    await flow_for(session,user,flow_id);start,end=period(start,end)
    report=await usage_report(session,start=start,end=end,owner=user.id,flow_id=flow_id)
    # Ordinary user view contains money and pause state, no model/token diagnostics.
    summary=report['summary']
    return {k:summary[k] for k in ('estimatedCostUsd','knownEstimatedCostUsd','unknownCostRequests','reservedUsd','costLabel') if k in summary}


@router.get('/auto-creatives/flows/{flow_id}/optimization')
async def optimization(flow_id:UUID,user:CurrentUser,session:SessionDep):
    from app.api.routes.autopilot import flow_for
    from app.services.autopilot_config import configuration
    cfg=configuration(await flow_for(session,user,flow_id))
    return (cfg.optimization or OptimizationSettings()).model_dump(mode='json',by_alias=True)


@router.patch('/auto-creatives/flows/{flow_id}/optimization')
async def update_optimization(flow_id:UUID,payload:OptimizationSettings,user:CurrentUser,session:SessionDep):
    from app.api.routes.autopilot import flow_for
    from app.services.autopilot_config import configuration,legacy_settings,state
    from app.schemas.autopilot import CampaignProfile
    flow=await flow_for(session,user,flow_id)
    await session.refresh(flow,with_for_update=True);cfg=configuration(flow)
    previous=cfg.optimization or OptimizationSettings(quality_mode='MAX_QUALITY' if cfg.strategy.quality_mode=='MAXIMUM' else cfg.strategy.quality_mode)
    value=OptimizationSettings.model_validate({**previous.model_dump(),**payload.model_dump(exclude_unset=True)})
    cfg.optimization=value
    profile=mode_profile(value.quality_mode)
    if 'quality_mode' in payload.model_fields_set:
        cfg.variants_per_idea=profile['variants_per_source'];cfg.publishing.buffer_days=profile['buffer_days']
    # Cost/volume settings affect future work; existing approved previews and
    # source evidence keep their identities and are not migrated to legacy.
    campaign=CampaignProfile.model_validate(state(flow)['campaignSnapshot'])
    flow.settings_json=legacy_settings(cfg,campaign,flow.settings_json)
    if (value.daily_ai_budget_usd>previous.daily_ai_budget_usd or value.max_ai_cost_per_source_usd>previous.max_ai_cost_per_source_usd
            or value.winner_mutation_budget_usd>previous.winner_mutation_budget_usd):
        from app.services.autopilot_optimization import wake_ai_jobs
        await wake_ai_jobs(session,flow,{'AI_BUDGET_EXCEEDED'})
    await session.commit()
    return value.model_dump(mode='json',by_alias=True)


@router.post('/auto-creatives/flows/{flow_id}/buffer/recalculate')
async def recalculate(flow_id:UUID,user:CurrentUser,session:SessionDep):
    from app.api.routes.autopilot import flow_for
    from app.services.autopilot_views import buffer_state
    return await buffer_state(session,await flow_for(session,user,flow_id))


@router.get('/auto-creatives/flows/{flow_id}/candidate-reserve')
async def candidate_reserve(flow_id:UUID,user:CurrentUser,session:SessionDep):
    from app.api.routes.autopilot import flow_for
    flow=await flow_for(session,user,flow_id)
    from app.services.production_operations import enabled
    if enabled():
        from app.db.resource_models import CandidateReserve
        from app.services.resource_reserve import available
        await available(session,flow)
        rows=list(await session.scalars(select(CandidateReserve).where(CandidateReserve.flow_id==flow.id)))
        items={i.candidate_id:i for i in await session.scalars(select(FlowItem).where(FlowItem.creative_flow_id==flow.id,FlowItem.kind=='IDEA'))}
        await session.commit()
        return {'items':[{'id':r.id,'candidateId':r.candidate_id,'status':r.status,'semanticScore':r.semantic_score,
            'videoGateStatus':r.video_gate_status,'sourceStatus':r.source_status,'expiresAt':r.expires_at,
            'itemId':items[r.candidate_id].id if r.candidate_id in items else None,
            'title':items[r.candidate_id].title if r.candidate_id in items else ''} for r in rows]}
    rows=list(await session.scalars(select(FlowItem).where(FlowItem.creative_flow_id==flow.id,FlowItem.kind=='IDEA')))
    return {'items':[{'candidateId':i.candidate_id,'itemId':i.id,'title':i.title,
        'status':'USED' if i.source_id else 'AVAILABLE' if (i.data_json.get('videoGate') or {}).get('decision')=='PASS' else 'RESERVED'}
        for i in rows if i.stage not in {'REJECTED','SKIPPED'} and (i.data_json.get('videoGate') or {}).get('decision')=='PASS']}


@router.post('/auto-creatives/flows/{flow_id}/candidate-reserve/{candidate_id}/use')
async def use_candidate(flow_id:UUID,candidate_id:UUID,user:CurrentUser,session:SessionDep):
    from app.api.routes.autopilot import flow_for
    from app.services.auto_creative_search import current_gate,create_when_allowed
    from app.services.autopilot_optimization import require_deficit
    flow=await flow_for(session,user,flow_id);await require_deficit(session,flow)
    item=await session.scalar(select(FlowItem).where(FlowItem.creative_flow_id==flow.id,FlowItem.candidate_id==candidate_id,FlowItem.kind=='IDEA').with_for_update())
    if not item or item.stage in {'REJECTED','SKIPPED'}:raise NotFound()
    gate=await current_gate(session,flow,item)
    if not gate or gate.status!='PASS':raise Invalid('Кандидат ещё не прошёл проверку','VIDEO_GATE_REQUIRED')
    await create_when_allowed(session,flow,item,gate);await session.commit()
    return {'itemId':item.id,'status':item.stage}


@router.get('/admin/ai-budgets')
async def budgets(user:CurrentUser,session:SessionDep):
    require_admin(user)
    rows=list(await session.scalars(select(AIBudgetPolicy).order_by(AIBudgetPolicy.environment,AIBudgetPolicy.scope_key)))
    from app.services.ai_budget import usage_total,event_scope,CHARGED
    day=utcnow().replace(hour=0,minute=0,second=0,microsecond=0);items=[]
    for row in rows:
        used,cost=await usage_total(session,event_scope(select(AIUsageEvent).where(AIUsageEvent.environment==row.environment,
            AIUsageEvent.started_at>=day,AIUsageEvent.status.in_(CHARGED),AIUsageEvent.cache_hit.is_(False)),None,row))
        status='DISABLED' if not row.enabled or row.daily_limit_usd<=0 or row.daily_limit_requests<=0 else (
            'EXCEEDED' if cost>=row.daily_limit_usd or used>=row.daily_limit_requests else
            'WARNING' if cost>=row.daily_limit_usd*Decimal('.8') or used>=row.daily_limit_requests*.8 else 'AVAILABLE')
        items.append({**{c.name:getattr(row,c.name) for c in row.__table__.columns},'used_usd':cost,
            'used_requests':used,'status':status,'reset_at':day+timedelta(days=1),'includes_reservations':True})
    return {'items':items,
        'environment':settings.ai_environment,'requestsEnabled':settings.ai_requests_enabled,
        'dailyLimitUsd':settings.ai_daily_budget_usd,'dailyLimitRequests':settings.ai_daily_request_limit,
        'priceProfiles':len(list(await session.scalars(select(AIPriceProfile.id))))}


@router.post('/admin/ai-budgets',status_code=201)
async def create_budget(payload:BudgetCreate,user:CurrentUser,session:SessionDep):
    require_admin(user);data=payload.model_dump()
    selectors={k:v for k,v in data.items() if k in {'user_id','flow_id','campaign_id','source_checksum','operation_type','model'}}
    key=digest(selectors)
    row=await session.scalar(select(AIBudgetPolicy).where(AIBudgetPolicy.environment==payload.environment,AIBudgetPolicy.scope_key==key))
    if row:raise Conflict('Лимит этой области уже существует','AI_BUDGET_EXISTS')
    row=AIBudgetPolicy(**data,scope_key=key);session.add(row);await session.commit()
    return {'id':row.id}


@router.patch('/admin/ai-budgets/{policy_id}')
async def update_budget(policy_id:UUID,payload:BudgetUpdate,user:CurrentUser,session:SessionDep):
    require_admin(user);row=await session.get(AIBudgetPolicy,policy_id,with_for_update=True)
    if not row:raise NotFound()
    grew=(payload.enabled and not row.enabled or payload.daily_limit_usd>row.daily_limit_usd or payload.daily_limit_requests>row.daily_limit_requests)
    for key,value in payload.model_dump().items():setattr(row,key,value)
    if grew and row.environment==settings.ai_environment:
        from app.db.auto_creative_models import CreativeFlow
        from app.services.autopilot_optimization import wake_ai_jobs
        query=select(CreativeFlow).where(CreativeFlow.status=='ACTIVE')
        if row.flow_id:query=query.where(CreativeFlow.id==row.flow_id)
        if row.user_id:query=query.where(CreativeFlow.user_id==row.user_id)
        for flow in await session.scalars(query):await wake_ai_jobs(session,flow,{'AI_BUDGET_EXCEEDED'})
    await session.commit();return {'id':row.id,'updated':True}


@router.get('/admin/ai-prices')
async def prices(user:CurrentUser,session:SessionDep):
    require_admin(user);rows=list(await session.scalars(select(AIPriceProfile).order_by(AIPriceProfile.effective_from.desc())))
    return {'units':'USD per million tokens','items':[{c.name:getattr(r,c.name) for c in r.__table__.columns} for r in rows]}


@router.post('/admin/ai-prices',status_code=201)
async def create_price(payload:PriceCreate,user:CurrentUser,session:SessionDep):
    require_admin(user)
    from app.services.ai_budget import lock_environment
    await lock_environment(session,settings.ai_environment)
    existing=list(await session.scalars(select(AIPriceProfile).where(AIPriceProfile.provider==payload.provider,AIPriceProfile.model==payload.model)))
    for old in existing:
        from app.services.ai_budget import utc
        if (old.effective_to is None or utc(old.effective_to)>payload.effective_from) and (payload.effective_to is None or utc(old.effective_from)<payload.effective_to):
            if old.effective_to is None and utc(old.effective_from)<payload.effective_from:
                old.effective_to=payload.effective_from
            else:raise Conflict('Периоды прайсов пересекаются','AI_PRICE_PERIOD_OVERLAP')
    row=AIPriceProfile(**payload.model_dump());session.add(row);await session.commit();return {'id':row.id}


@router.get('/admin/ai-circuit-breakers')
async def circuits(user:CurrentUser,session:SessionDep):
    require_admin(user);rows=list(await session.scalars(select(AICircuitBreaker)))
    return {'items':[{c.name:getattr(r,c.name) for c in r.__table__.columns} for r in rows]}


@router.post('/admin/ai-circuit-breakers/{scope}/reset')
async def reset(scope:str,user:CurrentUser,session:SessionDep):
    require_admin(user)
    row=await session.scalar(select(AICircuitBreaker).where(AICircuitBreaker.environment==settings.ai_environment,AICircuitBreaker.scope_key==scope).with_for_update())
    if not row:raise NotFound()
    row.status='CLOSED';row.reason=None;row.reset_at=None
    from app.db.auto_creative_models import CreativeFlow
    from app.services.autopilot_optimization import wake_ai_jobs
    query=select(CreativeFlow).where(CreativeFlow.status=='ACTIVE')
    if scope.startswith('flow:'):
        from app.services.ai_policy import identifier
        query=query.where(CreativeFlow.id==identifier(scope[5:]))
    for flow in await session.scalars(query):await wake_ai_jobs(session,flow,{'AI_CIRCUIT_BREAKER_OPEN'})
    await session.commit();return {'status':'CLOSED'}
