"""Inventory first; opt-in metadata migration. Never moves or deletes media/Post records.

Run inside the staging app:
AUTOPILOT_MIGRATION_ENVIRONMENT=staging python scripts/autopilot_migrate.py --flow UUID
Add --apply --campaign UUID after a database backup. This leaves the flow paused
and requires explicit strategy/rights confirmation in the new UI.
"""
import argparse,asyncio,hashlib,json,os,sys,uuid
from pathlib import Path
from sqlalchemy import select
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import MediaAsset,StudioOutput,utcnow
from app.db.auto_creative_models import CreativeFlow,FlowSource,FlowItem,CreativeFlowJob,CreativeDistribution
from app.services.autopilot_config import is_autopilot
from app.services.storage import storage


async def inventory(session,flow):
    items=list(await session.scalars(select(FlowItem).where(FlowItem.creative_flow_id==flow.id)))
    sources=list(await session.scalars(select(FlowSource).where(FlowSource.creative_flow_id==flow.id)))
    media=[]
    for source in sources:
        asset=await session.get(MediaAsset,source.asset_id)
        if asset:media.append(('source',str(asset.id),asset.source_path))
    for item in items:
        for kind,ident in [('preview',item.preview_output_id),('render',item.output_id)]:
            output=await session.get(StudioOutput,ident) if ident else None
            if output and output.output_path:media.append((kind,str(ident),output.output_path))
    files=[]
    for kind,ident,path in media:
        file=storage.path(path);files.append({'kind':kind,'id':ident,'exists':file.is_file(),
            'sha256':hashlib.sha256(file.read_bytes()).hexdigest() if file.is_file() else None})
    distributions=list(await session.scalars(select(CreativeDistribution.post_id).where(CreativeDistribution.creative_flow_id==flow.id)))
    return {'flowId':str(flow.id),'version':2 if is_autopilot(flow) else 1,'items':len(items),
        'sources':len(sources),'files':sorted(files,key=lambda f:(f['kind'],f['id'])),'postIds':sorted(distributions)}


async def main(args):
    if args.apply and (os.environ.get('AUTOPILOT_MIGRATION_ENVIRONMENT')!='staging' or not settings.auto_creatives_v2_enabled):
        raise SystemExit('Apply is restricted to the explicitly configured staging environment')
    async with SessionMaker() as session:
        rows=list(await session.scalars(select(CreativeFlow).where(CreativeFlow.id==args.flow))) if args.flow else list(await session.scalars(select(CreativeFlow)))
        report=[]
        for flow in rows:
            before=await inventory(session,flow)
            if is_autopilot(flow):report.append({**before,'result':'SKIPPED_ALREADY_V2'});continue
            if not args.apply:report.append({**before,'result':'MIGRATION_REVIEW_REQUIRED'});continue
            if not args.flow or not args.campaign:raise SystemExit('Apply requires one explicit --flow and --campaign')
            running=await session.scalar(select(CreativeFlowJob.id).where(CreativeFlowJob.creative_flow_id==flow.id,CreativeFlowJob.status=='RUNNING').limit(1))
            if running:raise SystemExit('A job is running; retry after it finishes')
            from app.services.autopilot_campaigns import own_campaign
            from app.services.autopilot_service import save
            from app.schemas.autopilot import AutopilotInput
            from app.services.autopilot_migration import migration_draft
            campaign=await own_campaign(session,flow.user_id,args.campaign)
            cfg=AutopilotInput.model_validate(await migration_draft(session,flow,campaign.id))
            backup=storage.path('admin-backups/autopilot-v2');backup.mkdir(parents=True,exist_ok=True)
            stamp=utcnow().strftime('%Y%m%dT%H%M%SZ')
            (backup/f'{flow.id}-{stamp}.json').write_text(json.dumps({'settings':flow.settings_json,'status':flow.status,'inventory':before},ensure_ascii=False,indent=2),encoding='utf8')
            flow.status='PAUSED';await save(session,flow.user_id,cfg,flow)
            after=await inventory(session,flow)
            assert before['files']==after['files'] and before['postIds']==after['postIds'] and before['items']==after['items']
            await session.commit();report.append({**after,'result':'MIGRATION_REVIEW_REQUIRED','preservationVerified':True})
        print(json.dumps({'flows':report,'applied':args.apply,'realPublicationsCreated':0},ensure_ascii=False,indent=2))


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--flow',type=uuid.UUID);parser.add_argument('--campaign',type=uuid.UUID)
    parser.add_argument('--apply',action='store_true');asyncio.run(main(parser.parse_args()))
