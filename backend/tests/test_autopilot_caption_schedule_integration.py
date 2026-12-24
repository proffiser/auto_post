"""One reconciliation path: final caption job -> calendar -> existing Scheduler.

Accounts, approval and final media are fixtures; only the external caption
model is substituted. No social-network request or live approval is made.
"""
import json
from uuid import UUID
from sqlalchemy import select,func
from app.db.base import SessionMaker
from app.db.models import Post
from app.db.auto_creative_models import CreativeFlow,CreativeFlowJob,FlowItem
from app.db.autopilot_models import AutoCreativePlacement
from app.services.autopilot_config import state,update_state
from app.services.autopilot_orchestrator import reconcile
from app.services import auto_creatives,creative_search
from test_autopilot_publishing import publication_fixture


async def test_reconciliation_generates_final_caption_then_schedules_once_without_manual_stage_calls(auth_client,monkeypatch):
    data=await publication_fixture(auth_client,monkeypatch)
    calls=[]
    async def model(cls,name,content,instructions,**kwargs):
        assert name=='autopilot_final_caption'
        payload=json.loads(content[0]['text'])
        assert payload['selected_scenes'] and 'Old source caption' not in content[0]['text']
        value=cls(caption='Спокойные пейзажи и мягкий свет.',evidence_scene_ids=[payload['selected_scenes'][0]['scene_id']])
        kwargs['validate'](value);calls.append(payload);return value
    monkeypatch.setattr(creative_search,'ask_model',model)
    async with SessionMaker() as session:
        await session.delete(await session.get(AutoCreativePlacement,data['placement']))
        flow=await session.get(CreativeFlow,data['flow']);item=await session.get(FlowItem,data['item'])
        cfg=state(flow)['configuration']
        update_state(flow,configuration={**cfg,'publishing':{**cfg['publishing'],'autoDescription':True,'caption':''}})
        item.data_json={**item.data_json,'publicationCaption':{'status':'OUTDATED','caption':'Old source caption'}}
        await reconcile(session,flow,search=False);await session.commit()
        assert await session.scalar(select(func.count()).select_from(Post))==0
        jobs=list(await session.scalars(select(CreativeFlowJob).where(CreativeFlowJob.creative_flow_id==flow.id,
            CreativeFlowJob.stage=='FINAL_CAPTION',CreativeFlowJob.status=='QUEUED')))
        assert len(jobs)==1;ident=jobs[0].id
    # Execute the ordinary job consumer, as the existing queue does.
    await auto_creatives.run_job(str(ident))
    async with SessionMaker() as session:
        job=await session.get(CreativeFlowJob,ident);assert job.status=='SUCCEEDED',job.error_message
        flow=await session.get(CreativeFlow,data['flow']);item=await session.get(FlowItem,data['item'])
        assert item.data_json['publicationCaption']['status']=='READY' and len(calls)==1
        await reconcile(session,flow,search=False);await session.commit()
        posts=list(await session.scalars(select(Post)));assert len(posts)==1
        assert posts[0].account_id==data['account'] and posts[0].caption=='Спокойные пейзажи и мягкий свет.'
        placement=await session.scalar(select(AutoCreativePlacement).where(AutoCreativePlacement.post_id==posts[0].id))
        assert placement.status=='SCHEDULED' and placement.item_id==item.id
        await reconcile(session,flow,search=False);await session.commit()
        assert await session.scalar(select(func.count()).select_from(Post))==1 and len(calls)==1
