"""Retry reaches the real Studio idempotency check; no model/network/render."""
from uuid import UUID
from unittest.mock import AsyncMock
import pytest
from sqlalchemy import select,func
from app.db.base import SessionMaker
from app.db.models import MediaAsset,StudioMediaJob,StudioProject,StudioAssetType,StudioAssetStatus,utcnow
from app.db.auto_creative_models import CreativeFlow,FlowSource,FlowItem,DownloadSourceJob,CreativeFlowJob
from app.api.routes import studio
from app.services import auto_creatives as service
from test_auto_creative_sources import seed,start


@pytest.mark.parametrize('failed_before_analysis',[False,True])
async def test_retry_queue_creates_new_analysis_and_reuses_same_revision(auth_client,monkeypatch,failed_before_analysis):
    monkeypatch.setattr(studio,'enqueue',AsyncMock())
    fid,cid,iid,owner=await seed(auth_client,'OWNED')
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,fid);item=await s.get(FlowItem,iid)
        asset=MediaAsset(user_id=owner,type=StudioAssetType.video,status=StudioAssetStatus.ready,source_path='test/owned.mp4',filename='owned.mp4',
            mime_type='video/mp4',size_bytes=100,duration_ms=32000,metadata_json={})
        s.add(asset);await s.flush()
        source=FlowSource(creative_flow_id=fid,asset_id=asset.id,candidate_id=cid,origin='DISCOVERED_VIDEO',
            usage_mode='DIRECT_SOURCE',usage_type='OWNED',rights_confirmed=True,rights_status='OWNED',
            rights_confirmed_by=owner,rights_confirmed_at=utcnow(),metadata_json={'candidateId':str(cid)})
        s.add(source);await s.flush();source_id=source.id;item.source_id=source.id
        item.stage='SELECTED';await s.commit()
        await service.plan_item(s,flow,item)
        first_id=item.analysis_job_id;first=await s.get(StudioMediaJob,first_id)
        assert first.payload_json['idempotencyKey']=='flow-plan:'+str(iid)
        first.status='failed';first.error_message='Original planner failure';item.stage='NEEDS_ATTENTION';item.error_message=first.error_message
        op=DownloadSourceJob(creative_flow_id=fid,candidate_id=cid,item_id=iid,provider='youtube',source_url='https://youtu.be/abcdefghijk',status='COMPLETED',source_id=source.id,attempt=1)
        s.add(op)
        if failed_before_analysis:
            # Reproduce the observed dispatch failure: retry revision changed,
            # then the old legacy key collided before a new analysis existed.
            item.analysis_job_id=None;item.data_json={**item.data_json,'revision':1}
            item.error_message='Ключ запроса уже использован для других параметров'
        await s.commit()
    one=await start(auth_client,fid,cid,retry=True);assert one.status_code==202,one.text
    two=await start(auth_client,fid,cid,retry=True);assert two.status_code==202,two.text
    async with SessionMaker() as s:
        jobs=list(await s.scalars(select(CreativeFlowJob).where(CreativeFlowJob.stage=='VARIANT_PLANNING')))
        assert len(jobs)==1;queue_id=jobs[0].id
    # Execute the real queued worker, not a mock of plan_item/start_creative.
    await service.run_job(str(queue_id))
    async with SessionMaker() as s:
        item=await s.get(FlowItem,iid);job=await s.get(CreativeFlowJob,queue_id)
        assert job.status=='SUCCEEDED',job.error_message
        assert item.stage=='CREATING' and item.analysis_job_id and item.analysis_job_id!=first_id
        new_id=item.analysis_job_id;current=await s.get(StudioMediaJob,new_id)
        revision=2 if failed_before_analysis else 1
        assert current.payload_json['planningRevision']==revision
        assert current.payload_json['idempotencyKey']==f'flow-plan:{iid}:revision:{revision}'
        assert (await s.get(StudioMediaJob,first_id)).status=='failed'
        assert item.source_id==source_id
        assert await s.scalar(select(func.count()).select_from(StudioMediaJob).where(StudioMediaJob.kind=='creative_analysis'))==2
        # Redelivery in this same attempt must reuse the newly created job.
        item.analysis_job_id=None;await s.commit()
        await service.plan_item(s,await s.get(CreativeFlow,fid),item)
        assert item.analysis_job_id==new_id
        assert await s.scalar(select(func.count()).select_from(StudioMediaJob).where(StudioMediaJob.kind=='creative_analysis'))==2
