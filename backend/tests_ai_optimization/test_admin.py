from datetime import UTC,datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4
import httpx
from fastapi import FastAPI
from sqlalchemy import select
from app.api.deps import get_current_user
from app.db.base import get_session
from app.db.ai_models import AIUsageEvent
from app.api.routes.ai_operations import router,admin_allowed
from app.core.config import settings
from app.services.ai_budget import flow_limits as real_flow_limits


async def test_admin_is_explicit_and_unpriced_usage_is_not_zero(ai_db,monkeypatch):
    owner=SimpleNamespace(id=uuid4(),role='Владелец')
    monkeypatch.setattr(settings,'ai_admin_user_ids','')
    assert not admin_allowed(owner)
    owner.role='admin'
    assert not admin_allowed(owner),'A self-editable profile label must not grant global financial access'
    app=FastAPI();app.include_router(router)
    from app.core.errors import register_error_handlers
    register_error_handlers(app)
    app.dependency_overrides[get_current_user]=lambda:owner
    async def session():
        async with ai_db() as s:yield s
    app.dependency_overrides[get_session]=session
    async with ai_db() as s:
        s.add(AIUsageEvent(request_id=str(uuid4()),environment='staging',user_id=owner.id,
            operation_type='VIDEO_GATE',request_hash='x',model='fixture-model',status='UNKNOWN',
            reserved_cost_usd=Decimal('.04')))
        await s.commit()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
        assert (await client.get('/admin/ai-access')).json()=={'allowed':False}
        assert (await client.get('/admin/ai-usage')).status_code==403
        monkeypatch.setattr(settings,'ai_admin_user_ids',str(owner.id))
        response=await client.get('/admin/ai-usage')
        assert response.status_code==200,response.text
        summary=response.json()['summary']
        assert summary['requests']==1 and summary['estimatedCostUsd'] is None
        assert summary['reservedUsd']==.04 and summary['unknownUsageRequests']==1
        assert 'requests_json' not in response.text and 'changed_parameters' not in response.text


async def test_price_profiles_are_validated_and_cannot_reprice_history(ai_db,monkeypatch):
    from app.api.routes.ai_operations import create_price
    from app.schemas.ai_operations import PriceCreate
    from app.core.errors import Conflict
    user=SimpleNamespace(id=uuid4(),role='admin')
    monkeypatch.setattr(settings,'ai_admin_user_ids',str(user.id))
    payload=PriceCreate(model='fixture-model',input_price=1,cached_input_price=.1,output_price=2,
        effective_from=datetime(2026,1,1,tzinfo=UTC))
    async with ai_db() as s:
        import pytest
        with pytest.raises(Conflict):await create_price(payload,user,s)


async def test_owner_scope_rejects_another_users_flow(ai_db):
    from app.db.base import Base
    from app.db.auto_creative_models import CreativeFlow
    from app.services.ai_policy import AIContext,AIControlError
    from sqlalchemy.ext.asyncio import AsyncSession
    import pytest
    async with ai_db() as s:
        conn=await s.connection();await conn.run_sync(lambda c:Base.metadata.tables['creative_flows'].create(c))
        flow=CreativeFlow(user_id=uuid4(),name='fixture',settings_json={'campaignId':str(uuid4())})
        s.add(flow);await s.commit()
        assert (await real_flow_limits(s,AIContext(user_id=flow.user_id,flow_id=flow.id)))['campaign_id']
        with pytest.raises(AIControlError):await real_flow_limits(s,AIContext(user_id=uuid4(),flow_id=flow.id))
