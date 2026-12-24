"""Demand guards shared by manual entry points and the existing job consumer."""
from sqlalchemy import select
from app.core.errors import Invalid
from app.db.models import utcnow
from app.db.auto_creative_models import CreativeFlowJob
from app.services.autopilot_config import is_autopilot,configuration,state,update_state
from app.services.ai_policy import mode_profile

NEW_CONTENT_STAGES={'DISCOVERY','VIDEO_ACQUISITION','VIDEO_ANALYSIS','SOURCE_DOWNLOAD','VARIANT_PLANNING','WINNER_MUTATION'}
AI_PAUSE_CODES={'AI_ENVIRONMENT_DISABLED','AI_ENVIRONMENT_NOT_CONFIGURED','AI_SHARED_KEY_BLOCKED',
    'AI_BUDGET_EXCEEDED','AI_CIRCUIT_BREAKER_OPEN','AI_PRICE_NOT_CONFIGURED','AI_REQUEST_IN_PROGRESS',
    'AI_BATCH_PENDING','AI_BATCH_DISABLED','DUPLICATE_RETRY_BLOCKED'}


def profile(flow):
    cfg=configuration(flow)
    return mode_profile(cfg.optimization.quality_mode if cfg.optimization else cfg.strategy.quality_mode)


async def require_deficit(session,flow):
    if not is_autopilot(flow):return None
    from app.services.autopilot_views import buffer_state
    buffer=await buffer_state(session,flow)
    if buffer['missingCount']<=0:
        update_state(flow,contentBufferStatus='CONTENT_BUFFER_FULL')
        raise Invalid('Контентный календарь заполнен. Новый поиск временно не требуется','CONTENT_BUFFER_FULL')
    return buffer


async def admit_job(session,flow,job):
    if not is_autopilot(flow) or job.stage not in NEW_CONTENT_STAGES:return True
    from app.services.production_operations import enabled,start
    if enabled():
        from app.db.resource_models import AutoCreativeProductionOperation as Operation
        operation=await session.get(Operation,job.operation_id) if job.operation_id else (await start(session,flow,automatic=True))[0]
        from app.services.resource_policy import RUNNING
        if operation is None or operation.status not in RUNNING:
            job.status='DEFERRED';job.error_code=operation.error_code if operation else 'CONTENT_BUFFER_FULL'
            job.error_message=operation.error_message if operation else 'Контентный календарь заполнен.'
            return False
        job.operation_id=operation.id
        from dataclasses import replace
        from app.services.ai_policy import ai_context
        ai_context.set(replace(ai_context.get(),operation_id=operation.id))
    try:await require_deficit(session,flow)
    except Invalid as error:
        if error.code!='CONTENT_BUFFER_FULL':raise
        job.status='DEFERRED';job.error_code=error.code;job.error_message=error.detail
        return False
    return True


async def resume_deferred(session,flow):
    try:await require_deficit(session,flow)
    except Invalid as error:
        if error.code=='CONTENT_BUFFER_FULL':return 0
        raise
    count=0
    for job in await session.scalars(select(CreativeFlowJob).where(CreativeFlowJob.creative_flow_id==flow.id,
            CreativeFlowJob.status=='DEFERRED',CreativeFlowJob.error_code=='CONTENT_BUFFER_FULL')):
        from app.services.production_operations import enabled
        if enabled() and job.operation_id:
            from app.db.resource_models import AutoCreativeProductionOperation
            from app.services.resource_policy import RUNNING
            op=await session.get(AutoCreativeProductionOperation,job.operation_id)
            if not op or op.status not in RUNNING:continue
        job.status='QUEUED';job.error_code=None;job.error_message=None;count+=1
    if count:update_state(flow,contentBufferStatus='CONTENT_SHORTAGE')
    return count


async def pause_for_ai_control(session,flow,job,error):
    job.status='DEFERRED';job.error_code=error.code;job.error_message=error.detail
    job.finished_at=utcnow()
    from app.services.autopilot_exceptions import report
    winner=error.code=='AI_BUDGET_EXCEEDED' and (job.stage=='WINNER_MUTATION' or getattr(error,'budget_bucket',None)=='winner_mutation')
    if winner and job.entity_id:
        from app.db.auto_creative_models import FlowItem
        item=await session.get(FlowItem,job.entity_id)
        if item:
            item.data_json={**item.data_json,'aiPausedPreviousStage':item.stage}
            item.stage='NEEDS_ATTENTION';item.error_message='Недостаточно отдельного AI-бюджета для новых версий победителя'
    await report(session,flow,error.code,error.detail,category='WINNER' if winner else 'SETTINGS',severity='WARNING',
        action='Проверить бюджет и подключение ИИ. Сохранённые результаты не потеряны.',retry=False,
        metadata={'stage':job.stage})
    pause={'code':error.code,'at':utcnow().isoformat(),'requestId':getattr(error,'request_id',None)}
    pending={**state(flow).get('aiDeferredRequests',{}),str(job.id):pause}
    update_state(flow,aiControlPause=state(flow).get('aiControlPause') if winner else pause,aiDeferredRequests=pending)


async def clear_completed_ai_pause(session,flow):
    from app.db.models import StudioMediaJob
    unfinished=await session.scalar(select(CreativeFlowJob.id).where(CreativeFlowJob.creative_flow_id==flow.id,
        CreativeFlowJob.status=='DEFERRED',CreativeFlowJob.error_code.in_(AI_PAUSE_CODES)).limit(1))
    studio=await session.scalar(select(StudioMediaJob.id).where(StudioMediaJob.status=='waiting_ai',
        StudioMediaJob.payload_json['creativeFlowId'].as_string()==str(flow.id)).limit(1))
    if unfinished or studio:return
    from app.services.autopilot_exceptions import resolve
    for code in AI_PAUSE_CODES:await resolve(session,flow,code=code)
    update_state(flow,aiControlPause=None,aiDeferredRequests={})


async def wake_ai_jobs(session,flow,codes):
    """An explicit configuration change permits one guarded attempt, not a paid retry loop."""
    from app.db.models import StudioMediaJob
    pending=dict(state(flow).get('aiDeferredRequests',{}))
    for job in await session.scalars(select(CreativeFlowJob).where(CreativeFlowJob.creative_flow_id==flow.id,
            CreativeFlowJob.status=='DEFERRED',CreativeFlowJob.error_code.in_(codes))):
        job.status='QUEUED';job.error_code=None;job.error_message=None;pending.pop(str(job.id),None)
        if job.entity_id:
            from app.db.auto_creative_models import FlowItem
            item=await session.get(FlowItem,job.entity_id)
            if item and item.data_json.get('aiPausedPreviousStage'):
                item.stage=item.data_json['aiPausedPreviousStage'];item.error_message=None
                item.data_json={**item.data_json,'aiPausedPreviousStage':None}
    for job in await session.scalars(select(StudioMediaJob).where(StudioMediaJob.status=='waiting_ai',
            StudioMediaJob.payload_json['creativeFlowId'].as_string()==str(flow.id))):
        if ((job.result_json or {}).get('aiPause') or {}).get('code') in codes:
            job.status='queued';job.error_message=None
            from app.db.auto_creative_models import FlowItem
            parent=await session.scalar(select(FlowItem).where(FlowItem.creative_flow_id==flow.id,FlowItem.analysis_job_id==job.id))
            if parent and parent.data_json.get('aiPausedPreviousStage'):
                parent.stage=parent.data_json['aiPausedPreviousStage'];parent.error_message=None
                parent.data_json={**parent.data_json,'aiPausedPreviousStage':None}
    pause=state(flow).get('aiControlPause')
    update_state(flow,aiControlPause=None if pause and pause.get('code') in codes else pause,aiDeferredRequests=pending)


def gate_policy(flow):
    """Only content/compliance context, never account IDs or secrets."""
    snapshot=state(flow).get('campaignSnapshot') or {}
    fields=('language','geo','allowedCtas','approvedUrls','forbiddenClaims','responsibleText','complianceConfirmed')
    result={name:snapshot[name] for name in fields if name in snapshot}
    if not result:
        result={name:(flow.settings_json or {}).get(name) for name in fields if name in (flow.settings_json or {})}
    return result
