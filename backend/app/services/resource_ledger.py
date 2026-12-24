"""Atomic reservations persist before I/O. Unknown outcomes keep their reservation."""
import uuid
from datetime import UTC
from sqlalchemy import select,text
from app.db.base import SessionMaker
from app.db.models import utcnow
from app.db.resource_models import AutoCreativeProductionOperation as Operation,OperationResourceBudget as Budget,ResourceUsageEvent
from app.services.resource_policy import RUNNING,ResourceControlError,check_limits,charged
from app.core.config import settings


def utc(value):return value.replace(tzinfo=UTC) if value.tzinfo is None else value


async def lock(session,key):
    if session.get_bind().dialect.name=='postgresql':
        await session.execute(text('select pg_advisory_xact_lock(hashtext(:key))'),{'key':key})
    elif session.get_bind().dialect.name=='sqlite' and not session.in_transaction():
        await session.execute(text('BEGIN IMMEDIATE'))


async def stop(session,operation,status,reason,message=None):
    from app.services.resource_policy import MESSAGES
    operation.status=status;operation.stop_reason=reason;operation.error_code=reason
    operation.error_message=message or MESSAGES.get(status,reason);operation.finished_at=utcnow()
    operation.current_stage=status
    if status=='NO_PROGRESS':
        from datetime import timedelta
        operation.next_action_at=utcnow()+timedelta(hours=6)
    if status in {'COMPLETED','CANCELLED'}:operation.active_slot=None
    await session.flush()


async def reserve(operation_id,resource_type,kind,charges,*,dedup_key=None,flow_id=None,user_id=None,
                  provider=None,method=None,query=None,cache_hit=False,retry_reason=None):
    ident=uuid.UUID(str(operation_id)) if operation_id else None
    key=dedup_key or str(uuid.uuid4());error=None;event=None
    async with SessionMaker() as session:
        await lock(session,'resource-operation:'+str(ident))
        if ident:
            previous=await session.scalar(select(ResourceUsageEvent).where(ResourceUsageEvent.operation_id==ident,ResourceUsageEvent.dedup_key==key))
            if previous:return previous.id,False
            operation=await session.get(Operation,ident,with_for_update=True)
            if not operation:raise ResourceControlError('PRODUCTION_OPERATION_REQUIRED',status='DEPENDENCY_BLOCKED')
            flow_id=operation.flow_id;user_id=operation.user_id
            if not cache_hit and operation.status not in RUNNING:raise ResourceControlError(operation.error_code or 'PRODUCTION_OPERATION_STOPPED',operation.error_message,status=operation.status)
            if not cache_hit and utc(operation.expires_at)<=utcnow():
                await stop(session,operation,'NO_PROGRESS','OPERATION_DEADLINE_EXCEEDED')
                error=ResourceControlError('OPERATION_DEADLINE_EXCEEDED',status='NO_PROGRESS')
            else:
                budget=await session.scalar(select(Budget).where(Budget.operation_id==ident,Budget.kind==kind).with_for_update())
                if not budget:raise ResourceControlError('RESOURCE_BUDGET_MISSING',status='DEPENDENCY_BLOCKED')
                try:
                    from app.services.resource_circuit import enforce
                    if not cache_hit:await enforce(session,operation,str(resource_type))
                    if not cache_hit:check_limits(budget.limits_json,budget.used_json,charges)
                except ResourceControlError as exc:
                    await stop(session,operation,exc.operation_status,exc.code,str(exc.detail));error=exc
                else:
                    if not cache_hit:budget.used_json=charged(budget.used_json,charges)
                    stages={'SOURCE_DOWNLOAD':'ACQUIRING_SOURCE','PREVIEW_RENDER':'RENDERING_PREVIEW','FULL_RENDER':'QA'}
                    stage=stages.get(str(resource_type))
                    if stage and not cache_hit:operation.status=stage;operation.current_stage=stage
        if not error:
            event=ResourceUsageEvent(operation_id=ident,flow_id=flow_id,user_id=user_id,resource_type=str(resource_type),dedup_key=key,
                environment=settings.ai_environment,
                provider=provider,method=method,normalized_query=query,cache_hit=cache_hit,retry=bool(retry_reason),retry_reason=retry_reason,
                request_count=0 if cache_hit else int(charges.get('provider_requests',charges.get('ai_requests',int(kind=='PROCESSING' and bool(charges))))),
                quota_units=0 if cache_hit else int(charges.get('quota_units',0)),reserved_json={} if cache_hit else charges,
                status='CACHE_HIT' if cache_hit else 'RESERVED',finished_at=utcnow() if cache_hit else None)
            session.add(event);await session.flush();event_id=event.id
        await session.commit()
    if error:raise error
    return event_id,True


async def settle(event_id,*,status='SUCCEEDED',measured=None,error_code=None,result_count=0,unique_result_count=0):
    if not event_id:return
    async with SessionMaker() as session:
        event=await session.get(ResourceUsageEvent,event_id)
        if not event:return
        await lock(session,'resource-operation:'+str(event.operation_id))
        await session.refresh(event,with_for_update=True)
        if event.status not in {'RESERVED','SUBMITTED','UNKNOWN'}:return
        event.status=status;event.error_code=error_code;event.finished_at=utcnow()
        event.measured_json=measured or {};event.result_count=result_count;event.unique_result_count=unique_result_count
        if measured is not None and event.operation_id:
            budget=await session.scalar(select(Budget).where(Budget.operation_id==event.operation_id,
                Budget.kind=='AI' if event.resource_type.startswith('OPENAI') else Budget.kind=='YOUTUBE' if event.resource_type=='YOUTUBE_API' else Budget.kind=='PROCESSING').with_for_update())
            if budget:
                used=dict(budget.used_json)
                for key,value in measured.items():
                    if 'max_'+key not in budget.limits_json:continue
                    old=event.reserved_json.get(key,0)
                    used['used_'+key]=max(0,used.get('used_'+key,0)-old+value)
                budget.used_json=used
                try:check_limits(budget.limits_json,used,{})
                except ResourceControlError:
                    operation=await session.get(Operation,event.operation_id,with_for_update=True)
                    await stop(session,operation,'BUDGET_EXHAUSTED','RESOURCE_RESERVATION_EXCEEDED')
        await session.commit()


async def active_for_flow(session,flow_id):
    return await session.scalar(select(Operation).where(Operation.flow_id==flow_id,Operation.active_slot.is_(True)))


async def reserve_ai_in_session(session,context,event,resource,charges,method):
    """Share the gateway transaction: its environment lock and operation reserve commit together."""
    ident=uuid.UUID(str(context.operation_id))
    await lock(session,'resource-operation:'+str(ident))
    operation=await session.get(Operation,ident,with_for_update=True)
    if not operation or str(operation.user_id)!=str(context.user_id) or str(operation.flow_id)!=str(context.flow_id):
        raise ResourceControlError('PRODUCTION_OPERATION_REQUIRED',status='DEPENDENCY_BLOCKED')
    if operation.status not in RUNNING:
        raise ResourceControlError(operation.error_code or 'PRODUCTION_OPERATION_STOPPED',operation.error_message,status=operation.status)
    if operation.metadata_json.get('recoveryOnly'):
        raise ResourceControlError('PAID_AI_CALL_BLOCKED_BY_OPERATION_POLICY',status='NEEDS_ATTENTION')
    budget=await session.scalar(select(Budget).where(Budget.operation_id==ident,Budget.kind=='AI').with_for_update())
    if not budget:raise ResourceControlError('RESOURCE_BUDGET_MISSING',status='DEPENDENCY_BLOCKED')
    try:
        from app.services.resource_circuit import enforce
        await enforce(session,operation,resource)
        if utc(operation.expires_at)<=utcnow():raise ResourceControlError('OPERATION_DEADLINE_EXCEEDED',status='NO_PROGRESS')
        check_limits(budget.limits_json,budget.used_json,charges)
    except ResourceControlError as error:
        await stop(session,operation,error.operation_status,error.code,error.detail);raise
    budget.used_json=charged(budget.used_json,charges)
    session.add(ResourceUsageEvent(operation_id=ident,flow_id=operation.flow_id,user_id=operation.user_id,
        environment=settings.ai_environment,resource_type=resource,dedup_key='ai:'+event.request_id,
        provider='openai',method=method,request_count=1,quota_units=0,cache_hit=False,
        retry=bool(context.retry_reason),retry_reason=context.retry_reason,reserved_json=charges,status='RESERVED'))
