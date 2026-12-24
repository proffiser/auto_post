"""Explicit shared-key exception must not remove any spend controls."""
import json,hashlib
from uuid import uuid4
import pytest
from pydantic import SecretStr
from app.core.config import settings
from app.services import ai_gateway
from app.services.ai_policy import AIControlError,AIContext,credentials,provider_headers,configured


def shared_settings(monkeypatch):
    key=settings.openai_api_key.get_secret_value()
    monkeypatch.setattr(settings,'openai_project_id','')
    monkeypatch.setattr(settings,'ai_environment_key_fingerprints_json',json.dumps({'production':hashlib.sha256(key.encode()).hexdigest()}))
    monkeypatch.setattr(settings,'ai_allow_shared_credentials',True)


@pytest.mark.asyncio
async def test_shared_key_uses_existing_default_project_only_when_explicitly_enabled(ai_db,monkeypatch):
    shared_settings(monkeypatch)
    auth=credentials();assert auth[1]=='' and auth[2]=='staging' and configured()
    assert set(provider_headers(auth))=={'Authorization'}
    monkeypatch.setattr(settings,'openai_project_id','configured-project')
    assert provider_headers(credentials())['OpenAI-Project']=='configured-project'
    monkeypatch.setattr(settings,'ai_allow_shared_credentials',False)
    with pytest.raises(AIControlError) as error:credentials()
    assert error.value.code=='AI_SHARED_KEY_BLOCKED'


@pytest.mark.asyncio
async def test_shared_mode_does_not_enable_requests_or_bypass_zero_budget(ai_db,monkeypatch):
    shared_settings(monkeypatch)
    monkeypatch.setattr(settings,'ai_requests_enabled',False)
    with pytest.raises(AIControlError) as error:
        await ai_gateway.request('METADATA_RERANK',{'input':'disabled probe'},context=AIContext(user_id=uuid4()))
    assert error.value.code=='AI_ENVIRONMENT_DISABLED' and not configured()
    monkeypatch.setattr(settings,'ai_requests_enabled',True)
    monkeypatch.setattr(settings,'ai_daily_budget_usd',0)
    with pytest.raises(AIControlError) as error:
        await ai_gateway.request('METADATA_RERANK',{'input':'budget probe'},context=AIContext(user_id=uuid4()))
    assert error.value.code=='AI_BUDGET_EXCEEDED'


@pytest.mark.asyncio
async def test_shared_mode_still_rejects_bad_credentials_and_unknown_environment(ai_db,monkeypatch):
    shared_settings(monkeypatch)
    monkeypatch.setattr(settings,'ai_environment','unknown')
    with pytest.raises(AIControlError):credentials()
    monkeypatch.setattr(settings,'ai_environment','staging')
    monkeypatch.setattr(settings,'openai_api_key',SecretStr('bad\nheader'))
    with pytest.raises(AIControlError):credentials()
