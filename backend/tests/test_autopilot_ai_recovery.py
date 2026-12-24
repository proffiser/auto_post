"""A transient provider failure resumes its item after backoff, with a bound."""
from datetime import datetime,timedelta
from uuid import UUID
import pytest
from app.db.base import SessionMaker
from app.db.models import utcnow
from app.db.auto_creative_models import CreativeFlow,FlowItem,CreativeFlowJob
from app.services.autopilot_orchestrator import job_failed,job_allowed
from app.services.autopilot_config import state
from test_autopilot_contract import setup
from test_autopilot_recovery import own_file


@pytest.mark.parametrize('code',['AI_SERVICE_UNAVAILABLE','AI_CONNECTION_ERROR','AI_RATE_LIMITED'])
async def test_transient_ai_error_queues_bounded_source_retry_instead_of_one_hour_stall(auth_client,monkeypatch,code):
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,UUID(data['id']));flow.status='ACTIVE'
        asset,candidate,source=await own_file(session,flow)
        item=FlowItem(creative_flow_id=flow.id,candidate_id=candidate.id,source_id=source.id,
            dedup_key='transient-ai',kind='IDEA',stage='CHECKING')
        session.add(item);await session.flush()
        for attempt in range(1,4):
            job=CreativeFlowJob(creative_flow_id=flow.id,entity_id=item.id,stage='VIDEO_ANALYSIS',status='FAILED',
                key='provider-failure-'+str(attempt),error_code=code)
            session.add(job);await session.flush()
            await job_failed(session,flow,job,item,'ИИ-сервис сейчас недоступен')
            assert flow.status=='ACTIVE' and item.data_json['autopilotSourceAttempts']==attempt
            until=datetime.fromisoformat(state(flow)['aiUnavailableUntil'])
            assert utcnow()<until<utcnow()+timedelta(minutes=10)
            assert not job_allowed(flow,'VIDEO_ANALYSIS') and job_allowed(flow,'ADVANCE')
            if attempt<3:
                assert item.stage=='NEEDS_ATTENTION'
                assert datetime.fromisoformat(item.data_json['autopilotRetryAt'])>=until
            else:
                assert item.stage=='SKIPPED' and item.data_json['autopilotRetryAt'] is None
        assert item.approved_at is None and state(flow).get('calibrationCompleted',0)==0


async def test_rate_limit_respects_retry_after_without_resetting_source_or_approval(auth_client,monkeypatch):
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,UUID(data['id']));flow.status='ACTIVE'
        asset,candidate,source=await own_file(session,flow)
        item=FlowItem(creative_flow_id=flow.id,candidate_id=candidate.id,source_id=source.id,
            dedup_key='rate-limit',kind='IDEA',stage='CHECKING')
        session.add(item);await session.flush()
        job=CreativeFlowJob(creative_flow_id=flow.id,entity_id=item.id,stage='VIDEO_ANALYSIS',status='FAILED',
            key='rate-limited',error_code='AI_RATE_LIMITED')
        session.add(job);await session.flush()
        now=utcnow()
        await job_failed(session,flow,job,item,'Слишком частые запросы',retry_after=1400)
        until=datetime.fromisoformat(state(flow)['aiUnavailableUntil'])
        assert until>=now+timedelta(seconds=1400)
        assert datetime.fromisoformat(item.data_json['autopilotRetryAt'])>=until
        assert item.source_id==source.id and item.approved_at is None
        await job_failed(session,flow,job,item,'Слишком частые запросы',retry_after=60)
        assert datetime.fromisoformat(state(flow)['aiUnavailableUntil'])>=until
        assert datetime.fromisoformat(item.data_json['autopilotRetryAt'])>=until


@pytest.mark.parametrize('code',['AI_AUTH_REQUIRED','AI_ACCESS_DENIED','AI_QUOTA_EXHAUSTED'])
async def test_auth_or_balance_failure_does_not_consume_candidate_retries(auth_client,monkeypatch,code):
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,UUID(data['id']));flow.status='ACTIVE'
        _,candidate,source=await own_file(session,flow)
        item=FlowItem(creative_flow_id=flow.id,candidate_id=candidate.id,source_id=source.id,
            dedup_key='auth-failure',kind='IDEA',stage='CHECKING')
        session.add(item);await session.flush()
        job=CreativeFlowJob(creative_flow_id=flow.id,entity_id=item.id,stage='VIDEO_ANALYSIS',status='FAILED',
            key='auth-failure',error_code=code)
        session.add(job);await session.flush()
        await job_failed(session,flow,job,item,'Требуется исправить подключение сервиса')
        assert item.stage=='NEEDS_ATTENTION' and not item.data_json.get('autopilotRetryAt')
        assert item.data_json['autopilotSourceAttempts']==0 and flow.status=='ACTIVE'
