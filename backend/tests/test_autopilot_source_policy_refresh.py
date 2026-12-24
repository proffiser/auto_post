"""Policy upgrades must resume file checks without leaving obsolete operator chores."""
from uuid import UUID
import pytest
from sqlalchemy import select
from app.db.base import SessionMaker
from app.db.auto_creative_models import CreativeFlow,FlowItem,VideoSuitabilityAnalysis,CreativeFlowJob
from app.services.autopilot_exceptions import report,list_open
from app.services.autopilot_source_recovery import refresh_changed_policy,retire
from app.services.creative_search import brief_for,brief_hash
from app.services.autopilot_views import overview
from test_autopilot_contract import setup
from test_autopilot_recovery import own_file


@pytest.mark.parametrize('stage,status',[('NEEDS_ATTENTION','FAILED'),('CHECKING','QUEUED')])
async def test_old_policy_failure_reenters_file_gate_and_clears_obsolete_item_error(auth_client,monkeypatch,stage,status):
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,UUID(data['id']));flow.status='ACTIVE'
        asset,candidate,source=await own_file(session,flow)
        old=VideoSuitabilityAnalysis(creative_flow_id=flow.id,candidate_id=candidate.id,asset_id=asset.id,
            brief_hash='previous-policy',brief_json={},status=status,error_code='YOUTUBE_DOWNLOAD_FAILED' if status=='FAILED' else None)
        session.add(old);await session.flush()
        item=FlowItem(creative_flow_id=flow.id,candidate_id=candidate.id,source_id=source.id,kind='IDEA',
            stage=stage,dedup_key='old-policy',error_message='Previous source failure',data_json={'videoGateId':str(old.id)})
        session.add(item);await session.flush()
        await report(session,flow,'ITEM_CREATION_FAILED',item.error_message,item=item,category='EDITING')
        assert await refresh_changed_policy(session,flow,item)
        assert item.stage=='CHECKING' and item.error_message is None
        current=await session.scalar(select(VideoSuitabilityAnalysis).where(VideoSuitabilityAnalysis.creative_flow_id==flow.id,
            VideoSuitabilityAnalysis.brief_hash==brief_hash(brief_for(flow))))
        assert current.asset_id==asset.id and current.status=='QUEUED' and current.id!=old.id
        assert old.status=='FAILED' and not await list_open(session,flow)
        if status=='QUEUED':
            assert old.error_code=='VIDEO_GATE_POLICY_SUPERSEDED' and old.finished_at
        else:assert old.error_code=='YOUTUBE_DOWNLOAD_FAILED'
        assert await session.scalar(select(CreativeFlowJob.id).where(CreativeFlowJob.entity_id==item.id,
            CreativeFlowJob.stage=='VIDEO_ACQUISITION'))


async def test_retired_candidate_does_not_hide_actual_account_issue(auth_client,monkeypatch):
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,UUID(data['id']))
        item=FlowItem(creative_flow_id=flow.id,kind='IDEA',stage='SKIPPED',dedup_key='retired')
        session.add(item);await session.flush()
        await report(session,flow,'ITEM_CREATION_FAILED','Old candidate',item=item)
        await report(session,flow,'ACCOUNT_NOT_READY','Session unavailable',category='PUBLICATION',severity='BLOCKING')
        assert await refresh_changed_policy(session,flow,item)
        assert [e.error_code for e in await list_open(session,flow)]==['ACCOUNT_NOT_READY']
        item.stage='CHECKING'
        await retire(session,flow,item,'CANDIDATE_REJECTED','Too short')
        assert item.stage=='SKIPPED'
        assert [e.error_code for e in await list_open(session,flow)]==['ACCOUNT_NOT_READY']


async def test_suitable_count_requires_current_complete_gate_and_active_candidate(auth_client,monkeypatch):
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,UUID(data['id']))
        asset,candidate,source=await own_file(session,flow)
        item=FlowItem(creative_flow_id=flow.id,candidate_id=candidate.id,kind='IDEA',stage='IDEAS',
            dedup_key='counter',data_json={'videoDecision':'PASS'})
        old=VideoSuitabilityAnalysis(creative_flow_id=flow.id,candidate_id=candidate.id,asset_id=asset.id,
            brief_hash='old',brief_json={},status='PASS',result_json={'video_analyzed':True,'sampling_complete':True,'checksum':'fixture'})
        session.add_all([item,old]);await session.flush()
        assert (await overview(session,flow))['metrics']['suitable']==0
        current=VideoSuitabilityAnalysis(creative_flow_id=flow.id,candidate_id=candidate.id,asset_id=asset.id,
            brief_hash=brief_hash(brief_for(flow)),brief_json={},status='PASS',result_json={})
        session.add(current);await session.flush()
        assert (await overview(session,flow))['metrics']['suitable']==0
        current.result_json={'video_analyzed':True,'sampling_complete':True,'checksum':'fixture'};await session.flush()
        assert (await overview(session,flow))['metrics']['suitable']==1
        item.stage='SKIPPED';await session.flush()
        assert (await overview(session,flow))['metrics']['suitable']==0
