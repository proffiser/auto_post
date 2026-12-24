"""Prevent legacy producers from spending outside the operation controller."""
from unittest.mock import AsyncMock
from uuid import uuid4
from sqlalchemy import select,func
import pytest

from app.core.config import settings
from app.core.errors import Invalid
from app.db.base import SessionMaker
from app.db.models import User
from app.db.auto_creative_models import CreativeFlow,CreativeFlowJob,CreativeSearchRun
from app.services import auto_creatives as service,auto_creative_search as search
from app.services.legacy_resource_guard import require_controlled,CODE


async def legacy_flow(client):
    async with SessionMaker() as s:
        owner=await s.scalar(select(User.id))
        flow=CreativeFlow(user_id=owner,name='Nature legacy fixture',status='ACTIVE',settings_json={})
        s.add(flow);await s.commit();return flow.id


async def test_direct_legacy_discovery_is_blocked_before_planning_or_provider(auth_client,monkeypatch):
    ident=await legacy_flow(auth_client)
    monkeypatch.setattr(settings,'autocreative_resource_control_enabled',True)
    from app.services import autopilot_optimization,creative_mining
    deficit=AsyncMock(side_effect=AssertionError('No production work outside controller'))
    provider=AsyncMock(side_effect=AssertionError('No provider call'))
    monkeypatch.setattr(autopilot_optimization,'require_deficit',deficit)
    monkeypatch.setattr(creative_mining,'search_youtube',provider)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,ident)
        with pytest.raises(Invalid) as caught:await search.discover(s,flow)
        assert caught.value.code==CODE
        assert not await s.scalar(select(func.count()).select_from(CreativeSearchRun))
    deficit.assert_not_awaited();provider.assert_not_awaited()


@pytest.mark.parametrize('stage',['DISCOVERY','VIDEO_ANALYSIS','ADVANCE','STUDIO_REPEAT'])
async def test_queue_rejects_uncontrolled_production_jobs(auth_client,monkeypatch,stage):
    ident=await legacy_flow(auth_client)
    monkeypatch.setattr(settings,'autocreative_resource_control_enabled',True)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,ident)
        with pytest.raises(Invalid) as caught:await service.queue_job(s,flow,stage)
        assert caught.value.code==CODE
        assert not await s.scalar(select(func.count()).select_from(CreativeFlowJob))


async def test_queued_before_release_job_cannot_bypass_guard(auth_client,monkeypatch):
    ident=await legacy_flow(auth_client)
    monkeypatch.setattr(settings,'autocreative_resource_control_enabled',True)
    production=AsyncMock(side_effect=AssertionError('Old queued work cannot reach production'))
    monkeypatch.setattr(service,'discover',production)
    async with SessionMaker() as s:
        job=CreativeFlowJob(creative_flow_id=ident,stage='DISCOVERY',key='saved-before-release',status='QUEUED')
        s.add(job);await s.commit();job_id=job.id
    await service.run_job(str(job_id))
    async with SessionMaker() as s:
        job=await s.get(CreativeFlowJob,job_id);flow=await s.get(CreativeFlow,ident)
        assert job.status=='FAILED' and job.error_code==CODE
        assert flow.status=='NEEDS_ATTENTION'
    production.assert_not_awaited()


async def test_repeated_scheduler_ticks_cannot_create_new_waiting_search_runs(auth_client,monkeypatch):
    ident=await legacy_flow(auth_client)
    monkeypatch.setattr(settings,'autocreative_resource_control_enabled',True)
    scan=AsyncMock(side_effect=AssertionError('No video jobs before migration'))
    monkeypatch.setattr(search,'scan_video_checks',scan)
    monkeypatch.setattr(search,'cleanup_quarantine',AsyncMock())
    for _ in range(3):await service.scan_flows()
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,ident)
        assert flow.status=='NEEDS_ATTENTION' and 'бюджетом' in flow.last_error
        assert not await s.scalar(select(func.count()).select_from(CreativeFlowJob))
        assert not await s.scalar(select(func.count()).select_from(CreativeSearchRun))
    scan.assert_not_awaited()


async def test_flag_off_and_non_production_readiness_keep_legacy_compatibility(auth_client,monkeypatch):
    ident=await legacy_flow(auth_client)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,ident)
        monkeypatch.setattr(settings,'autocreative_resource_control_enabled',False)
        job=await service.queue_job(s,flow,'DISCOVERY');assert job.stage=='DISCOVERY'
        monkeypatch.setattr(settings,'autocreative_resource_control_enabled',True)
        require_controlled(flow,'PERFORMANCE_COLLECTION')
        from app.services.autopilot_config import update_state
        update_state(flow,version=2)
        require_controlled(flow,'DISCOVERY')
