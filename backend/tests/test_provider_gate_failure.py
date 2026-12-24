"""A real cached file keeps its identity when the provider fails its analysis."""
from unittest.mock import AsyncMock
from app.db.base import SessionMaker
from app.db.auto_creative_models import CreativeFlow,FlowItem,VideoSuitabilityAnalysis
from app.services import auto_creative_search as search
from app.services.creative_understanding import SemanticAnalysisError
from test_autopilot_retained_source import retained_fixture


async def test_gate_records_typed_provider_failure_without_replacing_cached_source(auth_client,monkeypatch):
    fid,iid,_,gid,imported,asset=await retained_fixture(auth_client,monkeypatch,'ready')
    error=SemanticAnalysisError('ИИ-сервис сейчас недоступен')
    error.code='AI_SERVICE_UNAVAILABLE';error.http_status=503;error.retry_after_seconds=137
    monkeypatch.setattr('app.services.studio_render.detect_scenes',AsyncMock(return_value=[{'start':0,'end':16}]))
    monkeypatch.setattr('app.services.subtitles.available',lambda:False)
    monkeypatch.setattr('app.services.video_suitability.VideoSuitabilityAnalyzer.analyze',AsyncMock(side_effect=error))
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,fid);item=await session.get(FlowItem,iid)
        gate=await session.get(VideoSuitabilityAnalysis,gid)
        gate.status='ACQUIRED';gate.result_json={};await session.commit()
        await search.run_video_gate(session,flow,item)
        assert gate.status=='FAILED' and gate.error_code=='AI_SERVICE_UNAVAILABLE'
        assert gate.result_json['providerFailure']=={'code':'AI_SERVICE_UNAVAILABLE','httpStatus':503,'retryAfterSeconds':137}
        assert gate.asset_id==asset and gate.import_job_id==imported and item.approved_at is None
