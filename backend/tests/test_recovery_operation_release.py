"""Successful cached preview review must not stop unrelated production."""
from copy import deepcopy
from uuid import uuid4
import pytest
from sqlalchemy import select
from app.db.base import SessionMaker
from app.db.models import StudioProject,StudioMediaJob,StudioOutput,StudioOutputStatus
from app.db.auto_creative_models import CreativeFlow,FlowItem
from app.db.autopilot_models import AutoCreativeException
from app.db.resource_models import OperationResourceBudget as Budget
from app.services import production_operations as ops
from app.services.storage import storage
from app.services.autopilot_config import state,update_state
from test_resource_control import bounded_flow


async def recovery_fixture(client,monkeypatch,session):
    ident=await bounded_flow(client,monkeypatch)
    flow=await session.get(CreativeFlow,ident)
    op,_=await ops.start(session,flow)
    op.status='NEEDS_ATTENTION';op.stop_reason='RECOVERY_PREVIEW_READY'
    op.metadata_json={**op.metadata_json,'recoveryOnly':True}
    project=StudioProject(user_id=flow.user_id,name='Saved neutral preview')
    session.add(project);await session.flush()
    output=StudioOutput(project_id=project.id,variant_number=1,kind='preview',status=StudioOutputStatus.ready,
        output_path='fixtures/recovery-'+str(op.id)+'.mp4')
    session.add(output);await session.flush()
    path=storage.path(output.output_path);path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(b'local-fixture')
    job=StudioMediaJob(user_id=flow.user_id,project_id=project.id,kind='cache_recovery',status='ready',
        payload_json={'productionOperationId':str(op.id)},
        result_json={'recoveryStatus':'RECOVERY_PREVIEW_READY','previewOutputId':output.id})
    session.add(job);await session.flush()
    item=FlowItem(creative_flow_id=flow.id,kind='VARIANT',stage='NEEDS_ATTENTION',dedup_key='recovery:'+str(job.id),
        project_id=project.id,analysis_job_id=job.id,preview_output_id=output.id,data_json={'recoveryFromCache':True},
        qa_json={'status':'WARNINGS','errors':[],'components':{'technical':{'status':'PASS'},'creative':{'status':'NOT_CHECKED'}}})
    session.add(item);await session.commit()
    return flow,op,item,job,output


async def test_ready_recovery_releases_once_without_approval_or_budget_reset(auth_client,monkeypatch):
    async with SessionMaker() as s:
        flow,op,item,job,output=await recovery_fixture(auth_client,monkeypatch,s)
        update_state(flow,montageRecoveryHold=True)
        budgets=list(await s.scalars(select(Budget).where(Budget.operation_id==op.id)))
        budgets[0].used_json={'used_search_cycles':1}
        before=deepcopy([(b.limits_json,b.used_json) for b in budgets])
        assert await ops.release_recovery_review(s,flow,op)
        assert op.status=='COMPLETED' and op.active_slot is None
        assert item.stage=='NEEDS_ATTENTION' and item.approved_at is None
        assert item.qa_json['components']['creative']['status']=='NOT_CHECKED'
        assert not output.approved
        assert before==[(b.limits_json,b.used_json) for b in budgets]
        assert not await ops.release_recovery_review(s,flow,op)
        assert state(flow)['productionGeneration']==1
        assert not state(flow)['montageRecoveryHold']
        issues=list(await s.scalars(select(AutoCreativeException).where(AutoCreativeException.flow_id==flow.id)))
        assert len(issues)==1 and issues[0].item_id==item.id and issues[0].severity=='WARNING'
        next_op,created=await ops.start(s,flow,automatic=True)
        assert created and next_op.id!=op.id and next_op.active_slot
        assert next_op.goal_ready_creatives<=3
        assert before==[(b.limits_json,b.used_json) for b in budgets]


@pytest.mark.parametrize('case',['budget','infrastructure','no_progress','failed_planners','normal_operation',
    'missing_file','failed_qa','foreign_operation','unfinished_render'])
async def test_unrelated_or_unverified_stop_is_never_released(auth_client,monkeypatch,case):
    async with SessionMaker() as s:
        flow,op,item,job,output=await recovery_fixture(auth_client,monkeypatch,s)
        if case=='budget':op.status='BUDGET_EXHAUSTED'
        elif case=='infrastructure':op.status='INFRASTRUCTURE_BLOCKED'
        elif case=='no_progress':op.status='NO_PROGRESS'
        elif case=='failed_planners':op.stop_reason='ALL_PLANNERS_FAILED'
        elif case=='normal_operation':op.metadata_json={**op.metadata_json,'recoveryOnly':False}
        elif case=='missing_file':output.output_path='fixtures/absent-'+str(uuid4())+'.mp4'
        elif case=='failed_qa':item.qa_json={**item.qa_json,'errors':['DECODE_FAILED']}
        elif case=='foreign_operation':job.payload_json={'productionOperationId':str(uuid4())}
        elif case=='unfinished_render':output.status=StudioOutputStatus.processing
        await s.commit()
        assert not await ops.release_recovery_review(s,flow,op)
        assert op.active_slot and item.approved_at is None


async def test_start_repairs_old_successful_recovery_before_reusing_slot(auth_client,monkeypatch):
    async with SessionMaker() as s:
        flow,op,item,job,output=await recovery_fixture(auth_client,monkeypatch,s)
        next_op,created=await ops.start(s,flow,automatic=True)
        assert created and next_op.id!=op.id and op.active_slot is None
        assert item.stage=='NEEDS_ATTENTION' and not output.approved


async def test_another_running_recovery_keeps_its_own_hold(auth_client,monkeypatch):
    async with SessionMaker() as s:
        flow,op,item,job,output=await recovery_fixture(auth_client,monkeypatch,s)
        s.add(FlowItem(creative_flow_id=flow.id,kind='IDEA',stage='RECOVERING_FROM_CACHE',dedup_key='another-running-recovery'))
        await s.commit()
        assert await ops.release_recovery_review(s,flow,op)
        assert state(flow)['montageRecoveryHold']


async def test_second_job_in_same_operation_must_finish_before_slot_release(auth_client,monkeypatch):
    async with SessionMaker() as s:
        flow,op,item,job,output=await recovery_fixture(auth_client,monkeypatch,s)
        s.add(StudioMediaJob(user_id=flow.user_id,kind='cache_recovery',status='queued',
            payload_json={'productionOperationId':str(op.id)},result_json={}))
        await s.commit()
        assert not await ops.release_recovery_review(s,flow,op)
        assert op.active_slot


async def test_recovery_review_does_not_trigger_paid_automatic_repair(auth_client,monkeypatch):
    from unittest.mock import AsyncMock
    from app.services import autopilot_actions,autopilot_correction
    forbidden=AsyncMock(side_effect=AssertionError('Recovery preview waits for explicit item review'))
    monkeypatch.setattr(autopilot_actions,'retry_preview_review',forbidden)
    async with SessionMaker() as s:
        flow,op,item,job,output=await recovery_fixture(auth_client,monkeypatch,s)
        assert not await autopilot_correction.repair_preview(s,flow,item)
        forbidden.assert_not_awaited()
