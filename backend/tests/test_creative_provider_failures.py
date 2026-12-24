"""Provider failures keep actionable codes without exposing the response body."""
import httpx
import pytest
from app.services import creative_understanding as engine


@pytest.mark.parametrize('status,upstream,expected',[
    (401,'invalid_api_key','AI_AUTH_REQUIRED'),
    (403,'permission_denied','AI_ACCESS_DENIED'),
    (400,'invalid_request_error','AI_REQUEST_REJECTED'),
    (429,'insufficient_quota','AI_QUOTA_EXHAUSTED'),
    (429,'rate_limit_exceeded','AI_RATE_LIMITED'),
    (500,'server_error','AI_SERVICE_UNAVAILABLE'),
    (503,'server_error','AI_SERVICE_UNAVAILABLE'),
])
async def test_http_failure_classification_and_redaction(monkeypatch,status,upstream,expected):
    class Client:
        async def __aenter__(self):return self
        async def __aexit__(self,*_):return False
        async def post(self,*args,**kwargs):
            return httpx.Response(status,request=httpx.Request('POST','https://fixture.invalid'),
                headers={'Retry-After':'137'},json={'error':{'code':upstream,'message':'provider-private-value'}})
    monkeypatch.setattr(engine.httpx,'AsyncClient',lambda **_:Client())
    with pytest.raises(engine.SemanticAnalysisError) as caught:
        await engine._response('fixture',{},[],'Fixture')
    error=caught.value
    assert error.code==expected and error.http_status==status
    assert error.retry_after_seconds==(137 if status in {429,500,503} else None)
    assert 'provider-private-value' not in str(error)
    if expected=='AI_RATE_LIMITED':assert 'баланс' not in str(error).casefold()
    if expected=='AI_REQUEST_REJECTED':assert 'недоступен' not in str(error).casefold()


async def test_connection_failure_is_retryable_and_redacted(monkeypatch):
    class Client:
        async def __aenter__(self):return self
        async def __aexit__(self,*_):return False
        async def post(self,*args,**kwargs):raise httpx.ConnectError('private-network-details')
    monkeypatch.setattr(engine.httpx,'AsyncClient',lambda **_:Client())
    with pytest.raises(engine.SemanticAnalysisError) as caught:
        await engine._response('fixture',{},[],'Fixture')
    assert caught.value.code=='AI_CONNECTION_ERROR'
    assert 'private-network-details' not in str(caught.value)
