"""Atomic reservations; unknown provider usage retains its conservative reserve."""
import uuid
from datetime import UTC,datetime,timedelta
from decimal import Decimal
from sqlalchemy import select,func,or_,text
from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import utcnow
from app.db.ai_models import AIUsageEvent,AIPriceProfile,AIBudgetPolicy,AICircuitBreaker,AIAnalysisCache
from app.services.ai_policy import AIControlError,identifier
from app.services.ai_cost import estimate_cost,reservation_usage

CHARGED={'RESERVED','SUBMITTED','SUCCEEDED','FAILED','UNKNOWN'}


async def flow_limits(session,context):
    if not context.flow_id:return None
    from app.db.auto_creative_models import CreativeFlow
    from app.services.autopilot_config import is_autopilot,configuration
    from app.services.ai_policy import mode_profile
    flow=await session.get(CreativeFlow,identifier(context.flow_id))
    if not flow or flow.user_id!=identifier(context.user_id):raise AIControlError('AI_SCOPE_REQUIRED')
    campaign_id=identifier((flow.settings_json or {}).get('campaignId') or (flow.settings_json or {}).get('campaign_id'))
    if not is_autopilot(flow):return {'campaign_id':campaign_id}
    cfg=configuration(flow);opt=cfg.optimization
    mode=mode_profile(opt.quality_mode if opt else cfg.strategy.quality_mode)
    return {'campaign_id':cfg.campaign_id,'daily_usd':Decimal(str(opt.daily_ai_budget_usd if opt else 5)),
        'source_usd':Decimal(str(opt.max_ai_cost_per_source_usd if opt else 1)),
        'winner_usd':Decimal(str(opt.winner_mutation_budget_usd if opt else 0)),
        'audio_calls':mode['audio_ai_max_calls_per_source']}


def utc(moment):return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


async def lock_environment(session,environment):
    if session.get_bind().dialect.name=='postgresql':
        await session.execute(text('select pg_advisory_xact_lock(hashtext(:key))'),{'key':'ai-budget:'+environment})
    elif session.get_bind().dialect.name=='sqlite':await session.execute(text('BEGIN IMMEDIATE'))


async def price_for(session,model,at=None):
    at=at or utcnow()
    return await session.scalar(select(AIPriceProfile).where(AIPriceProfile.provider=='openai',AIPriceProfile.model==model,
        AIPriceProfile.effective_from<=at,or_(AIPriceProfile.effective_to.is_(None),AIPriceProfile.effective_to>at))
        .order_by(AIPriceProfile.effective_from.desc()))


def event_scope(query,context,policy):
    for field in ('user_id','flow_id','campaign_id','source_checksum','operation_type','model'):
        value=getattr(policy,field,None)
        if value is not None:query=query.where(getattr(AIUsageEvent,field)==value)
    return query


async def usage_total(session,query):
    rows=list(await session.scalars(query))
    return len(rows),sum((row.estimated_cost_usd if row.estimated_cost_usd is not None else row.reserved_cost_usd for row in rows),Decimal(0))


class AIBudgetManager:
    async def enforce(self,session,context,route,event,payload):
        now=utcnow();day=now.replace(hour=0,minute=0,second=0,microsecond=0)
        limits=await flow_limits(session,context)
        if limits:
            event.campaign_id=identifier(limits.get('campaign_id'))
        scopes=['environment','operation:'+route.operation]
        if context.flow_id:scopes.append('flow:'+str(context.flow_id))
        if context.source_checksum:scopes.append('source:'+context.source_checksum)
        breakers=list(await session.scalars(select(AICircuitBreaker).where(AICircuitBreaker.environment==event.environment,
            AICircuitBreaker.scope_key.in_(scopes),AICircuitBreaker.status=='OPEN')))
        if any(not b.reset_at or utc(b.reset_at)>now for b in breakers):raise AIControlError('AI_CIRCUIT_BREAKER_OPEN')
        for breaker in breakers:breaker.status='CLOSED';breaker.reason=None
        recent=list(await session.scalars(select(AIUsageEvent).where(AIUsageEvent.environment==event.environment,
            AIUsageEvent.started_at>=now-timedelta(seconds=settings.ai_circuit_window_seconds),
            AIUsageEvent.status.in_(CHARGED))))
        same_flow=[r for r in recent if r.flow_id==identifier(context.flow_id)] if context.flow_id else recent
        failures=[r for r in same_flow if r.operation_type==route.operation and r.status in {'FAILED','UNKNOWN'}]
        if len(recent)>=settings.ai_circuit_burst_limit or len(failures)>=settings.ai_circuit_failure_limit:
            key='environment' if len(recent)>=settings.ai_circuit_burst_limit else 'flow:'+str(context.flow_id) if context.flow_id else 'operation:'+route.operation
            row=await session.scalar(select(AICircuitBreaker).where(AICircuitBreaker.environment==event.environment,AICircuitBreaker.scope_key==key))
            if not row:
                row=AICircuitBreaker(environment=event.environment,scope_key=key);session.add(row)
            row.status='OPEN';row.reason='REQUEST_BURST' if len(recent)>=settings.ai_circuit_burst_limit else 'REPEATED_FAILURES'
            row.opened_at=now;row.reset_at=None
            raise AIControlError('AI_CIRCUIT_BREAKER_OPEN')
        price=await price_for(session,route.primary_model,now)
        reserved=estimate_cost(reservation_usage(payload,route),price,execution_mode=context.execution_mode)
        if reserved is None:raise AIControlError('AI_PRICE_NOT_CONFIGURED')
        event.reserved_cost_usd=reserved
        base=select(AIUsageEvent).where(AIUsageEvent.environment==event.environment,AIUsageEvent.started_at>=day,
            AIUsageEvent.status.in_(CHARGED),AIUsageEvent.cache_hit.is_(False))
        used,cost=await usage_total(session,base)
        if (settings.ai_daily_request_limit<=0 or settings.ai_daily_budget_usd<=0
                or used+1>settings.ai_daily_request_limit or cost+reserved>Decimal(str(settings.ai_daily_budget_usd))):
            raise AIControlError('AI_BUDGET_EXCEEDED')
        if route.daily_limit and await session.scalar(select(func.count()).select_from(AIUsageEvent).where(
                AIUsageEvent.environment==event.environment,AIUsageEvent.started_at>=day,AIUsageEvent.operation_type==route.operation,
                AIUsageEvent.status.in_(CHARGED)))>=route.daily_limit:raise AIControlError('AI_BUDGET_EXCEEDED')
        if limits and 'daily_usd' in limits:
            bucket=context.budget_bucket
            if bucket not in {'discovery','winner_mutation'}:raise AIControlError('AI_SCOPE_REQUIRED')
            used,cost=await usage_total(session,base.where(AIUsageEvent.flow_id==identifier(context.flow_id),
                AIUsageEvent.budget_bucket==bucket))
            cap=limits['winner_usd'] if bucket=='winner_mutation' else limits['daily_usd']
            if cap<=0 or cost+reserved>cap:raise AIControlError('AI_BUDGET_EXCEEDED')
        policies=list(await session.scalars(select(AIBudgetPolicy).where(AIBudgetPolicy.environment==event.environment)))
        applicable=[]
        for policy in policies:
            if all(getattr(policy,k) is None or getattr(policy,k)==getattr(event,k) for k in
                    ('user_id','flow_id','campaign_id','source_checksum','operation_type','model')):applicable.append(policy)
        for policy in applicable:
            used,cost=await usage_total(session,event_scope(base,context,policy))
            if (not policy.enabled or policy.daily_limit_requests<=0 or policy.daily_limit_usd<=0
                    or used+1>policy.daily_limit_requests or cost+reserved>policy.daily_limit_usd):
                raise AIControlError('AI_BUDGET_EXCEEDED')
        if context.source_checksum:
            # Source caps count all attempts for this source, not just today's
            # successful responses. Worker restarts cannot reset them.
            source_query=select(AIUsageEvent).where(AIUsageEvent.environment==event.environment,
                AIUsageEvent.user_id==identifier(context.user_id),AIUsageEvent.source_checksum==context.source_checksum,
                AIUsageEvent.status.in_(CHARGED),AIUsageEvent.cache_hit.is_(False))
            used,cost=await usage_total(session,source_query)
            usd=Decimal(str(settings.ai_source_budget_usd));requests=settings.ai_source_request_limit
            if limits and 'source_usd' in limits:usd=min(usd,limits['source_usd'])
            for policy in applicable:
                if policy.source_limit_usd is not None:usd=min(usd,policy.source_limit_usd)
                if policy.source_limit_requests is not None:requests=min(requests,policy.source_limit_requests)
            if usd<=0 or requests<=0 or used+1>requests or cost+reserved>usd:raise AIControlError('AI_BUDGET_EXCEEDED')
            if limits and route.operation=='AUDIO_ANALYSIS':
                calls=await session.scalar(select(func.count()).select_from(AIUsageEvent).where(
                    AIUsageEvent.environment==event.environment,AIUsageEvent.user_id==identifier(context.user_id),
                    AIUsageEvent.source_checksum==context.source_checksum,AIUsageEvent.operation_type=='AUDIO_ANALYSIS',
                    AIUsageEvent.cache_hit.is_(False),AIUsageEvent.status.in_(CHARGED)))
                if calls>=limits['audio_calls']:raise AIControlError('AI_BUDGET_EXCEEDED')
        if context.operation_id:
            from app.services.production_operations import enabled
            if enabled():
                from app.services.resource_ledger import reserve_ai_in_session
                from app.services.resource_policy import ResourceControlError
                values=reservation_usage(payload,route)
                resource='OPENAI_AUDIO' if route.operation=='AUDIO_ANALYSIS' else 'OPENAI_VISION' if event.image_count else 'OPENAI_TEXT'
                specific={'OPENAI_AUDIO':'audio_requests','OPENAI_VISION':'vision_requests','OPENAI_TEXT':'text_requests'}[resource]
                try:
                    await reserve_ai_in_session(session,context,event,resource,{'ai_requests':1,specific:1,
                        'input_tokens':values['input_tokens'],'output_tokens':values['output_tokens'],
                        'cached_tokens':values['cached_input_tokens'],'estimated_cost_usd':float(reserved)},
                        route.operation)
                except ResourceControlError as exc:
                    raise AIControlError('AI_BUDGET_EXCEEDED',exc.detail) from None
        from app.services.production_operations import enabled as resource_control
        if resource_control() and not context.operation_id:
            from app.db.resource_models import ResourceUsageEvent
            resource='OPENAI_AUDIO' if route.operation=='AUDIO_ANALYSIS' else 'OPENAI_VISION' if event.image_count else 'OPENAI_TEXT'
            # Interactive strategy setup is still charged by the existing
            # environment/user/flow budgets, and must remain visible by type.
            session.add(ResourceUsageEvent(flow_id=identifier(context.flow_id),user_id=identifier(context.user_id),
                environment=event.environment,resource_type=resource,dedup_key='ai:'+event.request_id,
                provider='openai',method=route.operation,request_count=1,quota_units=0,
                reserved_json={'estimated_cost_usd':float(reserved)},measured_json={},status='RESERVED',
                retry=bool(context.retry_reason),retry_reason=context.retry_reason))
        return price


async def settle(event_id,body,*,status,error_code=None,provider_request_id=None):
    from app.services.ai_cost import usage_values
    async with SessionMaker() as session:
        event=await session.get(AIUsageEvent,event_id,with_for_update=True)
        assert event is not None
        measured=usage_values(body,audio_expected=event.operation_type=='AUDIO_ANALYSIS') if isinstance(body,dict) else None
        if measured:
            for key,value in measured.items():setattr(event,key,value)
            price=await price_for(session,event.model,event.started_at)
            event.estimated_cost_usd=estimate_cost(measured,price,execution_mode=event.execution_mode)
        event.status=status;event.error_code=error_code;event.finished_at=utcnow()
        event.provider_request_id=provider_request_id
        if status=='SUCCEEDED' and measured is None:event.status='UNKNOWN';event.error_code='PROVIDER_USAGE_UNAVAILABLE'
        if event.estimated_cost_usd is not None and event.estimated_cost_usd>event.reserved_cost_usd:
            key='flow:'+str(event.flow_id) if event.flow_id else 'environment'
            row=await session.scalar(select(AICircuitBreaker).where(AICircuitBreaker.environment==event.environment,AICircuitBreaker.scope_key==key))
            if not row:row=AICircuitBreaker(environment=event.environment,scope_key=key);session.add(row)
            row.status='OPEN';row.reason='RESERVATION_EXCEEDED';row.opened_at=utcnow()
        await session.commit()
    from app.services.production_operations import enabled
    if enabled():
        from app.db.resource_models import ResourceUsageEvent
        from app.services.resource_ledger import settle as resource_settle
        async with SessionMaker() as ledger_session:
            resource_event=await ledger_session.scalar(select(ResourceUsageEvent.id).where(
                ResourceUsageEvent.operation_id==event.operation_id,ResourceUsageEvent.dedup_key=='ai:'+event.request_id))
        actual=None if not measured else {'input_tokens':event.input_tokens or 0,'output_tokens':event.output_tokens or 0,
            'cached_tokens':event.cached_input_tokens or 0,'estimated_cost_usd':float(event.estimated_cost_usd) if event.estimated_cost_usd is not None else float(event.reserved_cost_usd)}
        await resource_settle(resource_event,status=event.status,error_code=event.error_code,measured=actual)
