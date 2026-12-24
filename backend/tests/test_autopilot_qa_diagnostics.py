"""An incomplete output check stays WARN and retains safe diagnosis for repair."""
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from app.db.base import SessionMaker
from app.db.models import StudioOutput
from app.db.auto_creative_models import CreativeFlow,FlowItem
from app.services import autopilot_qa,auto_creative_search,autopilot_visual_qa,creative_audio,ai_cache
from app.services.creative_understanding import SemanticAnalysisError
from app.services.video_suitability import VideoSuitabilityAnalyzer
from test_autopilot_actions import reviewed_fixture


@pytest.mark.parametrize('kind',['provider','validation'])
async def test_failed_check_preserves_warning_and_safe_diagnostic(auth_client,monkeypatch,kind):
    data=await reviewed_fixture(auth_client,monkeypatch)
    error=SemanticAnalysisError('private-provider-response')
    if kind=='provider':
        error.code='AI_SERVICE_UNAVAILABLE';error.http_status=503;error.retry_after_seconds=137
    else:error.validation_failure='Controlled contradiction between observed evidence and summary'
    monkeypatch.setattr(autopilot_qa.ff,'probe',AsyncMock(return_value=SimpleNamespace(
        has_video=True,has_audio=True,width=540,height=960,duration=28)))
    monkeypatch.setattr(autopilot_qa.ff,'run',AsyncMock(return_value=''))
    monkeypatch.setattr(autopilot_visual_qa,'signature',AsyncMock(return_value={
        'version':2,'opening':['0000']*3,'tail':['0000']*3,'tailPixels':['a','b','c']}))
    monkeypatch.setattr(auto_creative_search,'require_gate',AsyncMock(return_value=SimpleNamespace(status='PASS',result_json={})))
    monkeypatch.setattr(creative_audio,'check_rendered_audio',AsyncMock(return_value={'status':'PASS','reason':None}))
    monkeypatch.setattr(ai_cache,'file_checksum',AsyncMock(return_value='f'*64))
    monkeypatch.setattr(ai_cache.AnalysisCache,'get',AsyncMock(return_value=None))
    monkeypatch.setattr(VideoSuitabilityAnalyzer,'analyze',AsyncMock(side_effect=error))
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,data['flow']);item=await session.get(FlowItem,data['item'])
        output=await session.get(StudioOutput,data['preview'])
        result=await autopilot_qa.check(session,flow,item,output)
        assert result['status']=='WARNINGS' and result['videoAnalysis'] is None
        assert 'private-provider-response' not in str(result)
        assert item.approved_at is None
        creative=result['components']['creative'];assert creative['status']=='WARN'
        if kind=='provider':
            assert creative['errorCode']=='AI_SERVICE_UNAVAILABLE'
            assert creative['providerFailure']=={'code':'AI_SERVICE_UNAVAILABLE','httpStatus':503,'retryAfterSeconds':137}
        else:
            assert creative['errorCode']=='QA_CHECK_INCOMPLETE'
            assert creative['validationFailure']==error.validation_failure
