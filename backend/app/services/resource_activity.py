"""Publication telemetry continues for approved output after production has stopped."""
from sqlalchemy import select
from app.core.config import settings
from app.db.models import utcnow
from app.db.auto_creative_models import CreativeDistribution,CreativeFlow
from app.db.resource_models import ResourceUsageEvent,AutoCreativeProductionOperation
from app.services.production_operations import enabled
from app.services.ai_policy import identifier


async def record(session,flow,resource,key,*,status='SUCCEEDED'):
    if not enabled():return None
    ident=identifier((flow.settings_json or {}).get('autopilot',{}).get('productionOperationId'))
    operation=await session.get(AutoCreativeProductionOperation,ident) if ident else None
    if operation and (operation.flow_id!=flow.id or operation.user_id!=flow.user_id):return None
    query=select(ResourceUsageEvent).where(ResourceUsageEvent.flow_id==flow.id,ResourceUsageEvent.dedup_key==key)
    event=await session.scalar(query)
    if event is None:
        event=ResourceUsageEvent(operation_id=operation.id if operation else None,flow_id=flow.id,user_id=flow.user_id,
            resource_type=resource,environment=settings.ai_environment,dedup_key=key,method=resource,
            request_count=1,quota_units=0,reserved_json={},measured_json={})
        session.add(event)
    event.status=status;event.finished_at=None if status=='SUBMITTED' else utcnow()
    return event


async def publication(session,post,attempt,*,status='SUBMITTED',error_code=None):
    if not enabled():return
    binding=await session.scalar(select(CreativeDistribution).where(CreativeDistribution.post_id==post.id).limit(1))
    if not binding:return
    flow=await session.get(CreativeFlow,binding.creative_flow_id)
    if not flow:return
    event=await record(session,flow,'PUBLISHER',f'publisher:{post.id}:{attempt}',status=status)
    if event:event.error_code=error_code
