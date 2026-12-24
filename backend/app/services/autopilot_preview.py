"""Finite preview demand independent of publication accounts and calendar capacity."""
from sqlalchemy import select
from app.db.models import StudioOutput
from app.services.autopilot_config import configuration
from app.services.content_buffer import ContentBufferPlanner


async def buffer(session,flow,items,now):
    cfg=configuration(flow);target=cfg.publishing.preview_count
    variants=[i for i in items if i.kind=='VARIANT' and not i.data_json.get('autopilotLegacy') and not i.data_json.get('configurationSuperseded')]
    ids=[i.preview_output_id for i in variants if i.preview_output_id]
    outputs={o.id:o for o in await session.scalars(select(StudioOutput).where(StudioOutput.id.in_(ids)))} if ids else {}
    from app.services.storage import storage
    completed={i.id for i in variants if i.stage in {'REVIEW','READY_TO_PUBLISH'}
        and i.qa_json.get('status') in {'PASSED','WARNINGS'} and not i.qa_json.get('errors')
        and i.preview_output_id in outputs and outputs[i.preview_output_id].status.value=='ready'
        and outputs[i.preview_output_id].output_path and storage.path(outputs[i.preview_output_id].output_path).is_file()}
    creating={i.id for i in variants if i.stage=='CREATING'}-completed
    opt=cfg.optimization
    plan=ContentBufferPlanner().plan(account_count=1,posts_per_day=target,buffer_days=1,
        ready_publications=len(completed),in_progress_publications=len(creating),
        quality_mode=opt.quality_mode if opt else cfg.strategy.quality_mode,
        source_reserve_factor=opt.source_reserve_factor if opt else 1.25)
    discovery=plan
    from app.services.production_operations import enabled as controlled
    if controlled() and plan.missing_publications:
        from app.services.resource_reserve import coverage
        capacity=await coverage(session,flow,items,counted_ids=completed|creating,expected_yield=plan.expected_pass_variants_per_source)
        discovery=ContentBufferPlanner().plan(account_count=1,posts_per_day=target,buffer_days=1,
            ready_publications=len(completed),in_progress_publications=len(creating),
            quality_mode=opt.quality_mode if opt else cfg.strategy.quality_mode,
            source_reserve_factor=opt.source_reserve_factor if opt else 1.25,**capacity)
    return {'requiredCount':target,'readyCount':len(completed),'scheduledCount':0,'plannedCount':0,
        'awaitingApprovalCount':len(completed),'awaitingPassCount':0,'creatingCount':len(creating),
        'preparingSourceCount':0,'committedSourceCount':0,'missingCount':plan.missing_publications,
        'discoveryNeeded':discovery.missing_publications,'inProgressCount':len(creating),'optimization':discovery.as_dict(),
        'bufferStatus':plan.status,'bufferDaysActual':0,'configuredDays':0,'accountCount':0,'updatedAt':now}
