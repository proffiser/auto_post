from uuid import UUID,uuid4
from types import SimpleNamespace
import pytest
from sqlalchemy import select
from app.db.base import SessionMaker
from app.db.models import StudioMediaJob
from app.db.auto_creative_models import CreativeFlow,FlowItem
from app.services.autopilot_config import update_state,state
from app.services.autopilot_exceptions import report,list_open
from app.services.autopilot_source_recovery import retire_unusable_montage
from app.services.autopilot_orchestrator import job_failed
from test_autopilot_contract import setup
from test_autopilot_recovery import own_file


async def failed_source(session,flow,*,selected=False):
    asset,candidate,source=await own_file(session,flow)
    source.metadata_json={'autopilotSelectedAsset':selected}
    diagnostic={'reason':'NO_COMPLETE_WINDOW','contentType':'LIFESTYLE_AESTHETIC',
                'candidateCount':0,'minimumSeconds':15,'maximumSeconds':30,'timelineRejections':{}}
    job=StudioMediaJob(user_id=flow.user_id,asset_id=asset.id,kind='creative_analysis',status='failed',
        result_json={'montageDiagnostics':diagnostic},error_message='No complete window')
    session.add(job);await session.flush()
    item=FlowItem(creative_flow_id=flow.id,kind='IDEA',stage='NEEDS_ATTENTION',dedup_key=str(uuid4()),
                  candidate_id=candidate.id,source_id=source.id,analysis_job_id=job.id)
    session.add(item);await session.flush()
    return item,job,source


@pytest.mark.parametrize('stage',['ADVANCE','VARIANT_PLANNING'])
async def test_primary_planner_failure_retains_source_and_blocks_paid_discovery_when_cache_missing(auth_client,monkeypatch,stage):
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,UUID(data['id']));item,job,source=await failed_source(session,flow)
        await report(session,flow,'PLANNING_FAILED','Old attempt',item=item,category='EDITING')
        await report(session,flow,'ACCOUNT_NOT_READY','Session unavailable',category='PUBLICATION')
        await job_failed(session,flow,SimpleNamespace(stage=stage,error_code='PLANNING_FAILED'),item,job.error_message)
        assert item.stage=='NEEDS_ATTENTION' and not item.approved_at
        assert item.data_json['primaryPlannerFailed'] and item.data_json['recoveryUnavailable']
        assert state(flow)['montageRecoveryHold']
        from app.services.autopilot_orchestrator import job_allowed
        assert not job_allowed(flow,'DISCOVERY')
        assert {e.error_code for e in await list_open(session,flow)}=={'ACCOUNT_NOT_READY','CACHE_RECOVERY_UNAVAILABLE'}
        assert source.rights_confirmed and job.status=='failed'
        before=len(state(flow).get('events',[]))
        assert await retire_unusable_montage(session,flow,item)
        assert len(state(flow).get('events',[]))==before


async def test_explicit_file_keeps_actionable_warning_and_changed_duration_can_retry(auth_client,monkeypatch):
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,UUID(data['id']));item,job,_=await failed_source(session,flow,selected=True)
        assert await retire_unusable_montage(session,flow,item)
        assert item.stage=='NEEDS_ATTENTION'
        assert [e.error_code for e in await list_open(session,flow)]==['CACHE_RECOVERY_UNAVAILABLE']
        cfg=state(flow)['configuration'];update_state(flow,configuration={**cfg,'maxSeconds':60})
        assert not await retire_unusable_montage(session,flow,item)
        assert item.data_json['autopilotPlanningAttempts']==0 and item.data_json['autopilotPlanningRetryPending']
        assert [e.error_code for e in await list_open(session,flow)]==['CACHE_RECOVERY_UNAVAILABLE']


@pytest.mark.parametrize('damage',['other_owner','other_source','provider_failure','malformed'])
async def test_unrelated_or_undiagnosed_failure_is_not_silently_discarded(auth_client,monkeypatch,damage):
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,UUID(data['id']));item,job,_=await failed_source(session,flow)
        if damage=='other_owner':job.user_id=uuid4()
        elif damage=='other_source':job.asset_id=None
        elif damage=='provider_failure':job.result_json={};job.error_message='AI service unavailable'
        else:job.result_json={'montageDiagnostics':{'reason':'NO_COMPLETE_WINDOW','candidateCount':True}}
        assert not await retire_unusable_montage(session,flow,item)
        assert item.stage=='NEEDS_ATTENTION'


async def test_explicit_decision_releases_only_resolved_source_hold(auth_client,monkeypatch):
    from app.services.cache_recovery import finish_review
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,UUID(data['id']))
        one=FlowItem(creative_flow_id=flow.id,kind='IDEA',stage='NEEDS_ATTENTION',dedup_key='one',data_json={'primaryPlannerFailed':True})
        two=FlowItem(creative_flow_id=flow.id,kind='IDEA',stage='RECOVERING_FROM_CACHE',dedup_key='two',data_json={'primaryPlannerFailed':True})
        session.add_all([one,two]);await session.flush();update_state(flow,montageRecoveryHold=True)
        await finish_review(session,flow,one)
        assert state(flow)['montageRecoveryHold'] and one.data_json['recoveryHandled']
        await finish_review(session,flow,two)
        assert not state(flow)['montageRecoveryHold']
