"""Cached files must enter analysis without an uninitialized import variable."""
from unittest.mock import AsyncMock
import pytest
from app.db.base import SessionMaker
from app.db.auto_creative_models import CreativeFlow,FlowItem,VideoSuitabilityAnalysis
from app.services import auto_creative_search as search
from test_autopilot_retained_source import retained_fixture
from test_creative_search_gate import result


@pytest.mark.parametrize('import_status',['ready','failed'])
async def test_cached_asset_with_existing_import_link_reaches_analysis(auth_client,monkeypatch,import_status):
    fid,iid,_,gid,import_id,aid=await retained_fixture(auth_client,monkeypatch,import_status)
    monkeypatch.setattr('app.services.autopilot_config.is_autopilot',lambda _:True)
    monkeypatch.setattr('app.services.autopilot_source_rights.require_selected_file',AsyncMock())
    monkeypatch.setattr('app.services.studio_render.detect_scenes',AsyncMock(return_value=[{'start':0,'end':16}]))
    monkeypatch.setattr('app.services.subtitles.available',lambda:False)
    recovered=AsyncMock();monkeypatch.setattr('app.services.autopilot_source_availability.provider_recovered',recovered)
    monkeypatch.setattr('app.services.autopilot_discovery.ranking_components',lambda *args,**kwargs:{})
    monkeypatch.setattr(search,'create_when_allowed',AsyncMock())
    analyze=AsyncMock(return_value={**result().model_dump(),'video_analyzed':True,'sampling_complete':True,'frame_count':10})
    monkeypatch.setattr('app.services.video_suitability.VideoSuitabilityAnalyzer.analyze',analyze)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,fid);item=await session.get(FlowItem,iid)
        gate=await session.get(VideoSuitabilityAnalysis,gid)
        gate.status='ACQUIRED';gate.result_json={};await session.commit()
        await search.run_video_gate(session,flow,item)
        assert gate.status=='PASS',gate.error_message
        assert analyze.await_count==1 and recovered.await_count==1
        assert recovered.await_args.args[2].id==import_id
        assert gate.asset_id==aid and gate.import_job_id==import_id
