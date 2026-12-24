"""Select one retained preview for AUTO before buying another source or render batch."""
from sqlalchemy import select
from app.db.models import StudioMediaJob,MediaAsset,StudioOutput
from app.db.auto_creative_models import FlowItem,FlowSource
from app.services.autopilot_config import effective_approval_mode


async def missing_preview(session,flow,operation):
    """Restore one lost preview from its saved plan; never reacquire or reanalyse."""
    if operation.status not in {'CREATED','PREFLIGHT'}:return False
    from copy import deepcopy
    from app.services.storage import storage
    from app.services import auto_creatives as auto
    from app.services.creative_factory import validate_plan
    from app.services.resource_preflight import check,blocked_status
    from app.services.production_operations import stop_and_report
    from app.services.tasks import enqueue
    from app.core.errors import Invalid,Conflict
    for item in await session.scalars(select(FlowItem).where(FlowItem.creative_flow_id==flow.id,
            FlowItem.kind=='VARIANT',FlowItem.stage=='REVIEW')):
        if item.data_json.get('autopilotLegacy') or item.data_json.get('configurationSuperseded'):continue
        old=await session.get(StudioOutput,item.preview_output_id) if item.preview_output_id else None
        if old and old.output_path and storage.path(old.output_path).is_file():continue
        job=await session.get(StudioMediaJob,item.analysis_job_id) if item.analysis_job_id else None
        source=await session.get(FlowSource,item.source_id) if item.source_id else None
        asset=await session.get(MediaAsset,source.asset_id) if source else None
        plan=next((p for p in (job.result_json or {}).get('plans',[]) if p.get('variantId')==str(item.variant_id)),None) if job else None
        if not plan or not asset or not asset.source_path or not storage.path(asset.source_path).is_file():continue
        try:
            await auto.usable_source(session,flow,item)
            from app.services.autopilot_config import configuration
            cfg=configuration(flow)
            validate_plan(plan,(asset.duration_ms or 0)/1000,cfg.min_seconds,cfg.max_seconds)
        except (Invalid,Conflict,ValueError,KeyError,TypeError):continue
        health=await check(session,flow,stage='PROCESSING')
        if not health['passed']:
            await stop_and_report(session,flow,operation,blocked_status(health['code']),health['code'],health['message'])
            return True
        plan=deepcopy(plan);plan.update(productionOperationId=str(operation.id),recoveryFromCache=True)
        from sqlalchemy import func
        last=await session.scalar(select(func.max(StudioOutput.variant_number)).where(StudioOutput.project_id==item.project_id)) or 0
        output=StudioOutput(project_id=item.project_id,variant_number=last+1,kind='preview',
            generation_seed=old.generation_seed if old else 1,
            metadata_json={'creative':plan,'productionOperationId':str(operation.id),'allow_paid_ai_calls':False})
        session.add(output);await session.flush()
        operation.goal_ready_creatives=1;operation.goal_pass_sources=0
        operation.metadata_json={**operation.metadata_json,'continuationOnly':True,'recoveryOnly':True,
            'goalKind':'PREVIEW','restoredPreviewItemId':str(item.id)}
        operation.status='RENDERING_PREVIEW';operation.current_stage='RENDERING_PREVIEW'
        item.preview_output_id=output.id;item.stage='CREATING';item.approved_at=None
        item.qa_json={};item.data_json={**item.data_json,'cachedPreviewRestored':True,'forceAiQa':False,
            'productionOperationId':str(operation.id),'previousPreviewOutputId':old.id if old else None}
        await auto.queue_job(session,flow,'ADVANCE',item=item,key='restore-preview:'+str(operation.id)+':'+str(item.id))
        await session.commit()
        await enqueue('studio_generation',output_id=output.id)
        return True
    return False


async def ready_preview(session,flow,operation):
    if operation.status not in {'CREATED','PREFLIGHT'} or effective_approval_mode(flow) not in {'AUTO','WARNINGS_ONLY'}:return False
    from app.services.storage import storage
    from app.services.variant_selection import variant_score
    from app.services import auto_creatives as auto
    scored=[]
    for item in await session.scalars(select(FlowItem).where(FlowItem.creative_flow_id==flow.id,FlowItem.kind=='VARIANT',FlowItem.stage=='REVIEW')):
        if item.data_json.get('autopilotLegacy') or item.data_json.get('configurationSuperseded') or item.qa_json.get('errors'):continue
        checks=item.qa_json.get('components') or {}
        if (checks.get('creative') or {}).get('status') not in {'NOT_SELECTED','LOCAL_REVIEW'}:continue
        if any((checks.get(k) or {}).get('status')!='PASS' for k in ('technical','source','timeline','audio')):continue
        output=await session.get(StudioOutput,item.preview_output_id) if item.preview_output_id else None
        if not output or output.status.value!='ready' or not output.output_path or not storage.path(output.output_path).is_file():continue
        job=await session.get(StudioMediaJob,item.analysis_job_id) if item.analysis_job_id else None
        source=await session.get(FlowSource,item.source_id) if item.source_id else None
        asset=await session.get(MediaAsset,source.asset_id) if source else None
        if not job or not asset:continue
        plan=next((p for p in (job.result_json or {}).get('plans',[]) if p.get('variantId')==str(item.variant_id)),None)
        if not plan:continue
        try:await auto.usable_source(session,flow,item)
        except Exception as error:
            from app.core.errors import Invalid,Conflict
            if not isinstance(error,(Invalid,Conflict)):raise
            continue
        result=job.result_json or {}
        score=variant_score(plan,(asset.duration_ms or 0)/1000,result.get('sourceWords',[]),result.get('audioFeatures'))
        if score>-10000:scored.append((score,item))
    if not scored:return False
    item=max(scored,key=lambda row:(row[0],str(row[1].id)))[1]
    operation.goal_ready_creatives=1;operation.goal_pass_sources=0
    operation.metadata_json={**operation.metadata_json,'continuationOnly':True,'goalKind':'CREATIVE','reusedPreviewItemId':str(item.id)}
    operation.status='QA';operation.current_stage='QA'
    item.data_json={**item.data_json,'forceAiQa':True,'productionOperationId':str(operation.id)}
    item.stage='CREATING'
    await auto.queue_job(session,flow,'ADVANCE',item=item,key='reuse-preview:'+str(operation.id)+':'+str(item.id))
    return True
