"""A file-only autopilot must never substitute an unrelated discovered source."""
from unittest.mock import AsyncMock
from uuid import UUID,uuid4
import pytest
from sqlalchemy import select,func
from app.core.errors import Invalid
from app.db.base import SessionMaker
from app.db.auto_creative_models import CreativeFlow,FlowItem,CreativeSearchRun,VideoSuitabilityAnalysis
from app.db.autopilot_models import AutoCreativeException
from app.services import autopilot_orchestrator as orchestrator,auto_creative_search as search
from app.services.autopilot_config import update_state,state,strategy_hash,configuration
from app.schemas.autopilot import AutopilotInput
from test_autopilot_contract import setup
from test_autopilot_recovery import own_file


def select_files(flow,ids,*,policy='EXPLICIT_SOURCES',channels=None):
    value=configuration(flow).model_dump(mode='json',by_alias=True)
    value['strategy'].update(sourceAssetIds=[str(x) for x in ids],sourcePolicy=policy,
        sourceChannelIds=channels or [],sourceRightsConfirmed=True)
    cfg=AutopilotInput.model_validate(value)
    update_state(flow,configuration=cfg.model_dump(mode='json',by_alias=True),confirmedStrategyHash=strategy_hash(cfg))


async def fixture(client,monkeypatch):
    _,data=await setup(client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,UUID(data['id']));flow.status='ACTIVE'
        selected=await own_file(session,flow,101);other=await own_file(session,flow,102)
        select_files(flow,[selected[0].id]);await session.commit()
        return flow.id,selected,other


@pytest.mark.parametrize('assets,policy,channels,expected',[(True,'EXPLICIT_SOURCES',False,True),
    (False,'EXPLICIT_SOURCES',False,False),(True,'OPEN_LICENSES',False,False),
    (True,'EXPLICIT_SOURCES',True,False)])
async def test_file_only_policy_keeps_open_discovery_and_channel_modes(auth_client,monkeypatch,assets,policy,channels,expected):
    from app.services.autopilot_config import selected_files_only
    fid,selected,_=await fixture(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,fid)
        select_files(flow,[selected[0].id] if assets else [],policy=policy,channels=['UC'+'a'*22] if channels else [])
        assert selected_files_only(flow) is expected


async def test_cache_cannot_substitute_an_old_owned_file(auth_client,monkeypatch):
    fid,selected,_=await fixture(auth_client,monkeypatch)
    calls=[]
    async def check(session,flow,item,*,asset,retry):
        calls.append(asset.id)
        from types import SimpleNamespace
        return SimpleNamespace(status='QUEUED')
    monkeypatch.setattr(search,'request_video_check',check)
    monkeypatch.setattr(search,'current_gate',AsyncMock(return_value=None))
    async with SessionMaker() as session:
        assert await orchestrator.cached_sources(session,await session.get(CreativeFlow,fid),6)==1
        assert calls==[selected[0].id]


async def test_rejected_selected_file_does_not_start_external_discovery(auth_client,monkeypatch):
    from app.services import autopilot_discovery,auto_creatives
    fid,_,_=await fixture(auth_client,monkeypatch)
    monkeypatch.setattr(orchestrator,'cached_sources',AsyncMock(return_value=0))
    monkeypatch.setattr(orchestrator,'creation_need',AsyncMock(return_value=3))
    cached=AsyncMock(return_value=0);monkeypatch.setattr(autopilot_discovery,'continue_ranked',cached)
    queue=AsyncMock();monkeypatch.setattr(auto_creatives,'queue_job',queue)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,fid)
        await orchestrator.reconcile(session,flow)
        cached.assert_not_awaited()
        assert not any(call.args[2]=='DISCOVERY' for call in queue.await_args_list)
        issue=await session.scalar(select(AutoCreativeException).where(AutoCreativeException.error_code=='SELECTED_SOURCES_EXHAUSTED'))
        assert issue and issue.status=='OPEN'


async def test_already_queued_discovery_cannot_buy_queries_for_file_only_mode(auth_client,monkeypatch):
    fid,_,_=await fixture(auth_client,monkeypatch)
    planner=AsyncMock(side_effect=AssertionError('Do not search for other files'))
    monkeypatch.setattr(search.SearchQueryPlanner,'plan',planner)
    async with SessionMaker() as session:
        await search.discover(session,await session.get(CreativeFlow,fid))
        planner.assert_not_awaited()
        assert await session.scalar(select(func.count()).select_from(CreativeSearchRun))==0


async def test_source_check_refuses_unselected_owned_file_before_ai(auth_client,monkeypatch):
    fid,selected,other=await fixture(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,fid)
        bad=FlowItem(creative_flow_id=fid,candidate_id=other[1].id,source_id=other[2].id,dedup_key='other')
        good=FlowItem(creative_flow_id=fid,candidate_id=selected[1].id,source_id=selected[2].id,dedup_key='selected')
        session.add_all([bad,good]);await session.flush()
        with pytest.raises(Invalid) as exc:await search.request_video_check(session,flow,bad,asset=await session.get(type(other[0]),other[0].id))
        assert exc.value.code=='SOURCE_NOT_SELECTED'
        assert await session.scalar(select(func.count()).select_from(VideoSuitabilityAnalysis))==0
        gate=await search.request_video_check(session,flow,good,asset=await session.get(type(selected[0]),selected[0].id))
        assert gate.asset_id==selected[0].id and gate.status=='QUEUED'


@pytest.mark.parametrize('phase',['acquire','analyze'])
async def test_old_queued_check_cannot_acquire_or_analyze_a_different_file(auth_client,monkeypatch,phase):
    from app.services import auto_creative_sources
    fid,_,other=await fixture(auth_client,monkeypatch)
    validator=AsyncMock(side_effect=AssertionError('Do not inspect an unselected file'))
    monkeypatch.setattr(auto_creative_sources,'validate_file',validator)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,fid)
        gate=VideoSuitabilityAnalysis(creative_flow_id=fid,candidate_id=other[1].id,asset_id=other[0].id,
            brief_hash='old-check',brief_json={},result_json={},status='QUEUED' if phase=='acquire' else 'ACQUIRED')
        session.add(gate);await session.flush()
        item=FlowItem(creative_flow_id=fid,candidate_id=other[1].id,source_id=other[2].id,
            stage='CHECKING',dedup_key='old-queued',data_json={'videoGateId':str(gate.id)})
        session.add(item);await session.flush()
        if phase=='acquire':
            with pytest.raises(Invalid) as exc:await search.acquire_for_gate(session,flow,item)
            assert exc.value.code=='SOURCE_NOT_SELECTED'
        else:
            await search.run_video_gate(session,flow,item)
            assert gate.status=='FAILED' and gate.error_code=='SOURCE_NOT_SELECTED'
            assert item.stage=='SKIPPED'
        validator.assert_not_awaited()


async def test_unselected_source_cannot_reach_the_variant_engine(auth_client,monkeypatch):
    from types import SimpleNamespace
    from app.services import auto_creatives
    fid,_,other=await fixture(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,fid)
        with pytest.raises(Invalid):
            await auto_creatives.usable_source(session,flow,SimpleNamespace(source_id=other[2].id,candidate_id=None))
