"""An inaccessible provider must not buy new pools; known files still advance."""
from datetime import timedelta
from uuid import UUID,uuid4
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from sqlalchemy import select,func
from app.db.base import SessionMaker
from app.db.models import CreativeCandidate,ImportJob,ImportStatus,utcnow,Post
from app.db.auto_creative_models import CreativeFlow,CreativeSearchRun,CreativeFlowJob
from app.services.autopilot_config import state,update_state
from app.services import autopilot_source_availability as availability
from test_autopilot_preview_mode import setup_preview
from test_autopilot_recovery import own_file


async def blocked_preview(client,monkeypatch):
    _,data=await setup_preview(client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,UUID(data['id']));flow.status='ACTIVE'
        await availability.provider_challenged(s,flow)
        update_state(flow,youtubeDownloadUnavailableUntil=(utcnow()-timedelta(minutes=1)).isoformat())
        await s.commit()
    return UUID(data['id'])


async def test_expired_cooldown_does_not_buy_another_search_or_ranking(auth_client,monkeypatch):
    from app.services import creative_search,auto_creative_search
    fid=await blocked_preview(auth_client,monkeypatch)
    model=AsyncMock(side_effect=AssertionError('No paid calls while files are inaccessible'))
    monkeypatch.setattr(creative_search,'ask_model',model)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,fid)
        await auto_creative_search.discover(s,flow)
        assert flow.status=='ACTIVE'
        assert not await s.scalar(select(func.count()).select_from(CreativeSearchRun))
        assert not await s.scalar(select(func.count()).select_from(CreativeFlowJob))
        assert not await s.scalar(select(func.count()).select_from(Post))
    model.assert_not_awaited()


async def test_reconcile_does_not_queue_discovery_after_download_cooldown_expires(auth_client,monkeypatch):
    from app.services import autopilot_orchestrator as orchestrator
    fid=await blocked_preview(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,fid)
        await orchestrator.reconcile(s,flow)
        assert flow.status=='ACTIVE'
        assert not await s.scalar(select(func.count()).select_from(CreativeFlowJob).where(CreativeFlowJob.stage=='DISCOVERY'))
        assert 'Новый поиск остановлен' in state(flow)['events'][-1]['message']


async def test_available_sources_are_checked_before_discovery_is_held(auth_client,monkeypatch):
    from app.services import autopilot_orchestrator as orchestrator
    fid=await blocked_preview(auth_client,monkeypatch)
    cached=AsyncMock(return_value=1);monkeypatch.setattr(orchestrator,'cached_sources',cached)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,fid)
        await orchestrator.reconcile(s,flow)
        cached.assert_awaited_once()
        assert flow.status=='ACTIVE'
        assert 'Получены доступные исходники' in state(flow)['events'][-1]['message']


async def test_fresh_success_resolves_hold_and_other_flows_remain_available(auth_client,monkeypatch):
    fid=await blocked_preview(auth_client,monkeypatch)
    _,other=await setup_preview(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,fid);another=await s.get(CreativeFlow,UUID(other['id']))
        assert await availability.discovery_blocked(s,flow)
        assert not await availability.discovery_blocked(s,another)
        asset,_,_=await own_file(s,flow)
        imported=ImportJob(user_id=flow.user_id,source_type='external_provider',provider='youtube',
            source_url='https://www.youtube.com/watch?v=abcdefghijk',status=ImportStatus.ready,
            media_asset_id=asset.id,finished_at=utcnow())
        s.add(imported);await s.flush()
        await availability.provider_recovered(s,flow,imported)
        assert not await availability.discovery_blocked(s,flow)


@pytest.mark.parametrize('topic,format_score,overall,expected',[(10,90,90,False),(90,10,90,False),(90,90,10,False),(70,70,70,True)])
def test_popularity_or_overall_score_cannot_rescue_wrong_topic_or_format(topic,format_score,overall,expected):
    from app.services.autopilot_discovery import semantic_passes
    analysis=SimpleNamespace(topic_match_score=topic,format_match_score=format_score,overall_relevance_score=overall)
    assert semantic_passes(analysis,70) is expected


@pytest.mark.parametrize('category,title,types,accepted',[
    ('17','Raphinha scores a penalty',['GAMEPLAY'],False),
    ('17','FIFA penalty gameplay',['GAMEPLAY'],True),
    ('20','Penalty simulation',['GAMEPLAY'],True),
    (None,'Penalty shootout',['GAMEPLAY'],True),
    ('17','Raphinha scores a penalty',['SPORTS_ACTION'],True)])
def test_known_sports_metadata_is_filtered_before_paid_ranking(category,title,types,accepted):
    from app.schemas.creative_search import SearchBrief
    from app.services.discovery_local_filter import filter_and_rank
    candidate=CreativeCandidate(id=uuid4(),provider='youtube',provider_reference_id='abcdefghijk',
        url='https://www.youtube.com/watch?v=abcdefghijk',title=title,duration_seconds=30,
        metadata_json={'category':category})
    brief=SearchBrief(topic_description='Penalty simulator',desired_content_types=types)
    rows,rejected=filter_and_rank([(SimpleNamespace(data_json={}),candidate)],brief)
    assert bool(rows) is accepted
    if not accepted:assert 'игровой процесс' in rejected[0][1]
