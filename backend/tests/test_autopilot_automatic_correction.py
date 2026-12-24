"""The autonomous lifecycle repairs a preview without a bulk-action click."""
from copy import deepcopy
from unittest.mock import AsyncMock
import pytest
from sqlalchemy import select,func
from app.db.base import SessionMaker
from app.db.models import StudioOutput,CreativeVariant
from app.db.auto_creative_models import CreativeFlow,FlowItem,CreativeFlowJob
from app.services import auto_creatives as auto,autopilot_actions
from app.services.autopilot_orchestrator import reconcile
from app.services.autopilot_correction import repair_preview
from app.services.autopilot_config import state
from test_autopilot_preview_recheck import uncertain_preview
from test_autopilot_audio_repair import repair_fixture


async def test_reconcile_rechecks_uncertain_preview_without_an_operator_request(auth_client,monkeypatch):
    data=await uncertain_preview(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,data['flow']);item=await session.get(FlowItem,data['item'])
        await reconcile(session,flow,search=False)
        assert item.stage=='CREATING' and item.preview_output_id==data['preview']
        assert item.data_json['automaticRepairs'][0]['status']=='QUEUED'
        monkeypatch.setattr(auto,'qa_output',AsyncMock(return_value={'status':'PASSED','errors':[],'warnings':[]}))
        await auto.advance_item(auto.AtomicSession(session),flow,item)
        assert item.stage=='REVIEW' and item.qa_json['status']=='PASSED'
        assert item.approved_at is None and state(flow).get('calibrationCompleted',0)==0
        assert await session.scalar(select(func.count()).select_from(StudioOutput))==1
        assert await session.scalar(select(func.count()).select_from(CreativeVariant))==1
        assert await session.scalar(select(func.count()).select_from(CreativeFlowJob).where(CreativeFlowJob.stage=='ADVANCE'))==1


@pytest.mark.parametrize('missing',['creative','visual'])
async def test_incomplete_qa_retries_same_file_once_without_operator_or_new_render(auth_client,monkeypatch,missing):
    data=await uncertain_preview(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,data['flow']);item=await session.get(FlowItem,data['item'])
        qa={'status':'WARNINGS','errors':[],'warnings':['Check did not complete'],
            'components':{'technical':{'status':'PASS'},'creative':{'status':'WARN' if missing=='creative' else 'PASS'}},
            'videoAnalysis':None if missing=='creative' else {'decision':'PASS'},
            'visualSignature':None if missing=='visual' else {'version':2,'opening':['0000']*3}}
        item.qa_json=deepcopy(qa)
        await reconcile(session,flow,search=False)
        assert item.stage=='CREATING' and item.preview_output_id==data['preview']
        assert item.data_json['automaticRepairs'][0]['kind']=='qa-incomplete'
        assert item.data_json['previousReview']['warnings']==qa['warnings']
        monkeypatch.setattr(auto,'qa_output',AsyncMock(return_value=deepcopy(qa)))
        await auto.advance_item(auto.AtomicSession(session),flow,item)
        for _ in range(3):assert not await repair_preview(session,flow,item)
        assert item.qa_json==qa and item.stage=='REVIEW' and item.approved_at is None
        assert state(flow).get('calibrationCompleted',0)==0
        assert await session.scalar(select(func.count()).select_from(StudioOutput))==1
        assert await session.scalar(select(func.count()).select_from(CreativeVariant))==1
        assert await session.scalar(select(func.count()).select_from(CreativeFlowJob).where(CreativeFlowJob.stage=='ADVANCE'))==1


async def test_persistent_uncertainty_stops_retrying_and_preserves_warning(auth_client,monkeypatch):
    data=await uncertain_preview(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,data['flow']);item=await session.get(FlowItem,data['item'])
        assert await repair_preview(session,flow,item)
        qa={'status':'WARNINGS','errors':[],'warnings':['Still uncertain'],
            'videoAnalysis':{'overlays':[{'type':'UNKNOWN_OVERLAY'}]}}
        monkeypatch.setattr(auto,'qa_output',AsyncMock(return_value=deepcopy(qa)))
        await auto.advance_item(auto.AtomicSession(session),flow,item)
        for _ in range(3):assert not await repair_preview(session,flow,item)
        assert item.stage=='REVIEW' and item.qa_json==qa and not item.approved_at
        assert len(item.data_json['automaticRepairs'])==1
        assert await session.scalar(select(func.count()).select_from(CreativeFlowJob))==1


async def test_audio_continuity_is_repaired_by_reconciliation_without_a_click(auth_client,monkeypatch):
    data,variant_id,source_id=await repair_fixture(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,data['flow']);item=await session.get(FlowItem,data['item'])
        await reconcile(session,flow,search=False)
        assert item.stage=='CREATING' and item.preview_output_id is None
        assert item.variant_id==variant_id and item.source_id==source_id
        assert item.data_json['plan']['audioPlan']['mode']=='SOURCE_BED'
        assert item.data_json['plan']['version']==2
        assert item.data_json['automaticRepairs'][0]['kind']=='audio-continuity'
        assert item.data_json['publicationCaption']['status']=='OUTDATED'
        assert not item.approved_at and state(flow).get('calibrationCompleted',0)==0
        assert await session.get(StudioOutput,data['preview'])


@pytest.mark.parametrize('guard',['paused','approved','legacy','final','source','technical'])
async def test_protected_states_are_never_changed(auth_client,monkeypatch,guard):
    data=await uncertain_preview(auth_client,monkeypatch)
    operation=AsyncMock();monkeypatch.setattr(autopilot_actions,'retry_preview_review',operation)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,data['flow']);item=await session.get(FlowItem,data['item'])
        if guard=='paused':flow.status='PAUSED'
        elif guard=='approved':
            from app.db.models import utcnow
            item.approved_at=utcnow()
        elif guard=='legacy':item.data_json={**item.data_json,'autopilotLegacy':True}
        elif guard=='final':item.data_json={**item.data_json,'finalReviewRequired':True}
        else:item.qa_json={**item.qa_json,'components':{guard:{'status':'FAIL'}}}
        assert not await repair_preview(session,flow,item)
        operation.assert_not_awaited()
        assert not item.data_json.get('automaticRepairs')


async def test_failed_automatic_repair_keeps_qa_and_is_not_repeated(auth_client,monkeypatch):
    data=await uncertain_preview(auth_client,monkeypatch)
    operation=AsyncMock(side_effect=RuntimeError('untrusted provider details'))
    monkeypatch.setattr(autopilot_actions,'retry_preview_review',operation)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,data['flow']);item=await session.get(FlowItem,data['item'])
        before=deepcopy(item.qa_json)
        assert not await repair_preview(session,flow,item)
        assert not await repair_preview(session,flow,item)
        assert operation.await_count==1 and item.qa_json==before and item.stage=='REVIEW'
        marker=item.data_json['automaticRepairs'][0]
        assert marker['errorCode']=='AUTOMATIC_REPAIR_FAILED'
        assert 'untrusted' not in str(marker)
