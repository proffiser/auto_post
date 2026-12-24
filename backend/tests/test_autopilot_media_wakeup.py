"""Completed media must progress while expensive candidate checks remain queued."""
import pytest
from sqlalchemy import select
from unittest.mock import AsyncMock
from app.db.base import SessionMaker
from app.db.models import StudioMediaJob,StudioOutput
from app.db.auto_creative_models import CreativeFlow,FlowItem,CreativeFlowJob
from app.services.autopilot_orchestrator import queue_ready_advance
from test_autopilot_actions import reviewed_fixture


@pytest.mark.parametrize('status,expected',[('queued',False),('processing',False),('ready',True),('failed',True)])
async def test_analysis_completion_is_queued_exactly_once_before_other_gates(auth_client,monkeypatch,status,expected):
    data=await reviewed_fixture(auth_client,monkeypatch)
    from app.services import auto_creatives as auto
    monkeypatch.setattr(auto,'enqueue',AsyncMock(return_value=False))
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,data['flow']);job=await session.get(StudioMediaJob,data['job'])
        job.status=status
        parent=FlowItem(creative_flow_id=flow.id,kind='IDEA',stage='CREATING',dedup_key='analysis-parent',analysis_job_id=job.id)
        session.add(parent);await session.commit()
        await queue_ready_advance(session,flow,parent);await queue_ready_advance(session,flow,parent)
        await session.commit()
        advances=list(await session.scalars(select(CreativeFlowJob).where(CreativeFlowJob.entity_id==parent.id,CreativeFlowJob.stage=='ADVANCE')))
        assert len(advances)==int(expected)
    if expected:
        # Exercise the actual periodic scanner with another high-latency gate
        # still pending. It must not depend on running AUTOPILOT_RECONCILE.
        async with SessionMaker() as session:
            flow=await session.get(CreativeFlow,data['flow'])
            session.add(CreativeFlowJob(creative_flow_id=flow.id,stage='VIDEO_ANALYSIS',status='QUEUED',key='slow-gate'))
            await session.commit()
        await auto.scan_flows()
        async with SessionMaker() as session:
            assert await session.scalar(select(CreativeFlowJob.id).where(CreativeFlowJob.entity_id==parent.id,CreativeFlowJob.stage=='ADVANCE',CreativeFlowJob.status=='QUEUED'))


async def test_preview_completion_wakes_qa_without_approving_or_publishing(auth_client,monkeypatch):
    data=await reviewed_fixture(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,data['flow']);item=await session.get(FlowItem,data['item'])
        item.stage='CREATING';await session.flush()
        await queue_ready_advance(session,flow,item)
        jobs=list(await session.scalars(select(CreativeFlowJob).where(CreativeFlowJob.entity_id==item.id,CreativeFlowJob.stage=='ADVANCE')))
        assert len(jobs)==1 and not item.approved_at
        flow.status='PAUSED';await session.flush()
        jobs[0].status='SUCCEEDED';await session.flush()
        assert await queue_ready_advance(session,flow,item) is None


async def test_flow_reconciliation_is_not_starved_by_older_expensive_video_checks(auth_client,monkeypatch):
    from datetime import timedelta
    from app.db.models import utcnow
    from app.services import auto_creatives as auto
    data=await reviewed_fixture(auth_client,monkeypatch)
    enqueue=AsyncMock(return_value=False);monkeypatch.setattr(auto,'enqueue',enqueue)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,data['flow'])
        for i in range(10):
            session.add(CreativeFlowJob(creative_flow_id=flow.id,stage='VIDEO_ANALYSIS',status='QUEUED',
                key=f'older-expensive-check-{i}',created_at=utcnow()-timedelta(hours=1)))
        await session.commit()
    await auto.scan_flows()
    assert enqueue.await_count==1
    from uuid import UUID
    async with SessionMaker() as session:
        chosen=await session.get(CreativeFlowJob,UUID(enqueue.call_args.kwargs['job_id']))
        assert chosen.stage=='AUTOPILOT_RECONCILE'
        queued=list(await session.scalars(select(CreativeFlowJob).where(CreativeFlowJob.creative_flow_id==data['flow'],
            CreativeFlowJob.stage=='VIDEO_ANALYSIS',CreativeFlowJob.status=='QUEUED')))
        assert len(queued)==10


async def test_ready_file_analysis_precedes_preparing_the_rest_of_the_candidate_pool(auth_client,monkeypatch):
    from datetime import timedelta
    from app.db.models import utcnow
    from app.services import auto_creatives as auto
    from uuid import UUID
    data=await reviewed_fixture(auth_client,monkeypatch)
    now=utcnow();monkeypatch.setattr(auto,'utcnow',lambda:now)
    enqueue=AsyncMock();monkeypatch.setattr(auto,'enqueue',enqueue)
    async with SessionMaker() as session:
        for index in range(10):
            session.add(CreativeFlowJob(creative_flow_id=data['flow'],stage='VIDEO_ACQUISITION',
                status='QUEUED',key=f'prepare-more-{index}',created_at=now-timedelta(hours=1)))
        session.add(CreativeFlowJob(creative_flow_id=data['flow'],stage='VIDEO_ANALYSIS',
            status='QUEUED',key='first-downloaded-file',created_at=now-timedelta(minutes=1)))
        await session.commit()
    await auto.scan_flows()
    async with SessionMaker() as session:
        first=await session.get(CreativeFlowJob,UUID(enqueue.call_args.kwargs['job_id']))
        assert first.stage=='AUTOPILOT_RECONCILE'
        first.status='SUCCEEDED';first.finished_at=now;await session.commit()
    enqueue.reset_mock();await auto.scan_flows()
    async with SessionMaker() as session:
        chosen=await session.get(CreativeFlowJob,UUID(enqueue.call_args.kwargs['job_id']))
        assert chosen.stage=='VIDEO_ANALYSIS'
        remaining=list(await session.scalars(select(CreativeFlowJob).where(CreativeFlowJob.creative_flow_id==data['flow'],
            CreativeFlowJob.stage=='VIDEO_ACQUISITION',CreativeFlowJob.status=='QUEUED')))
        assert len(remaining)==10


async def test_ready_publication_is_handed_off_before_other_variants_expensive_reviews(auth_client,monkeypatch):
    from datetime import timedelta
    from uuid import UUID
    from app.db.models import utcnow
    from app.services import auto_creatives as auto
    from test_autopilot_publishing import publication_fixture

    data=await publication_fixture(auth_client,monkeypatch)
    now=utcnow();monkeypatch.setattr(auto,'utcnow',lambda:now)
    enqueue=AsyncMock();monkeypatch.setattr(auto,'enqueue',enqueue)
    async with SessionMaker() as session:
        other=FlowItem(creative_flow_id=data['flow'],kind='VARIANT',stage='CREATING',
            dedup_key='other-preview-review',preview_output_id=data['preview'])
        session.add(other);await session.flush()
        session.add(CreativeFlowJob(creative_flow_id=data['flow'],entity_id=other.id,
            stage='ADVANCE',status='QUEUED',key='older-preview-review',created_at=now-timedelta(hours=1)))
        await session.commit()
    await auto.scan_flows()
    async with SessionMaker() as session:
        chosen=await session.get(CreativeFlowJob,UUID(enqueue.call_args.kwargs['job_id']))
        assert chosen.stage=='AUTOPILOT_RECONCILE'
        chosen.status='SUCCEEDED';chosen.finished_at=now;await session.commit()
    enqueue.reset_mock();await auto.scan_flows()
    async with SessionMaker() as session:
        chosen=await session.get(CreativeFlowJob,UUID(enqueue.call_args.kwargs['job_id']))
        assert chosen.stage=='ADVANCE' and chosen.entity_id==other.id
