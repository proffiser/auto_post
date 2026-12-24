from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from app.db.base import SessionMaker
from app.db.models import StudioOutput,StudioMediaJob
from app.db.auto_creative_models import CreativeFlow,FlowItem
from app.services import autopilot_qa,auto_creative_search,autopilot_visual_qa,creative_audio,ai_cache
from app.services.video_suitability import VideoSuitabilityAnalyzer
from test_autopilot_actions import reviewed_fixture

PENDING='Восстановлено локально. Итоговый ролик требует проверки перед публикацией.'


@pytest.mark.parametrize('issue',[None,'source','audio','creative','other_warning'])
async def test_real_final_qa_can_complete_local_planning_review_but_never_clear_a_concrete_warning(auth_client,monkeypatch,issue):
    data=await reviewed_fixture(auth_client,monkeypatch)
    monkeypatch.setattr(autopilot_qa.ff,'probe',AsyncMock(return_value=SimpleNamespace(
        has_video=True,has_audio=True,width=540,height=960,duration=28)))
    monkeypatch.setattr(autopilot_qa.ff,'run',AsyncMock(return_value=''))
    monkeypatch.setattr(autopilot_visual_qa,'signature',AsyncMock(return_value={
        'version':2,'opening':['0000']*3,'tail':['0000']*3,'tailPixels':['a','b','c']}))
    monkeypatch.setattr(auto_creative_search,'require_gate',AsyncMock(return_value=SimpleNamespace(
        status='WARN' if issue=='source' else 'PASS',result_json={'warning_reasons':['Логотип требует просмотра']})))
    monkeypatch.setattr(creative_audio,'check_rendered_audio',AsyncMock(return_value={
        'status':'WARN' if issue=='audio' else 'PASS','reason':'Неуверенное соответствие звука' if issue=='audio' else None}))
    monkeypatch.setattr(ai_cache,'file_checksum',AsyncMock(return_value='f'*64))
    monkeypatch.setattr(ai_cache.AnalysisCache,'get',AsyncMock(return_value=None))
    monkeypatch.setattr(ai_cache.AnalysisCache,'put',AsyncMock())
    analyze=AsyncMock(return_value={'decision':'WARN' if issue=='creative' else 'PASS',
        'reasons':['Нужно проверить развязку'] if issue=='creative' else [],'warning_reasons':['Нужно проверить развязку']})
    monkeypatch.setattr(VideoSuitabilityAnalyzer,'analyze',analyze)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,data['flow']);item=await session.get(FlowItem,data['item'])
        output=await session.get(StudioOutput,data['preview']);job=await session.get(StudioMediaJob,data['job'])
        plan=deepcopy(job.result_json['plans'][0])
        plan['creationWarnings']=[PENDING]+(['Встроенный текст требует просмотра'] if issue=='other_warning' else [])
        job.result_json={**job.result_json,'plans':[plan]}
        output.metadata_json={**output.metadata_json,'creative':deepcopy(plan)}
        item.data_json={**item.data_json,'plan':deepcopy(plan)}
        result=await autopilot_qa.check(session,flow,item,output)
        analyze.assert_awaited_once()
        assert item.approved_at is None  # Checking still does not fabricate an approval.
        if issue is None:
            assert result['status']=='PASSED' and PENDING not in result['warnings']
        else:
            assert result['status']=='WARNINGS' and result['warnings']
            if issue!='other_warning':assert PENDING in result['warnings']
            else:assert 'Встроенный текст требует просмотра' in result['warnings']
