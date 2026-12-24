import json
from uuid import uuid4
import httpx,pytest
from sqlalchemy import select
from app.core.config import settings
from app.db.ai_models import AIBatchJob,AIUsageEvent
from app.services import ai_gateway,ai_batch
from app.services.ai_policy import AIContext,AIControlError


@pytest.mark.asyncio
async def test_batch_is_persisted_submitted_polled_metered_and_reused_without_realtime(ai_db,monkeypatch):
    monkeypatch.setattr(settings,'ai_batch_enabled',True)
    ctx=AIContext(user_id=uuid4(),execution_mode='BATCH')
    payload={'input':'nightly metadata'}
    with pytest.raises(AIControlError) as error:await ai_gateway.request('creative_search_plan',payload,context=ctx)
    assert error.value.code=='AI_BATCH_PENDING'
    async with ai_db() as s:
        job=await s.scalar(select(AIBatchJob));ident=job.id;request_id=job.request_ids[0]
        assert job.status=='QUEUED' and job.requests_json[0]['custom_id']==request_id
    calls=[]
    async def provider(method,path,**kwargs):
        calls.append((method,path))
        if path=='/v1/files':
            raw=kwargs['files']['file'][1].decode();assert 'test-only-isolated-key' not in raw
            assert json.loads(raw)['custom_id']==request_id
            return httpx.Response(200,json={'id':'file-fixture'})
        if path=='/v1/batches':return httpx.Response(200,json={'id':'batch-fixture'})
        if path=='/v1/batches/batch-fixture':return httpx.Response(200,json={'status':'completed','output_file_id':'out-fixture'})
        if path=='/v1/files/out-fixture/content':
            body={'status':'completed','usage':{'input_tokens':100,'output_tokens':10},'output':[]}
            return httpx.Response(200,text=json.dumps({'custom_id':request_id,'response':{'status_code':200,'body':body,'request_id':'provider-fixture'}}))
        raise AssertionError(path)
    monkeypatch.setattr(ai_batch,'provider_request',provider)
    assert await ai_batch.submit_one()
    assert await ai_batch.poll_one(ident)
    before=len(calls)
    result=await ai_gateway.request('creative_search_plan',payload,context=ctx)
    assert result['status']=='completed' and len(calls)==before
    async with ai_db() as s:
        event=await s.scalar(select(AIUsageEvent).where(AIUsageEvent.request_id==request_id))
        assert event.input_tokens==100 and event.execution_mode=='BATCH'
        assert (await s.get(AIBatchJob,ident)).requests_json==[]


@pytest.mark.asyncio
async def test_uncertain_batch_submission_does_not_create_another_batch_after_restart(ai_db,monkeypatch):
    monkeypatch.setattr(settings,'ai_batch_enabled',True)
    with pytest.raises(AIControlError):await ai_gateway.request('creative_search_plan',{'input':'x'},context=AIContext(user_id=uuid4(),execution_mode='BATCH'))
    calls=[]
    async def provider(method,path,**kwargs):
        calls.append(path)
        if path=='/v1/files':return httpx.Response(200,json={'id':'file-fixture'})
        raise httpx.ReadTimeout('network detail must not be logged')
    monkeypatch.setattr(ai_batch,'provider_request',provider)
    assert not await ai_batch.submit_one()
    assert not await ai_batch.submit_one()
    assert calls==['/v1/files','/v1/batches']
