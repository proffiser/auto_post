import os,tempfile,json,hashlib
from pathlib import Path
import pytest
from sqlalchemy.ext.asyncio import create_async_engine,async_sessionmaker
os.environ.setdefault('AI_REQUESTS_ENABLED','false')
from app.db import models
from app.db.base import Base
from app.db.ai_models import AIPriceProfile
from app.core.config import settings
from app.services import ai_budget,ai_gateway,ai_batch


@pytest.fixture(autouse=True)
def no_paid_http(monkeypatch):
    async def blocked(*args,**kwargs):raise AssertionError('Live provider calls are forbidden in optimization tests')
    monkeypatch.setattr(ai_gateway,'transport_request',blocked)
    monkeypatch.setattr(ai_batch,'provider_request',blocked)


@pytest.fixture
async def ai_db(monkeypatch,tmp_path):
    engine=create_async_engine('sqlite+aiosqlite:///'+str(tmp_path/'ledger.sqlite3'))
    tables=[t for t in Base.metadata.tables.values() if t.name.startswith('ai_')]
    async with engine.begin() as conn:await conn.run_sync(lambda c:Base.metadata.create_all(c,tables=tables))
    maker=async_sessionmaker(engine,expire_on_commit=False,autoflush=False)
    monkeypatch.setattr(ai_budget,'SessionMaker',maker);monkeypatch.setattr(ai_gateway,'SessionMaker',maker)
    monkeypatch.setattr(ai_batch,'SessionMaker',maker)
    # Transport unit tests bind synthetic flow IDs; scope authorization is tested separately.
    async def fixture_limits(session,context):return None
    monkeypatch.setattr(ai_budget,'flow_limits',fixture_limits)
    from pydantic import SecretStr
    for key,value in {'ai_requests_enabled':True,'ai_allow_shared_credentials':False,'ai_environment':'staging','openai_api_key':SecretStr('test-only-isolated-key'),
        'openai_project_id':'test-only-project','ai_daily_budget_usd':10.,'ai_daily_request_limit':100,
        'ai_source_budget_usd':2.,'ai_source_request_limit':12,'creative_text_model':'fixture-model',
        'ai_environment_key_fingerprints_json':json.dumps({'production':hashlib.sha256(b'different-production-fixture').hexdigest(),
            'staging':hashlib.sha256(b'test-only-isolated-key').hexdigest()}),'ai_model_routes_json':'{}','ai_circuit_failure_limit':5,
        'ai_circuit_burst_limit':60}.items():monkeypatch.setattr(settings,key,value)
    # Fictional rates for arithmetic tests, not a provider pricing claim.
    from decimal import Decimal
    async with maker() as s:
        s.add(AIPriceProfile(model='fixture-model',input_price=Decimal('1'),cached_input_price=Decimal('.1'),
            output_price=Decimal('2'),audio_input_price=Decimal('10'),audio_output_price=Decimal('20')))
        await s.commit()
    yield maker
    await engine.dispose()
