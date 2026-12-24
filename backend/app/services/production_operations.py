"""One operation holds a flow until completion or an explicit reviewed transition."""
import math,uuid
from datetime import timedelta
from sqlalchemy import select
from app.core.config import settings
from app.db.models import utcnow
from app.db.resource_models import AutoCreativeProductionOperation as Operation,OperationResourceBudget as Budget
from app.services.ai_policy import digest
from app.services.resource_policy import RUNNING,STOPPED,PROGRESS_FIELDS,ResourceControlError,limits_for
from app.services.resource_ledger import active_for_flow,lock,stop,utc


def enabled():return settings.autocreative_resource_control_enabled


async def preflight_queue(session,flow,operation):
    """The API must report a dead queue without waiting for that queue to run."""
    if operation is None or operation.status not in RUNNING:return False
    from app.services.resource_preflight import check,blocked_status
    health=await check(session,flow,stage='PROCESSING')
    if not health['passed']:
        await stop_and_report(session,flow,operation,blocked_status(health['code']),health['code'],health['message'])
        return False
    return True


async def start(session,flow,request=None,*,automatic=False,continuation=False):
    from app.services.autopilot_config import configuration,strategy_hash,preview_only,state,update_state
    from app.services.autopilot_views import buffer_state
    from app.db.auto_creative_models import CreativeFlow
    await session.execute(select(CreativeFlow.id).where(CreativeFlow.id==flow.id).with_for_update())
    await lock(session,'autocreative_operation:'+str(flow.id))
    cfg=configuration(flow)
    if automatic and state(flow).get('productionAutoHold'):
        previous=await session.scalar(select(Operation).where(Operation.flow_id==flow.id).order_by(Operation.created_at.desc()).limit(1))
        return previous,False
    if not automatic:update_state(flow,productionAutoHold=False)
    existing=await active_for_flow(session,flow.id)
    if existing and await release_recovery_review(session,flow,existing):existing=None
    if existing:
        if existing.strategy_version!=strategy_hash(cfg) and state(flow).get('confirmedStrategyHash')==strategy_hash(cfg):
            await stop(session,existing,'CANCELLED','STRATEGY_CHANGED')
        else:return existing,False
    buffer=await buffer_state(session,flow)
    missing=buffer['missingCount']
    if missing<=0:
        if not continuation:return None,False
        missing=1
    requested=getattr(request,'goal_ready_creatives',None)
    goal=min(missing,requested or missing)
    overrides={kind:getattr(request,field,{}) if request else {} for kind,field in
        [('YOUTUBE','youtube_limits'),('AI','ai_limits'),('PROCESSING','processing_limits')]}
    from app.services.autopilot_config import effective_approval_mode
    preview=preview_only(flow);auto=effective_approval_mode(flow) in {'AUTO','WARNINGS_ONLY'} and not preview
    limits=limits_for(preview=preview,auto=auto,quality=cfg.strategy.quality_mode,overrides=overrides)
    if requested and requested>limits['PROCESSING']['max_previews']:
        raise ResourceControlError('GOAL_EXCEEDS_PROCESSING_BUDGET','Увеличьте бюджет preview для выбранного количества.')
    goal=min(goal,int(limits['PROCESSING']['max_previews']))
    if goal<=0:raise ResourceControlError('PREVIEW_BUDGET_REQUIRED','Бюджет создания preview равен нулю.')
    generation=state(flow).get('productionGeneration',0)
    deficit=digest({'required':buffer['requiredCount'],'ready':buffer['readyCount'],'scheduled':buffer['scheduledCount'],
        'creating':buffer['inProgressCount'],'accounts':buffer['accountCount'],'generation':generation,
        'publishing':cfg.publishing.model_dump(mode='json'),'strategy':strategy_hash(cfg)})
    intent=getattr(request,'idempotency_key',None)
    key=digest({'flow':str(flow.id),'deficit':deficit,'strategy':strategy_hash(cfg),
        'bucket':int(utcnow().timestamp()//1800),'intent':intent}) if not intent else digest({'flow':str(flow.id),'intent':intent})
    duplicate=await session.scalar(select(Operation).where(Operation.flow_id==flow.id,Operation.idempotency_key==key))
    if duplicate:return duplicate,False
    expected=buffer.get('optimization',{}).get('expected_pass_variants_per_source') or cfg.variants_per_idea
    reserve=cfg.optimization.source_reserve_factor if cfg.optimization else 1.25
    target=1 if preview else max(1,math.ceil(math.ceil(goal/max(.25,expected))*reserve))
    operation=Operation(flow_id=flow.id,user_id=flow.user_id,campaign_id=cfg.campaign_id,
        idempotency_key=key,deficit_version=deficit,strategy_version=strategy_hash(cfg),active_slot=True,
        goal_ready_creatives=goal,goal_pass_sources=target,status='CREATED',current_stage='BUFFER_CHECK',
        progress_json={key:0 for key in PROGRESS_FIELDS},metadata_json={'profile':'PREVIEW' if preview else cfg.strategy.quality_mode,
            'approvalMode':'ASSISTED' if preview or not auto else 'AUTO','createdAutomatically':automatic,'queryPlanRepairs':0,
            'continuationOnly':continuation,
            'goalKind':'CREATIVE' if continuation else 'PREVIEW',
            'baselineReadyIds':await ready_item_ids(session,flow),
            'baselinePublishableIds':await ready_item_ids(session,flow,publishable_only=True)},
        expires_at=utcnow()+timedelta(seconds=limits['PROCESSING']['max_operation_duration_seconds']))
    session.add(operation);await session.flush()
    for kind in limits:
        budget=Budget(operation_id=operation.id,kind=kind,limits_json=limits[kind],used_json={})
        session.add(budget);await session.flush()
        setattr(operation,{'YOUTUBE':'youtube_budget_id','AI':'ai_budget_id','PROCESSING':'processing_budget_id'}[kind],budget.id)
    update_state(flow,productionOperationId=str(operation.id))
    if continuation:operation.goal_ready_creatives=1
    await session.flush();return operation,True


async def ready_item_ids(session,flow,*,publishable_only=False):
    from app.db.auto_creative_models import FlowItem
    from app.db.models import StudioOutput
    from app.services.storage import storage
    result=[]
    for item in await session.scalars(select(FlowItem).where(FlowItem.creative_flow_id==flow.id,
        FlowItem.kind=='VARIANT',FlowItem.stage.in_(['READY_TO_PUBLISH','SCHEDULED','PUBLISHED'] if publishable_only else ['REVIEW','READY_TO_PUBLISH','SCHEDULED','PUBLISHED']))):
        if item.data_json.get('configurationSuperseded') or item.data_json.get('autopilotLegacy') or item.qa_json.get('errors'):continue
        if item.qa_json.get('status') not in {'PASSED','WARNINGS'}:continue
        ident=item.preview_output_id if item.stage=='REVIEW' else item.output_id
        output=await session.get(StudioOutput,ident) if ident else None
        if output and output.status.value=='ready' and output.output_path and storage.path(output.output_path).is_file():result.append(str(item.id))
    return result


async def release_recovery_review(session,flow,operation):
    """A verified recovery output needs item review, not a flow-wide stop.

    Only the successful, cache-only recovery is released. Budget, infrastructure,
    failed-planner and unknown-outcome stops continue to own their active slot.
    This also repairs operations persisted before the fix, without rerendering.
    """
    if (not operation.active_slot or operation.flow_id!=flow.id or
            operation.status!='NEEDS_ATTENTION' or operation.stop_reason!='RECOVERY_PREVIEW_READY' or
            not operation.metadata_json.get('recoveryOnly')):return False
    await lock(session,'resource-operation:'+str(operation.id))
    await session.refresh(operation,with_for_update=True)
    if not operation.active_slot or operation.status!='NEEDS_ATTENTION' or operation.stop_reason!='RECOVERY_PREVIEW_READY':return False
    from app.db.models import StudioMediaJob,StudioOutput
    from app.db.auto_creative_models import FlowItem
    from app.services.storage import storage
    await session.flush()
    jobs=list(await session.scalars(select(StudioMediaJob).where(StudioMediaJob.user_id==flow.user_id,
            StudioMediaJob.kind=='cache_recovery',
            StudioMediaJob.payload_json['productionOperationId'].as_string()==str(operation.id))))
    if any((job.result_json or {}).get('recoveryStatus')!='RECOVERY_PREVIEW_READY' for job in jobs):return False
    for job in jobs:
        result=job.result_json or {}
        if result.get('recoveryStatus')!='RECOVERY_PREVIEW_READY':continue
        item=await session.scalar(select(FlowItem).where(FlowItem.creative_flow_id==flow.id,
            FlowItem.kind=='VARIANT',FlowItem.analysis_job_id==job.id,
            FlowItem.preview_output_id==result.get('previewOutputId')))
        if not item or item.stage!='NEEDS_ATTENTION' or not item.data_json.get('recoveryFromCache'):continue
        checks=item.qa_json or {}
        if checks.get('errors') or (checks.get('components',{}).get('technical') or {}).get('status')!='PASS':continue
        output=await session.get(StudioOutput,item.preview_output_id)
        if not output or output.status.value!='ready' or not output.output_path or not storage.path(output.output_path).is_file():continue
        operation.status='COMPLETED';operation.current_stage='COMPLETED';operation.active_slot=None
        operation.error_code=None;operation.error_message=None;operation.finished_at=utcnow()
        operation.metadata_json={**operation.metadata_json,'completionKind':'RECOVERY_PREVIEW',
            'reviewRequiredItemId':str(item.id)}
        from app.services.autopilot_config import state,update_state
        update_state(flow,productionGeneration=int(state(flow).get('productionGeneration',0))+1)
        from app.services.cache_recovery import release_finished_hold
        await release_finished_hold(session,flow,item)
        from app.services.autopilot_exceptions import resolve,report
        await resolve(session,flow,code='RECOVERY_PREVIEW_READY')
        await report(session,flow,'RECOVERY_PREVIEW_READY',
            'Preview восстановлен и ожидает проверки. Подготовка остальных роликов продолжается.',
            item=item,category='QA',severity='WARNING',action='Посмотреть и проверить восстановленный preview',
            metadata={'productionOperationId':str(operation.id)})
        await session.flush();return True
    return False


async def get(session,operation_id,owner):
    from app.core.errors import NotFound
    operation=await session.get(Operation,operation_id)
    if not operation or operation.user_id!=owner:raise NotFound('Операция не найдена')
    return operation


async def describe(session,operation):
    if operation is None:return None
    budgets=list(await session.scalars(select(Budget).where(Budget.operation_id==operation.id)))
    return {'id':str(operation.id),'flowId':str(operation.flow_id),'status':operation.status,'currentStage':operation.current_stage,
        'goalReadyCreatives':operation.goal_ready_creatives,'goalPassSources':operation.goal_pass_sources,
        'goalKind':operation.metadata_json.get('goalKind','PREVIEW'),
        'budgets':{b.kind:{'id':str(b.id),'limits':b.limits_json,'used':b.used_json} for b in budgets},
        'progress':operation.progress_json,'yield':operation.metadata_json.get('filterYield'),
        'stopReason':operation.stop_reason,'message':operation.error_message,'expiresAt':operation.expires_at,
        'createdAt':operation.created_at,'startedAt':operation.started_at,'finishedAt':operation.finished_at,
        'nextActionAt':operation.next_action_at,'repairs':operation.metadata_json.get('queryPlanRepairs',0)}


async def pause(session,operation):
    await control_lock(session,operation)
    if operation.active_slot:await stop(session,operation,'PAUSED','OPERATOR_PAUSED')


async def cancel(session,operation):
    await control_lock(session,operation)
    await stop(session,operation,'CANCELLED','OPERATOR_CANCELLED')
    from app.db.auto_creative_models import CreativeFlow
    from app.services.autopilot_config import update_state
    flow=await session.get(CreativeFlow,operation.flow_id)
    if flow:update_state(flow,productionAutoHold=True)


async def resume(session,flow,operation,request=None):
    from app.services.resource_preflight import check,blocked_status
    await control_lock(session,operation)
    if operation.status in {'COMPLETED','CANCELLED'}:raise ResourceControlError('OPERATION_TERMINAL',status='DEPENDENCY_BLOCKED')
    if operation.status=='FILTER_COLLAPSE':raise ResourceControlError('SEARCH_PLAN_REPAIR_REQUIRED',status='FILTER_COLLAPSE')
    health=await check(session,flow,stage='PROCESSING')
    if not health['passed']:
        await stop(session,operation,blocked_status(health['code']),health['code'],health['message']);return operation
    updates={kind:getattr(request,field,{}) if request else {} for kind,field in
        [('YOUTUBE','youtube_limits'),('AI','ai_limits'),('PROCESSING','processing_limits')]}
    budgets=list(await session.scalars(select(Budget).where(Budget.operation_id==operation.id).with_for_update()))
    for budget in budgets:
        changed=updates[budget.kind]
        validated=limits_for(preview=operation.metadata_json.get('profile')=='PREVIEW',overrides={budget.kind:changed})[budget.kind]
        if changed:budget.limits_json={**budget.limits_json,**{key:validated[key] for key in changed}}
        from app.services.resource_policy import check_limits
        check_limits(budget.limits_json,budget.used_json,{})
    if operation.status=='BUDGET_EXHAUSTED' and not any(updates.values()):
        raise ResourceControlError('OPERATION_BUDGET_INCREASE_REQUIRED')
    operation.status='PREFLIGHT';operation.current_stage='PREFLIGHT';operation.stop_reason=None
    operation.error_code=None;operation.error_message=None;operation.finished_at=None;operation.next_action_at=utcnow()
    duration=next(b.limits_json['max_operation_duration_seconds'] for b in budgets if b.kind=='PROCESSING')
    operation.expires_at=utcnow()+timedelta(seconds=duration)
    from app.db.resource_models import OperationQuery
    completed_query=await session.scalar(select(OperationQuery.id).where(OperationQuery.operation_id==operation.id,
        OperationQuery.status=='COMPLETED').limit(1))
    if completed_query:operation.metadata_json={**operation.metadata_json,'resumeExistingSearch':True}
    from app.db.auto_creative_models import CreativeFlowJob
    for job in await session.scalars(select(CreativeFlowJob).where(CreativeFlowJob.operation_id==operation.id,
            CreativeFlowJob.status=='DEFERRED')):
        job.status='QUEUED';job.error_code=None;job.error_message=None;job.finished_at=None
    from app.services.autopilot_config import update_state
    update_state(flow,aiControlPause=None)
    await session.flush();return operation


async def control_lock(session,operation):
    # Match the worker's flow -> operation order; controls must not invert it.
    from app.db.auto_creative_models import CreativeFlow
    await session.execute(select(CreativeFlow.id).where(CreativeFlow.id==operation.flow_id).with_for_update())
    await lock(session,'resource-operation:'+str(operation.id))
    await session.refresh(operation,with_for_update=True)


async def stop_and_report(session,flow,operation,status,reason,message=None):
    from app.services.autopilot_exceptions import report
    await stop(session,operation,status,reason,message)
    await report(session,flow,reason,operation.error_message,category='PIPELINE',severity='BLOCKING',retry=False,
        action='Проверить причину остановки операции',metadata={'productionOperationId':str(operation.id),'operationStatus':status})


async def admit_discovery(session,flow):
    from app.services.resource_preflight import check,blocked_status
    operation,_=await start(session,flow,automatic=True)
    if not operation or operation.status not in RUNNING:return None
    if operation.metadata_json.get('recoveryOnly') or operation.metadata_json.get('continuationOnly'):return None
    if utc(operation.expires_at)<=utcnow():
        await stop_and_report(session,flow,operation,'NO_PROGRESS','OPERATION_DEADLINE_EXCEEDED');return None
    if operation.next_action_at and utc(operation.next_action_at)>utcnow():return None
    from app.services.resource_reserve import available
    reusable=await available(session,flow,limit=60)
    health=await check(session,flow,stage='PROCESSING' if reusable else 'DISCOVERY')
    if not health['passed']:
        await stop_and_report(session,flow,operation,blocked_status(health['code']),health['code'],health['message']);return None
    budget=await session.get(Budget,operation.youtube_budget_id)
    used=budget.used_json.get('used_search_cycles',0)
    if not reusable and used>=budget.limits_json['max_search_cycles'] and not any(operation.metadata_json.get(k) for k in ('repairAuthorized','resumeExistingSearch')):
        await stop_and_report(session,flow,operation,'NO_PROGRESS','STOP_NO_OUTPUT');return None
    if operation.status not in {'CREATED','PREFLIGHT','SEARCHING'}:return None
    operation.status='PREFLIGHT';operation.current_stage='PREFLIGHT'
    operation.started_at=operation.started_at or utcnow()
    await session.flush();return operation


async def complete_if_ready(session,flow,operation):
    if not operation or operation.status not in RUNNING:return False
    if utc(operation.expires_at)<=utcnow():
        await stop_and_report(session,flow,operation,'NO_PROGRESS','OPERATION_DEADLINE_EXCEEDED');return False
    current=set(await ready_item_ids(session,flow))-set(operation.metadata_json.get('baselineReadyIds',[]))
    from app.db.auto_creative_models import FlowItem
    publishable=set(await ready_item_ids(session,flow,publishable_only=True))-set(operation.metadata_json.get('baselinePublishableIds',[]))
    from app.services.autopilot_config import configuration
    cfg=configuration(flow)
    if cfg.publishing.auto_description and not cfg.publishing.caption.strip():
        publishable={str(i.id) for i in await session.scalars(select(FlowItem).where(FlowItem.id.in_([uuid.UUID(x) for x in publishable])))
            if i.stage in {'SCHEDULED','PUBLISHED'} or (i.data_json.get('publicationCaption') or {}).get('status')=='READY'}
    count=len(publishable) if operation.metadata_json.get('goalKind')=='CREATIVE' else len(current)
    operation.progress_json={**operation.progress_json,'new_ready_creatives':len(publishable)}
    auto=operation.metadata_json.get('approvalMode')=='AUTO'
    if count<operation.goal_ready_creatives or auto and not publishable:
        cycle=(flow.settings_json or {}).get('autopilot',{}).get('adaptiveGateCycle') or {}
        if current and cycle.get('completedAt') and cycle.get('productionOperationId')==str(operation.id):
            from app.db.models import StudioMediaJob
            from app.db.auto_creative_models import CreativeFlowJob
            pending=await session.scalar(select(FlowItem.id).where(FlowItem.creative_flow_id==flow.id,FlowItem.kind=='VARIANT',
                FlowItem.stage.in_(['CREATING','FULL_RENDER'])).limit(1))
            jobs=await session.scalar(select(CreativeFlowJob.id).where(CreativeFlowJob.operation_id==operation.id,
                CreativeFlowJob.status.in_(['QUEUED','RUNNING']),CreativeFlowJob.stage.not_in(['ADVANCE','AUTOPILOT_RECONCILE','PERFORMANCE_COLLECTION'])).limit(1))
            media=await session.scalar(select(StudioMediaJob.id).where(StudioMediaJob.payload_json['productionOperationId'].as_string()==str(operation.id),
                StudioMediaJob.status.in_(['queued','processing','waiting_ai'])).limit(1))
            if not pending and not jobs and not media:
                reason='PREVIEW_REVIEW_REQUIRED' if count>=operation.goal_ready_creatives else 'INSUFFICIENT_DISTINCT_VARIANTS'
                await stop_and_report(session,flow,operation,'NEEDS_ATTENTION',reason,
                    'Готовые preview требуют просмотра. Новый поиск не запускается.' if reason=='PREVIEW_REVIEW_REQUIRED' else
                    f'Подготовлено {count} preview из {operation.goal_ready_creatives}. Для остальных не хватило достаточно разного материала; результаты сохранены.')
        return False
    operation.status='COMPLETED';operation.current_stage='COMPLETED';operation.finished_at=utcnow();operation.active_slot=None
    operation.error_code=None;operation.error_message=None;operation.stop_reason=None
    from app.services.autopilot_config import state,update_state
    update_state(flow,productionGeneration=int(state(flow).get('productionGeneration',0))+1,
                 productionCooldownUntil=(utcnow()+timedelta(minutes=60)).isoformat())
    await session.flush();return True
