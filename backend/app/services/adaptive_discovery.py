"""Persisted sequential gate admission over the existing flow jobs, not another queue."""
from sqlalchemy import select
from app.db.models import utcnow
from app.db.auto_creative_models import FlowItem,VideoSuitabilityAnalysis,CreativeFlowJob
from app.services.autopilot_config import state,update_state,configuration


def cycle_progress(cycle,decisions):
    terminal={'PASS','WARN','REJECT','FAILED'}
    checked=sum(value in terminal for value in decisions)
    passed=decisions.count('PASS')
    active=any(value not in terminal for value in decisions)
    stop=passed>=cycle['targetPass'] or checked>=cycle['maxAnalyses']
    return {'checked':checked,'passed':passed,'active':active,'stop':stop}


async def start_cycle(session,flow,run,ranked,budget):
    from app.services.production_operations import enabled
    operation_id=None
    if enabled():
        from app.services.resource_ledger import active_for_flow
        from app.services.resource_policy import RUNNING
        operation=await active_for_flow(session,flow.id)
        if not operation or operation.status not in RUNNING:return 0
        operation_id=str(operation.id)
    candidates=[]
    for item,candidate,_ in ranked[:budget.get('topK',15)]:
        item.data_json={**item.data_json,'videoCheckDeferred':True,'gateCycleId':str(run.id)}
        candidates.append(str(item.id))
    cycle={'id':str(run.id),'candidateItems':candidates,'targetPass':budget.get('targetPassSources',budget.get('target_pass_sources',3)),
        'maxAnalyses':budget['video'],'createdAt':utcnow().isoformat()}
    if operation_id:cycle['productionOperationId']=operation_id
    update_state(flow,adaptiveGateCycle=cycle)
    return await advance_cycle(session,flow)


async def advance_cycle(session,flow):
    from app.services.auto_creative_search import current_gate,request_video_check,create_when_allowed
    from app.services.ai_policy import AIControlError
    from app.core.errors import Invalid
    from app.services.autopilot_optimization import require_deficit
    cycle=state(flow).get('adaptiveGateCycle')
    if not cycle:return 0
    from app.services.production_operations import enabled,stop_and_report
    operation=None
    if enabled():
        from app.services.resource_ledger import active_for_flow
        from app.services.resource_policy import RUNNING
        operation=await active_for_flow(session,flow.id)
        if not operation or operation.status not in RUNNING:return 0
        if cycle.get('productionOperationId')!=str(operation.id):
            # Only drop the obsolete pointer; candidates, gates and files stay intact.
            update_state(flow,adaptiveGateCycle=None)
            return 0
    if cycle.get('completedAt'):return 0
    if not cycle.get('candidateItems'):
        update_state(flow,adaptiveGateCycle={**cycle,'completedAt':utcnow().isoformat(),'completionReason':'EMPTY_CYCLE'})
        return 0
    await require_deficit(session,flow)
    ids=set(cycle['candidateItems'])
    items={str(i.id):i for i in await session.scalars(select(FlowItem).where(FlowItem.creative_flow_id==flow.id,FlowItem.kind=='IDEA')) if str(i.id) in ids}
    decisions=[];pending=[]
    for ident in cycle['candidateItems']:
        item=items.get(ident)
        if not item:continue
        gate=await current_gate(session,flow,item)
        if gate:decisions.append(gate.status)
        elif item.stage not in {'REJECTED','SKIPPED','NEEDS_ATTENTION'}:pending.append(item)
    progress=cycle_progress(cycle,decisions)
    update_state(flow,adaptiveGateCycle={**cycle,**progress})
    if progress['active']:return 1
    if progress['stop'] or not pending:
        # Keep unused ranked candidates as reserve; a later cycle may use them.
        update_state(flow,adaptiveGateCycle={**cycle,**progress,'completedAt':utcnow().isoformat()})
        if operation:
            if not progress['checked']:
                await stop_and_report(session,flow,operation,'NO_PROGRESS','STOP_NO_ELIGIBLE_CANDIDATES',
                    'В сохранённом списке нет доступных кандидатов для проверки. Проверка видео не запускалась.')
            elif not progress['passed']:
                await stop_and_report(session,flow,operation,'NO_PROGRESS','STOP_VIDEO_GATE_NO_YIELD',
                    'Проверенные кандидаты не дали подходящего исходника. Новый поиск автоматически не запускается.')
            else:
                operation.status='PLANNING';operation.current_stage='PLANNING'
        return 0
    for item in pending:
        try:
            from app.db.models import CreativeCandidate
            from app.services.autopilot_discovery import apply_consent
            from app.services.auto_creative_sources import rights,DIRECT_RIGHTS
            from app.services.autopilot_source_availability import defer_acquisition
            candidate=await session.get(CreativeCandidate,item.candidate_id)
            if not candidate or await defer_acquisition(session,flow,candidate):continue
            await apply_consent(session,flow,candidate)
            if rights(candidate) not in DIRECT_RIGHTS:
                item.stage='SKIPPED' if configuration(flow).strategy.source_policy=='OPEN_LICENSES' else 'NEEDS_ATTENTION'
                item.data_json={**item.data_json,'needsSourceRights':True}
                continue
            gate=await request_video_check(session,flow,item)
            item.data_json={**item.data_json,'videoCheckDeferred':False}
            await create_when_allowed(session,flow,item,gate)
            return 1
        except AIControlError:raise
        except Invalid as error:
            if error.code=='CONTENT_BUFFER_FULL':return 0
            item.stage='SKIPPED';item.error_message=error.detail
    return 0
