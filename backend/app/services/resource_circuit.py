"""Scoped breakers use real network/processing reservations, not raw search hits."""
from datetime import timedelta
from sqlalchemy import select
from app.core.config import settings
from app.db.models import utcnow
from app.db.resource_models import ResourceCircuitBreaker as Breaker,ResourceUsageEvent,AutoCreativeProductionOperation as Operation
from app.services.resource_policy import ResourceControlError


async def enforce(session,operation,resource_type):
    environment=settings.ai_environment
    from app.services.resource_ledger import lock
    await lock(session,'resource-circuit:'+environment)
    scopes=['environment','flow:'+str(operation.flow_id),'resource:'+resource_type]
    if await session.scalar(select(Breaker.id).where(Breaker.environment==environment,
        Breaker.scope_key.in_(scopes),Breaker.status=='OPEN').limit(1)):
        raise ResourceControlError('RESOURCE_CIRCUIT_BREAKER_OPEN',status='DEPENDENCY_BLOCKED')
    if resource_type=='YOUTUBE_API' or resource_type.startswith('OPENAI'):
        previous=list(await session.scalars(select(Operation).where(Operation.flow_id==operation.flow_id,
            Operation.id!=operation.id,Operation.strategy_version==operation.strategy_version,
            Operation.finished_at>=utcnow()-timedelta(days=1),
            Operation.status.in_(['NO_PROGRESS','FILTER_COLLAPSE','FAILED','CANCELLED'])).order_by(Operation.finished_at.desc()).limit(3)))
        no_output=[]
        for item in previous:
            spent=await session.scalar(select(ResourceUsageEvent.id).where(ResourceUsageEvent.operation_id==item.id,
                ResourceUsageEvent.request_count>0,ResourceUsageEvent.resource_type.in_(
                    ['YOUTUBE_API','OPENAI_TEXT','OPENAI_VISION','OPENAI_AUDIO'])).limit(1))
            if spent and not item.progress_json.get('new_previews',0):no_output.append(item.id)
        if len(no_output)>=3:
            key='flow:'+str(operation.flow_id)
            row=await session.scalar(select(Breaker).where(Breaker.environment==environment,Breaker.scope_key==key))
            if row is None:row=Breaker(environment=environment,scope_key=key);session.add(row)
            row.status='OPEN';row.reason='REPEATED_NO_OUTPUT';row.opened_at=utcnow()
            raise ResourceControlError('RESOURCE_CIRCUIT_BREAKER_OPEN',
                'Повторные операции не дали preview. Новые расходы остановлены; требуется проверить конвейер.',status='DEPENDENCY_BLOCKED')
    rows=list(await session.scalars(select(ResourceUsageEvent).where(ResourceUsageEvent.environment==environment,
        ResourceUsageEvent.started_at>=utcnow()-timedelta(minutes=5),ResourceUsageEvent.resource_type==resource_type,
        ResourceUsageEvent.cache_hit.is_(False))))
    burst=sum(r.request_count for r in rows)
    failures=sum(r.flow_id==operation.flow_id and r.status in {'FAILED','UNKNOWN'} for r in rows)
    if burst<settings.autocreative_resource_burst_limit and failures<settings.autocreative_resource_failure_limit:return
    scope='resource:'+resource_type if burst>=settings.autocreative_resource_burst_limit else 'flow:'+str(operation.flow_id)
    row=await session.scalar(select(Breaker).where(Breaker.environment==environment,Breaker.scope_key==scope))
    if row is None:row=Breaker(environment=environment,scope_key=scope);session.add(row)
    row.status='OPEN';row.reason='REQUEST_BURST' if burst>=settings.autocreative_resource_burst_limit else 'REPEATED_FAILURES'
    row.opened_at=utcnow()
    raise ResourceControlError('RESOURCE_CIRCUIT_BREAKER_OPEN',status='DEPENDENCY_BLOCKED')
