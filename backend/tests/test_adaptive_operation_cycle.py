"""Operation-scoped Video Gate state, with no external providers or paid models."""
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.db.base import SessionMaker
from app.db.auto_creative_models import CreativeFlow,FlowItem
from app.db.models import CreativeCandidate
from app.services import adaptive_discovery as adaptive,production_operations as operations
from app.services.autopilot_config import state,update_state
from test_resource_control import bounded_flow


async def setup_operation(client,monkeypatch):
    ident=await bounded_flow(client,monkeypatch)
    return ident


@pytest.mark.parametrize('binding',[None,'foreign'])
async def test_old_cycle_cannot_stop_a_new_operation_or_request_checks(auth_client,monkeypatch,binding):
    ident=await setup_operation(auth_client,monkeypatch)
    from app.services import auto_creative_search,autopilot_optimization
    gate=AsyncMock(side_effect=AssertionError('An old cycle must do no work'))
    deficit=AsyncMock(side_effect=AssertionError('Ignore old state before production work'))
    monkeypatch.setattr(auto_creative_search,'current_gate',gate)
    monkeypatch.setattr(auto_creative_search,'request_video_check',gate)
    monkeypatch.setattr(autopilot_optimization,'require_deficit',deficit)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,ident);op,_=await operations.start(s,flow)
        item=FlowItem(creative_flow_id=ident,kind='IDEA',stage='CHECKING',dedup_key='old',data_json={'savedEvidence':'preserved'})
        s.add(item);await s.flush()
        cycle={'id':str(uuid4()),'candidateItems':[] if binding is None else [str(item.id)],'targetPass':1,'maxAnalyses':3}
        if binding:cycle['productionOperationId']=str(uuid4())
        update_state(flow,adaptiveGateCycle=cycle)
        assert await adaptive.advance_cycle(s,flow)==0
        assert op.status=='CREATED' and op.stop_reason is None
        assert state(flow)['adaptiveGateCycle'] is None
        assert item.stage=='CHECKING' and item.data_json['savedEvidence']=='preserved'
    gate.assert_not_awaited();deficit.assert_not_awaited()


@pytest.mark.parametrize('completed',[False,True])
async def test_empty_or_completed_current_cycle_does_not_claim_failed_video_checks(auth_client,monkeypatch,completed):
    ident=await setup_operation(auth_client,monkeypatch)
    from app.services import autopilot_optimization
    deficit=AsyncMock(side_effect=AssertionError('No production work for an empty/completed cycle'))
    monkeypatch.setattr(autopilot_optimization,'require_deficit',deficit)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,ident);op,_=await operations.start(s,flow)
        cycle={'id':str(uuid4()),'candidateItems':[],'targetPass':1,'maxAnalyses':3,'productionOperationId':str(op.id)}
        if completed:cycle.update(completedAt='2026-01-01T00:00:00+00:00',candidateItems=[str(uuid4())])
        update_state(flow,adaptiveGateCycle=cycle)
        assert await adaptive.advance_cycle(s,flow)==0
        assert op.status=='CREATED' and op.stop_reason is None
        assert state(flow)['adaptiveGateCycle'].get('completedAt')
    deficit.assert_not_awaited()


@pytest.mark.parametrize('has_checks',[False,True])
async def test_actual_exhaustion_distinguishes_checked_rejects_from_missing_candidates(auth_client,monkeypatch,has_checks):
    ident=await setup_operation(auth_client,monkeypatch)
    from app.services import auto_creative_search,autopilot_optimization
    monkeypatch.setattr(autopilot_optimization,'require_deficit',AsyncMock())
    monkeypatch.setattr(auto_creative_search,'current_gate',AsyncMock(return_value=SimpleNamespace(status='REJECT')))
    request=AsyncMock(side_effect=AssertionError('Exhausted cycle must not buy another check'))
    monkeypatch.setattr(auto_creative_search,'request_video_check',request)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,ident);op,_=await operations.start(s,flow)
        ids=[]
        if has_checks:
            for n in range(2):
                item=FlowItem(creative_flow_id=ident,kind='IDEA',stage='REJECTED',dedup_key='reject:'+str(n),data_json={})
                s.add(item);await s.flush();ids.append(str(item.id))
        else:ids=[str(uuid4())]
        update_state(flow,adaptiveGateCycle={'id':str(uuid4()),'candidateItems':ids,'targetPass':1,'maxAnalyses':3,'productionOperationId':str(op.id)})
        assert await adaptive.advance_cycle(s,flow)==0
        assert op.status=='NO_PROGRESS'
        assert op.stop_reason==('STOP_VIDEO_GATE_NO_YIELD' if has_checks else 'STOP_NO_ELIGIBLE_CANDIDATES')
        assert state(flow)['adaptiveGateCycle']['checked']==(2 if has_checks else 0)
    request.assert_not_awaited()


async def test_new_cycle_is_bound_to_its_operation_and_stopped_operations_do_not_start_cycles(auth_client,monkeypatch):
    ident=await setup_operation(auth_client,monkeypatch)
    advance=AsyncMock(return_value=1);monkeypatch.setattr(adaptive,'advance_cycle',advance)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,ident);op,_=await operations.start(s,flow)
        run=SimpleNamespace(id=uuid4())
        assert await adaptive.start_cycle(s,flow,run,[],{'video':3})==1
        assert state(flow)['adaptiveGateCycle']['productionOperationId']==str(op.id)
        op.status='NO_PROGRESS'
        assert await adaptive.start_cycle(s,flow,SimpleNamespace(id=uuid4()),[],{'video':3})==0
        assert state(flow)['adaptiveGateCycle']['id']==str(run.id)
    assert advance.await_count==1


async def test_candidate_processing_preserves_a_stop_from_gate_callback(auth_client,monkeypatch):
    ident=await setup_operation(auth_client,monkeypatch)
    from app.services import resource_discovery,discovery_local_filter,auto_creative_search,autopilot_discovery
    from app.schemas.creative_search import CandidateSemanticAnalysis
    from app.services.creative_search import brief_for
    result=CandidateSemanticAnalysis(**{key:90 for key in ['topic_match_score','format_match_score','emotion_match_score','visual_match_score','short_form_fit_score','overall_relevance_score']},reasons=['Nature fixture'])
    monkeypatch.setattr(discovery_local_filter,'filter_and_rank',lambda candidates,brief:(candidates,[]))
    monkeypatch.setattr(auto_creative_search,'current_gate',AsyncMock(return_value=None))
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,ident);op,_=await operations.start(s,flow)
        candidate=CreativeCandidate(user_id=flow.user_id,provider='youtube',provider_reference_id='nature',url='https://example.invalid/nature',title='Nature',metadata_json={})
        s.add(candidate);await s.flush()
        item=FlowItem(creative_flow_id=ident,kind='IDEA',candidate_id=candidate.id,dedup_key='nature',data_json={})
        s.add(item);await s.flush()
        monkeypatch.setattr(autopilot_discovery,'rank_batch',AsyncMock(return_value={str(candidate.id):result}))
        async def stop_callback(*args):
            assert op.status=='ANALYZING'
            await operations.stop_and_report(s,flow,op,'NO_PROGRESS','STOP_VIDEO_GATE_NO_YIELD')
            return 0
        monkeypatch.setattr(adaptive,'start_cycle',stop_callback)
        await resource_discovery.process_candidates(s,flow,op,[(item,candidate)],brief_for(flow),from_reserve=True)
        await s.refresh(op)
        assert op.status=='NO_PROGRESS' and op.stop_reason=='STOP_VIDEO_GATE_NO_YIELD'
        from app.db.auto_creative_models import CreativeSearchRun
        run=await s.scalar(select(CreativeSearchRun).where(CreativeSearchRun.creative_flow_id==ident))
        assert run.result_json['videoRequested']==0


async def test_foreign_completed_cycle_cannot_stop_an_operation_with_one_new_preview(auth_client,monkeypatch):
    ident=await setup_operation(auth_client,monkeypatch)
    from test_autopilot_preview_mode import add_preview
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,ident);op,_=await operations.start(s,flow)
        await add_preview(s,flow,1)
        update_state(flow,adaptiveGateCycle={'id':str(uuid4()),'productionOperationId':str(uuid4()),'completedAt':'2026-01-01T00:00:00+00:00'})
        assert not await operations.complete_if_ready(s,flow,op)
        assert op.status=='CREATED' and op.stop_reason is None

