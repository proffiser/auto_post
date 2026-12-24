"""Owner-scoped operation controls; no endpoint resets a provider quota or publishes content."""
from uuid import UUID
from datetime import datetime
from fastapi import APIRouter,Query
from app.api.deps import CurrentUser,SessionDep
from app.api.routes.autopilot import flow_for
from app.core.errors import Invalid
from app.schemas.resource_control import OperationStart,OperationResume,SearchPlanRepairRequest
from app.services import production_operations as operations,resource_views

router=APIRouter(tags=['resource-control'])


@router.get('/auto-creatives/flows/{flow_id}/resource-status')
async def flow_resources(flow_id:UUID,user:CurrentUser,session:SessionDep):
    return await resource_views.flow_status(session,await flow_for(session,user,flow_id))


@router.get('/auto-creatives/flows/{flow_id}/content-buffer')
async def flow_content_buffer(flow_id:UUID,user:CurrentUser,session:SessionDep):
    from app.services.autopilot_views import buffer_state
    return await buffer_state(session,await flow_for(session,user,flow_id))


@router.post('/auto-creatives/flows/{flow_id}/operations/start',status_code=202)
async def start_operation(flow_id:UUID,payload:OperationStart,user:CurrentUser,session:SessionDep):
    if not operations.enabled():raise Invalid('Контроль ресурсов ещё не включён в этом окружении','RESOURCE_CONTROL_DISABLED')
    flow=await flow_for(session,user,flow_id)
    from app.services.autopilot_service import start
    from app.services.autopilot_config import configuration,strategy_hash,state
    if state(flow).get('confirmedStrategyHash')!=strategy_hash(configuration(flow)):
        raise Invalid('Сначала подтвердите понимание темы','STRATEGY_CONFIRMATION_REQUIRED')
    if flow.status!='ACTIVE':await start(session,flow,create_operation=False)
    operation,created=await operations.start(session,flow,payload)
    if await operations.preflight_queue(session,flow,operation):
        from app.services.auto_creatives import queue_job
        await queue_job(session,flow,'AUTOPILOT_RECONCILE',key='production-reconcile:'+str(operation.id))
    await session.commit()
    return {'operation':await operations.describe(session,operation),'created':created,
        'status':'CONTENT_BUFFER_FULL' if operation is None else operation.status}


@router.get('/auto-creatives/operations/{operation_id}/budgets')
async def budgets(operation_id:UUID,user:CurrentUser,session:SessionDep):
    return (await operations.describe(session,await operations.get(session,operation_id,user.id)))['budgets']


@router.get('/auto-creatives/operations/{operation_id}/progress')
async def progress(operation_id:UUID,user:CurrentUser,session:SessionDep):
    return (await operations.describe(session,await operations.get(session,operation_id,user.id)))['progress']


@router.get('/auto-creatives/operations/{operation_id}/candidates')
async def operation_candidates(operation_id:UUID,user:CurrentUser,session:SessionDep,
        limit:int=Query(20,ge=1,le=50),offset:int=Query(0,ge=0,le=10000)):
    operation=await operations.get(session,operation_id,user.id)
    return await resource_views.candidates(session,operation,limit=limit,offset=offset)


@router.get('/auto-creatives/operations/{operation_id}/candidates/{candidate_id}/file')
async def operation_candidate_file(operation_id:UUID,candidate_id:UUID,user:CurrentUser,session:SessionDep):
    operation=await operations.get(session,operation_id,user.id)
    asset=await resource_views.candidate_file(session,operation,candidate_id)
    from fastapi.responses import FileResponse
    from app.services.storage import storage
    # Inspection is read-only. Quarantine, gate decisions and publishing rights
    # remain unchanged; ordinary Studio processing still enforces its guards.
    return FileResponse(storage.path(asset.source_path),media_type=asset.mime_type,filename=asset.filename,
        content_disposition_type='inline',headers={'Cache-Control':'private, no-store'})


@router.get('/auto-creatives/operations/{operation_id}/yield')
async def yield_status(operation_id:UUID,user:CurrentUser,session:SessionDep):
    return (await operations.describe(session,await operations.get(session,operation_id,user.id)))['yield']


@router.post('/auto-creatives/operations/{operation_id}/pause')
async def pause(operation_id:UUID,user:CurrentUser,session:SessionDep):
    operation=await operations.get(session,operation_id,user.id)
    await operations.pause(session,operation);await session.commit()
    return await operations.describe(session,operation)


@router.post('/auto-creatives/operations/{operation_id}/cancel')
async def cancel(operation_id:UUID,user:CurrentUser,session:SessionDep):
    operation=await operations.get(session,operation_id,user.id)
    await operations.cancel(session,operation);await session.commit()
    return await operations.describe(session,operation)


@router.post('/auto-creatives/operations/{operation_id}/resume')
async def resume(operation_id:UUID,payload:OperationResume,user:CurrentUser,session:SessionDep):
    operation=await operations.get(session,operation_id,user.id)
    flow=await flow_for(session,user,operation.flow_id)
    await operations.resume(session,flow,operation,payload);await session.commit()
    from app.services.auto_creatives import queue_job
    await queue_job(session,flow,'AUTOPILOT_RECONCILE',key='production-resume:'+str(operation.id)+':'+str(operation.expires_at))
    await session.commit();return await operations.describe(session,operation)


@router.post('/auto-creatives/operations/{operation_id}/repair-search-plan')
async def repair(operation_id:UUID,payload:SearchPlanRepairRequest,user:CurrentUser,session:SessionDep):
    operation=await operations.get(session,operation_id,user.id)
    flow=await flow_for(session,user,operation.flow_id)
    from app.services.resource_search_repair import repair
    return await repair(session,flow,operation,payload.reason)


@router.get('/admin/resource-usage')
async def admin_resources(user:CurrentUser,session:SessionDep,start:datetime|None=None,end:datetime|None=None,
        flow_id:UUID|None=None,operation_id:UUID|None=None,resource_type:str|None=None,environment:str|None=None,user_id:UUID|None=None,
        limit:int=Query(100,ge=1,le=500),offset:int=Query(0,ge=0)):
    from app.api.routes.ai_operations import require_admin,period
    require_admin(user);start,end=period(start,end)
    return await resource_views.usage(session,start=start,end=end,flow_id=flow_id,operation_id=operation_id,
        resource_type=resource_type,environment=environment,owner=user_id,limit=limit,offset=offset)


@router.post('/admin/circuit-breakers/{scope}/reset')
async def reset_resource_breaker(scope:str,user:CurrentUser,session:SessionDep):
    from app.api.routes.ai_operations import require_admin
    from app.db.resource_models import ResourceCircuitBreaker
    from app.core.config import settings
    from sqlalchemy import select
    require_admin(user)
    if scope!='environment' and not scope.startswith(('flow:','resource:')):
        raise Invalid('Неизвестная область защиты','INVALID_CIRCUIT_SCOPE')
    row=await session.scalar(select(ResourceCircuitBreaker).where(ResourceCircuitBreaker.environment==settings.ai_environment,
        ResourceCircuitBreaker.scope_key==scope).with_for_update())
    if row:row.status='CLOSED';row.reason=None;row.reset_at=None
    await session.commit()
    return {'status':'CLOSED','scope':scope,'budgetsReset':False}


@router.get('/admin/youtube-usage')
async def admin_youtube(user:CurrentUser,session:SessionDep,start:datetime|None=None,end:datetime|None=None):
    from app.api.routes.ai_operations import require_admin,period
    require_admin(user);start,end=period(start,end)
    return await resource_views.usage(session,start=start,end=end,resource_type='YOUTUBE_API')
