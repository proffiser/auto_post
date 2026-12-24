"""Additive mappings only. No media movement, queue replay or schedule changes."""
from sqlalchemy import select,func
from app.db.models import StudioProject,StudioMediaJob,StudioOutput,CreativeVariant,MediaAsset,Post
from app.db.auto_creative_models import CreativeFlow
from app.services.studio_workflow import map_flow


async def migrate(session,*,apply=False):
    report={'mode':'apply' if apply else 'dry-run','mapped':0,'skipped':0,'needsReview':0,'errors':0,'flows':[]}
    before={model.__tablename__:await session.scalar(select(func.count()).select_from(model))
        for model in [StudioOutput,CreativeVariant,MediaAsset,Post]}
    flows=list(await session.scalars(select(CreativeFlow).order_by(CreativeFlow.created_at)))
    for flow in flows:
        flow_id,owner=flow.id,flow.user_id
        mapped=await session.scalar(select(StudioProject).where(StudioProject.user_id==owner,
            StudioProject.settings_json['creativeFlowId'].as_string()==str(flow_id),
            StudioProject.settings_json['workflowVersion'].as_integer().is_not(None)).limit(1))
        if mapped:
            report['skipped']+=1;continue
        if not apply:
            report['mapped']+=1;continue
        try:
            project=await map_flow(session,owner,flow_id)
            report['mapped']+=1
            report['flows'].append({'flowId':str(flow_id),'projectId':str(project.id)})
        except Exception:
            await session.rollback();report['errors']+=1
            report['flows'].append({'flowId':str(flow_id),'error':'FLOW_MAPPING_FAILED'})
    # Uniqueizer jobs already reference their original StudioProject. Keep that ID.
    report['legacyProjectCount']=await session.scalar(select(func.count()).select_from(StudioProject))
    report['uniqueizerJobs']=await session.scalar(select(func.count()).select_from(StudioMediaJob).where(StudioMediaJob.kind=='creative_analysis'))
    after={model.__tablename__:await session.scalar(select(func.count()).select_from(model))
        for model in [StudioOutput,CreativeVariant,MediaAsset,Post]}
    report['existingCountsPreserved']=before==after
    if before!=after:raise RuntimeError('Migration changed existing media or publication counts')
    return report
