"""The exception action must restart the existing download operation, not just its PASS gate."""
from uuid import UUID
from sqlalchemy import select
from app.core.config import settings
from app.db.base import SessionMaker
from app.db.auto_creative_models import CreativeFlow,FlowItem,DownloadSourceJob,VideoSuitabilityAnalysis,CreativeFlowJob
from app.services.creative_search import brief_for,brief_hash
from test_autopilot_contract import setup
from test_autopilot_recovery import own_file


async def test_auto_fix_restarts_failed_operation_when_video_gate_already_passed(auth_client,monkeypatch):
    _,data=await setup(auth_client,monkeypatch)
    monkeypatch.setattr(settings,'creative_text_api_key','fixture-only')
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,UUID(data['id']));flow.status='ACTIVE'
        asset,candidate,source=await own_file(session,flow)
        item=FlowItem(creative_flow_id=flow.id,candidate_id=candidate.id,source_id=source.id,kind='IDEA',
            stage='SKIPPED',dedup_key='retained-source-retry')
        session.add(item);await session.flush();brief=brief_for(flow)
        gate=VideoSuitabilityAnalysis(creative_flow_id=flow.id,candidate_id=candidate.id,asset_id=asset.id,
            brief_hash=brief_hash(brief),brief_json=brief.model_dump(),status='PASS',
            result_json={'checksum':'fixture','video_analyzed':True,'sampling_complete':True})
        operation=DownloadSourceJob(creative_flow_id=flow.id,candidate_id=candidate.id,item_id=item.id,
            provider=candidate.provider,source_url=candidate.url,status='FAILED',error_code='YOUTUBE_DOWNLOAD_FAILED')
        session.add_all([gate,operation]);await session.flush()
        item.data_json={'videoGateId':str(gate.id),'operationId':str(operation.id)}
        await session.commit();iid,oid=item.id,operation.id
    response=await auth_client.post('/auto-creatives/items/bulk-action',json={'itemIds':[str(iid)],'action':'auto-fix'})
    assert response.status_code==200 and response.json()['items'][0]['ok'],response.text
    async with SessionMaker() as session:
        item=await session.get(FlowItem,iid);op=await session.get(DownloadSourceJob,oid)
        assert item.stage=='DOWNLOADING' and op.status=='QUEUED' and op.error_code is None
        jobs=list(await session.scalars(select(CreativeFlowJob).where(CreativeFlowJob.entity_id==iid,
            CreativeFlowJob.stage=='SOURCE_DOWNLOAD',CreativeFlowJob.status=='QUEUED')))
        assert len(jobs)==1,'The same existing operation must reach the shared download queue'
