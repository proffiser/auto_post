from decimal import Decimal
from uuid import uuid4
import httpx,pytest
from sqlalchemy import select
from app.core.config import settings
from app.db.ai_models import AIUsageEvent
from app.services import ai_budget,ai_gateway
from app.services.ai_policy import AIContext,AIControlError


async def test_flow_cap_and_separate_winner_budget_are_enforced_before_http(ai_db,monkeypatch):
    async def limits(session,context):return {'campaign_id':None,'daily_usd':Decimal('.001'),
        'source_usd':Decimal('.1'),'winner_usd':Decimal('.005'),'audio_calls':1}
    monkeypatch.setattr(ai_budget,'flow_limits',limits)
    calls=[]
    async def transport(*args):
        calls.append(args)
        return httpx.Response(200,json={'id':'fixture','usage':{'input_tokens':100,'output_tokens':10},'output':[]})
    monkeypatch.setattr(ai_gateway,'transport_request',transport)
    context=AIContext(user_id=uuid4(),flow_id=uuid4())
    # Each conservative reservation is >.001 although actual usage is cheaper.
    with pytest.raises(AIControlError) as error:await ai_gateway.request('VIDEO_GATE',{'input':'x'},context=context)
    assert error.value.code=='AI_BUDGET_EXCEEDED' and not calls
    from dataclasses import replace
    await ai_gateway.request('VIDEO_GATE',{'input':'winner'},context=replace(context,budget_bucket='winner_mutation'))
    assert len(calls)==1
    async with ai_db() as s:
        rows=list(await s.scalars(select(AIUsageEvent)))
        assert [r.budget_bucket for r in rows]==['discovery','winner_mutation']


async def test_only_two_transport_retries_and_no_worker_restart_replay(ai_db,monkeypatch):
    calls=[]
    async def transport(*args):calls.append(args);return httpx.Response(503,json={'error':{'code':'service_unavailable'}})
    async def sleep(*args):return None
    monkeypatch.setattr(ai_gateway,'transport_request',transport);monkeypatch.setattr(ai_gateway.asyncio,'sleep',sleep)
    context=AIContext(user_id=uuid4())
    with pytest.raises(AIControlError):await ai_gateway.request('METADATA_RERANK',{'input':'fixed'},context=context)
    assert len(calls)==3
    with pytest.raises(AIControlError) as error:await ai_gateway.request('METADATA_RERANK',{'input':'fixed'},context=context)
    assert error.value.code=='DUPLICATE_RETRY_BLOCKED' and len(calls)==3
    async with ai_db() as s:
        rows=list(await s.scalars(select(AIUsageEvent).where(AIUsageEvent.status=='FAILED').order_by(AIUsageEvent.started_at)))
        assert [r.attempt_number for r in rows]==[1,2,3]
        assert rows[1].previous_request_id==rows[0].request_id
        assert rows[2].changed_parameters and all(r.estimated_cost_usd is None for r in rows)
