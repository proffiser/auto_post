"""Lightweight queue resumption; never sends model requests or resets failed prompts."""
from datetime import timedelta
from sqlalchemy import select
from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import StudioMediaJob,utcnow
from app.db.auto_creative_models import CreativeFlowJob,CreativeFlow
from app.db.ai_models import AIUsageEvent,AIAnalysisCache
from app.services.ai_policy import credentials,AIControlError
from app.services.ai_budget import utc


async def configuration_ready(session,pause):
    if settings.ai_daily_budget_usd<=0 or settings.ai_daily_request_limit<=0:return False
    from app.services.ai_budget import price_for
    from app.services.ai_policy import AIModelRouter
    event=await session.scalar(select(AIUsageEvent).where(AIUsageEvent.request_id==pause.get('requestId')))
    if not event:return False
    if event.source_checksum and (settings.ai_source_budget_usd<=0 or settings.ai_source_request_limit<=0):return False
    try:route=AIModelRouter().route(event.operation_type)
    except AIControlError:return False
    return await price_for(session,route.primary_model) is not None


async def batch_ready(session,request_id):
    if not request_id:return False
    original=await session.scalar(select(AIUsageEvent).where(AIUsageEvent.request_id==request_id))
    if not original:return False
    return bool(await session.scalar(select(AIAnalysisCache.id).where(AIAnalysisCache.request_id==request_id,
        AIAnalysisCache.status=='READY')))


async def scan_recovery():
    count=0
    async with SessionMaker() as session:
        for job in await session.scalars(select(StudioMediaJob).where(StudioMediaJob.status=='waiting_buffer')):
            from app.services.ai_policy import identifier
            ident=identifier((job.payload_json or {}).get('creativeFlowId'))
            flow=await session.get(CreativeFlow,ident) if ident else None
            if not flow or flow.status!='ACTIVE' or flow.user_id!=job.user_id:continue
            if not await operation_can_resume(session,(job.payload_json or {}).get('productionOperationId')):continue
            from app.services.autopilot_optimization import require_deficit
            try:await require_deficit(session,flow)
            except Exception as error:
                if getattr(error,'code',None)=='CONTENT_BUFFER_FULL':continue
                raise
            job.status='queued';job.error_message=None;count+=1
        await session.commit()
        try:credentials()
        except AIControlError:return count
        configured_codes={'AI_ENVIRONMENT_DISABLED','AI_ENVIRONMENT_NOT_CONFIGURED','AI_SHARED_KEY_BLOCKED','AI_PRICE_NOT_CONFIGURED'}
        for job in await session.scalars(select(CreativeFlowJob).where(CreativeFlowJob.status=='DEFERRED',
                CreativeFlowJob.error_code.in_([*configured_codes,'AI_BATCH_PENDING','AI_REQUEST_IN_PROGRESS','AI_BUDGET_EXCEEDED']))):
            flow=await session.get(CreativeFlow,job.creative_flow_id)
            if not flow or flow.status!='ACTIVE':continue
            if not await operation_can_resume(session,job.operation_id):continue
            from app.services.autopilot_config import state,update_state
            pause=state(flow).get('aiDeferredRequests',{}).get(str(job.id)) or state(flow).get('aiControlPause') or {}
            ready=await batch_ready(session,pause.get('requestId')) if job.error_code in {'AI_BATCH_PENDING','AI_REQUEST_IN_PROGRESS'} else bool(
                job.error_code in configured_codes and await configuration_ready(session,pause) or
                job.finished_at and utc(job.finished_at).date()<utcnow().date())
            if not ready:continue
            job.status='QUEUED';job.error_code=None;job.error_message=None;count+=1
            pending=dict(state(flow).get('aiDeferredRequests',{}));pending.pop(str(job.id),None)
            update_state(flow,aiControlPause=None,aiDeferredRequests=pending)
        for job in await session.scalars(select(StudioMediaJob).where(StudioMediaJob.status=='waiting_ai')):
            if not await operation_can_resume(session,(job.payload_json or {}).get('productionOperationId')):continue
            pause=(job.result_json or {}).get('aiPause') or {}
            ready=(pause.get('code') in {'AI_BATCH_PENDING','AI_REQUEST_IN_PROGRESS'} and await batch_ready(session,pause.get('requestId')) or
                pause.get('code') in configured_codes and await configuration_ready(session,pause))
            if ready:
                job.status='queued';job.error_message=None;count+=1
                from app.services.ai_policy import identifier
                flow=await session.get(CreativeFlow,identifier((job.payload_json or {}).get('creativeFlowId')))
                if flow:
                    from app.services.autopilot_config import update_state
                    update_state(flow,aiControlPause=None)
        await session.commit()
    return count


async def operation_can_resume(session,ident):
    from app.services.production_operations import enabled
    if not enabled() or not ident:return True
    from app.services.ai_policy import identifier
    from app.db.resource_models import AutoCreativeProductionOperation
    from app.services.resource_policy import RUNNING
    operation=await session.get(AutoCreativeProductionOperation,identifier(ident))
    return bool(operation and operation.status in RUNNING)
