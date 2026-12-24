"""Processing admission at the side-effect boundary, shared by worker and recovery paths."""
import uuid
from sqlalchemy import select
from app.db.base import SessionMaker
from app.db.auto_creative_models import CreativeFlow
from app.db.resource_models import AutoCreativeProductionOperation as Operation,ResourceUsageEvent
from app.services.production_operations import enabled,stop_and_report
from app.services.resource_ledger import reserve,settle,active_for_flow
from app.services.resource_policy import ResourceControlError


async def operation_id(flow_id=None,explicit=None,*,owner=None):
    if not enabled():return None
    from app.services.ai_policy import ai_context
    explicit=explicit or ai_context.get().operation_id
    owner=owner or ai_context.get().user_id
    if explicit:
        async with SessionMaker() as session:
            operation=await session.get(Operation,uuid.UUID(str(explicit)))
            if not operation or (flow_id and str(operation.flow_id)!=str(flow_id)) or (owner and str(operation.user_id)!=str(owner)):
                raise ResourceControlError('PRODUCTION_OPERATION_REQUIRED',status='DEPENDENCY_BLOCKED')
        return operation.id
    if not flow_id:return None
    from app.services.autopilot_config import is_autopilot
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,uuid.UUID(str(flow_id)))
        if not flow or not is_autopilot(flow):return None
        operation=await active_for_flow(session,flow.id)
        if operation is None:raise ResourceControlError('PRODUCTION_OPERATION_REQUIRED',status='DEPENDENCY_BLOCKED')
        return operation.id


async def claim(ident,resource,charges,*,key,cache_hit=False):
    if ident is None:return None,True
    if not cache_hit:
        from app.services.resource_preflight import storage_health
        health=storage_health('FULL_RENDER' if resource=='FULL_RENDER' else resource)
        if not health['passed']:
            async with SessionMaker() as session:
                operation=await session.get(Operation,ident)
                flow=await session.get(CreativeFlow,operation.flow_id)
                await stop_and_report(session,flow,operation,'INFRASTRUCTURE_BLOCKED',health['code'],health['message'])
                await session.commit()
            raise ResourceControlError(health['code'],health['message'],status='INFRASTRUCTURE_BLOCKED')
    return await reserve(ident,resource,'PROCESSING',charges,dedup_key=key,cache_hit=cache_hit,method=resource)


async def failure(ident,code,message):
    if not ident:return
    async with SessionMaker() as session:
        operation=await session.get(Operation,ident)
        if not operation or not operation.active_slot:return
        from app.services.resource_policy import RUNNING
        if operation.status not in RUNNING:return
        flow=await session.get(CreativeFlow,operation.flow_id)
        status='INFRASTRUCTURE_BLOCKED' if code in {'INSUFFICIENT_SPACE','FFMPEG_NOT_FOUND','DOWNLOADER_UNAVAILABLE'} else 'DEPENDENCY_BLOCKED'
        await stop_and_report(session,flow,operation,status,code,message);await session.commit()


async def progress(ident,field,identity):
    if not ident:return
    from app.services.resource_ledger import lock
    async with SessionMaker() as session:
        await lock(session,'resource-operation:'+str(ident))
        operation=await session.get(Operation,ident,with_for_update=True)
        if not operation:return
        recorded=dict(operation.metadata_json.get('progressIdentities',{}));seen=list(recorded.get(field,[]))
        if str(identity) not in seen:
            seen.append(str(identity));recorded[field]=seen
            operation.metadata_json={**operation.metadata_json,'progressIdentities':recorded}
            operation.progress_json={**operation.progress_json,field:len(seen)}
        await session.commit()


def render_guard(function):
    from functools import wraps
    @wraps(function)
    async def guarded(output_id):
        if not enabled():return await function(output_id)
        from app.db.models import StudioOutput,StudioProject,StudioOutputStatus
        from app.services.ai_policy import scoped_context
        async with SessionMaker() as session:
            output=await session.get(StudioOutput,output_id)
            if not output or output.status!=StudioOutputStatus.queued:return
            project=await session.get(StudioProject,output.project_id)
            if project and (project.settings_json or {}).get('queue_paused'):return
            flow=(project.settings_json or {}).get('creativeFlowId') if project else None
            metadata=output.metadata_json or {}
            explicit=metadata.get('productionOperationId') or (metadata.get('creative') or {}).get('productionOperationId')
        if explicit and flow:
            async with SessionMaker() as session:
                previous=await session.get(Operation,uuid.UUID(str(explicit)))
                from app.services.resource_ledger import utc
                if previous and previous.status=='COMPLETED' and previous.finished_at and utc(output.created_at)>utc(previous.finished_at):
                    from app.services.production_operations import start
                    owner_flow=await session.get(CreativeFlow,uuid.UUID(str(flow)))
                    next_operation,_=await start(session,owner_flow,continuation=True)
                    if next_operation is None:raise ResourceControlError('CONTENT_BUFFER_FULL',status='NEEDS_ATTENTION')
                    explicit=str(next_operation.id)
                    if output.kind=='preview':next_operation.metadata_json={**next_operation.metadata_json,'goalKind':'PREVIEW'}
                    await session.commit()
        ident=await operation_id(flow,explicit,owner=project.user_id)
        if not ident:return await function(output_id)
        resource='PREVIEW_RENDER' if output.kind=='preview' else 'FULL_RENDER'
        event,admitted=await claim(ident,resource,{'previews' if resource=='PREVIEW_RENDER' else 'full_renders':1},
            key='render:'+str(output_id)+':'+str(metadata.get('resourceAttempt',0)))
        if not admitted:
            await failure(ident,'RENDER_OUTCOME_UNKNOWN','Этот рендер уже запускался. Сначала требуется сверка сохранённого результата.')
            raise ResourceControlError('RENDER_OUTCOME_UNKNOWN',status='DEPENDENCY_BLOCKED')
        try:
            with scoped_context(user_id=project.user_id,flow_id=uuid.UUID(str(flow)) if flow else None,operation_id=ident):
                await function(output_id)
            async with SessionMaker() as session:
                result=await session.get(StudioOutput,output_id)
                succeeded=result.status==StudioOutputStatus.ready
            await settle(event,status='SUCCEEDED' if succeeded else 'FAILED')
            if succeeded and output.kind=='preview':await progress(ident,'new_previews',output_id)
            elif not succeeded:await failure(ident,'RENDER_FAILED','Не удалось завершить рендер. Новый поиск остановлен.')
        except BaseException:
            await settle(event,status='UNKNOWN',error_code='RENDER_INTERRUPTED')
            await failure(ident,'RENDER_INTERRUPTED','Рендер был прерван. Проверьте сохранённый результат перед повтором.')
            raise
    return guarded
