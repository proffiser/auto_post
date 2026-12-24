import asyncio,hashlib,json
from decimal import Decimal
from uuid import uuid4
import httpx,pytest
from sqlalchemy import select,func
from app.core.config import settings
from app.db.ai_models import AIUsageEvent,AICircuitBreaker
from app.services import ai_gateway
from app.services.ai_policy import AIContext,AIControlError


def body():
    return {'id':'provider-fixture','status':'completed','usage':{'input_tokens':100,'input_tokens_details':{'cached_tokens':40},'output_tokens':10},
        'output':[{'type':'message','content':[{'type':'output_text','text':'{"ok":true}'}]}]}


@pytest.mark.asyncio
async def test_usage_cost_and_cross_flow_cache_are_real_and_measured(ai_db,monkeypatch):
    calls=[]
    async def transport(endpoint,payload,auth,timeout):calls.append(payload);return httpx.Response(200,json=body())
    monkeypatch.setattr(ai_gateway,'transport_request',transport)
    owner=uuid4();payload={'input':'same actual source facts','max_output_tokens':1000}
    first=await ai_gateway.request('autocreative_unified_gate',payload,context=AIContext(user_id=owner,flow_id=uuid4()))
    second=await ai_gateway.request('autocreative_unified_gate',payload,context=AIContext(user_id=owner,flow_id=uuid4()))
    assert first==second and len(calls)==1 and calls[0]['max_output_tokens']==600
    async with ai_db() as s:
        rows=list(await s.scalars(select(AIUsageEvent).order_by(AIUsageEvent.started_at)))
        assert rows[0].input_tokens==100 and rows[0].cached_input_tokens==40 and rows[0].output_tokens==10
        assert rows[0].estimated_cost_usd==Decimal('.000084000')
        assert rows[1].cache_hit and rows[1].estimated_cost_usd==0
        assert rows[1].input_tokens==0 and rows[0].api_key_id_masked.startswith('key_')


@pytest.mark.asyncio
async def test_budget_reservation_blocks_before_network_and_unknown_usage_is_not_free(ai_db,monkeypatch):
    calls=[]
    async def transport(*args):calls.append(1);return httpx.Response(200,json={'status':'completed','output':[]})
    monkeypatch.setattr(ai_gateway,'transport_request',transport)
    monkeypatch.setattr(settings,'ai_daily_request_limit',1)
    ctx=AIContext(user_id=uuid4())
    await ai_gateway.request('autocreative_unified_gate',{'input':'first'},context=ctx)
    with pytest.raises(AIControlError,match='AI-лимит'):
        await ai_gateway.request('autocreative_unified_gate',{'input':'second'},context=ctx)
    assert len(calls)==1
    async with ai_db() as s:
        row=await s.scalar(select(AIUsageEvent).where(AIUsageEvent.status=='UNKNOWN'))
        assert row.input_tokens is None and row.estimated_cost_usd is None and row.reserved_cost_usd>0


@pytest.mark.asyncio
async def test_atomic_daily_cap_under_concurrent_distinct_requests(ai_db,monkeypatch):
    calls=[]
    async def transport(*args):calls.append(1);await asyncio.sleep(.01);return httpx.Response(200,json=body())
    monkeypatch.setattr(ai_gateway,'transport_request',transport);monkeypatch.setattr(settings,'ai_daily_request_limit',1)
    ctx=AIContext(user_id=uuid4())
    results=await asyncio.gather(*(ai_gateway.request('autocreative_unified_gate',{'input':str(i)},context=ctx) for i in range(4)),return_exceptions=True)
    assert len(calls)==1 and sum(isinstance(r,AIControlError) for r in results)==3


@pytest.mark.asyncio
async def test_disabled_or_shared_credentials_never_reach_transport(ai_db,monkeypatch):
    async def forbidden(*args):raise AssertionError('Network must not run')
    monkeypatch.setattr(ai_gateway,'transport_request',forbidden)
    key=settings.openai_api_key.get_secret_value()
    monkeypatch.setattr(settings,'ai_environment_key_fingerprints_json',json.dumps({'production':hashlib.sha256(key.encode()).hexdigest()}))
    with pytest.raises(AIControlError) as error:await ai_gateway.request('autocreative_unified_gate',{'input':'x'},context=AIContext(user_id=uuid4()))
    assert error.value.code=='AI_SHARED_KEY_BLOCKED'
    monkeypatch.setattr(settings,'ai_requests_enabled',False)
    with pytest.raises(AIControlError) as error:await ai_gateway.request('autocreative_unified_gate',{'input':'x'},context=AIContext(user_id=uuid4()))
    assert error.value.code=='AI_ENVIRONMENT_DISABLED'


@pytest.mark.asyncio
async def test_same_failed_input_is_blocked_and_circuit_survives_transaction(ai_db,monkeypatch):
    calls=[]
    async def transport(*args):calls.append(1);return httpx.Response(400,json={'error':{'code':'invalid_request'}})
    monkeypatch.setattr(ai_gateway,'transport_request',transport)
    monkeypatch.setattr(settings,'ai_circuit_failure_limit',1)
    ctx=AIContext(user_id=uuid4(),flow_id=uuid4())
    with pytest.raises(AIControlError):await ai_gateway.request('autocreative_unified_gate',{'input':'same'},context=ctx)
    with pytest.raises(AIControlError) as error:await ai_gateway.request('autocreative_unified_gate',{'input':'same'},context=ctx)
    assert error.value.code=='DUPLICATE_RETRY_BLOCKED'
    with pytest.raises(AIControlError) as error:await ai_gateway.request('autocreative_unified_gate',{'input':'different'},context=ctx)
    assert error.value.code=='AI_CIRCUIT_BREAKER_OPEN' and len(calls)==1
    async with ai_db() as s:assert await s.scalar(select(func.count()).select_from(AICircuitBreaker).where(AICircuitBreaker.status=='OPEN'))==1


@pytest.mark.asyncio
async def test_cache_isolation_between_owners(ai_db,monkeypatch):
    calls=[]
    async def transport(*args):calls.append(1);return httpx.Response(200,json=body())
    monkeypatch.setattr(ai_gateway,'transport_request',transport)
    for _ in range(2):await ai_gateway.request('autocreative_unified_gate',{'input':'same'},context=AIContext(user_id=uuid4()))
    assert len(calls)==2
