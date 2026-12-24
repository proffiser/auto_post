"""Model retries receive the exact controlled error, without reflecting raw invalid input."""
from uuid import uuid4
from unittest.mock import AsyncMock
from pydantic import BaseModel,ConfigDict
import pytest
from app.core.config import settings
from app.services import creative_search as search
from app.services.creative_understanding import SemanticAnalysisError


class Answer(BaseModel):
    model_config=ConfigDict(extra='forbid')
    value:int


def configure(monkeypatch,values):
    monkeypatch.setattr(settings,'creative_text_api_key','fixture-model-key')
    model=AsyncMock(side_effect=values);monkeypatch.setattr(search,'_response',model)
    claim=AsyncMock();monkeypatch.setattr(search,'claim_ai_call',claim)
    return model,claim


async def test_retry_explains_the_actual_frame_validation_failure(monkeypatch):
    model,claim=configure(monkeypatch,[{'value':1},{'value':2}])
    def validate(answer):
        if answer.value!=2:raise ValueError('Missing frame IDs: expected exactly [0, 1]')
    result=await search.ask_model(Answer,'fixture',[],'Actual frame contract.',owner=uuid4(),flow_id=uuid4(),validate=validate)
    assert result.value==2 and claim.await_count==2
    assert 'Missing frame IDs: expected exactly [0, 1]' in model.call_args_list[1].args[3]


async def test_schema_repair_does_not_repeat_the_invalid_model_value(monkeypatch):
    model,_=configure(monkeypatch,[{'value':'untrusted-input-must-not-be-reflected'},{'value':2}])
    result=await search.ask_model(Answer,'fixture',[],'Typed contract.',owner=uuid4(),flow_id=uuid4())
    assert result.value==2
    repair=model.call_args_list[1].args[3]
    assert 'value: int_parsing' in repair and 'untrusted-input-must-not-be-reflected' not in repair


async def test_exhausted_validation_preserves_a_private_diagnostic_and_friendly_message(monkeypatch):
    _,claim=configure(monkeypatch,[{'value':1},{'value':1}])
    def validate(answer):raise ValueError('Specific controlled validation detail')
    with pytest.raises(SemanticAnalysisError) as caught:
        await search.ask_model(Answer,'fixture',[],'Contract.',owner=uuid4(),flow_id=uuid4(),validate=validate)
    assert caught.value.validation_failure=='Specific controlled validation detail' and claim.await_count==2
    assert 'Specific controlled' not in str(caught.value)


@pytest.mark.parametrize('status',[200,503])
async def test_wrapper_records_one_attempt_inside_studio_scope_and_restores_it(monkeypatch,status):
    import httpx
    from app.services import creative_understanding as engine
    monkeypatch.setattr(settings,'creative_text_api_key','fixture-model-key')
    claim=AsyncMock();monkeypatch.setattr(search,'claim_ai_call',claim)
    class Client:
        async def __aenter__(self):return self
        async def __aexit__(self,*_):return False
        async def post(self,*_args,**_kwargs):
            return httpx.Response(status,request=httpx.Request('POST','https://fixture.invalid'),
                json={'status':'completed','output':[{'content':[{'type':'output_text','text':'{"value":2}'}]}]})
    monkeypatch.setattr(engine.httpx,'AsyncClient',lambda **_:Client())
    scope=(uuid4(),uuid4());token=engine.flow_ai_scope.set(scope)
    try:
        if status==200:
            assert (await search.ask_model(Answer,'fixture',[],'Contract.',owner=scope[0],flow_id=scope[1])).value==2
        else:
            with pytest.raises(SemanticAnalysisError):
                await search.ask_model(Answer,'fixture',[],'Contract.',owner=scope[0],flow_id=scope[1])
        assert claim.await_count==1 and engine.flow_ai_scope.get()==scope
    finally:engine.flow_ai_scope.reset(token)
