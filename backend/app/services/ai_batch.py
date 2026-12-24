"""Persistent provider Batch jobs using the same reservations, usage and cache."""
import json,uuid
import httpx
from sqlalchemy import select
from app.core.config import settings
from app.db.base import SessionMaker
from app.db.ai_models import AIBatchJob,AIUsageEvent
from app.db.models import utcnow
from app.services.ai_policy import credentials,AIControlError,provider_headers
from app.services.ai_budget import settle


async def enqueue(event_id,request_id,payload,endpoint,context):
    async with SessionMaker() as session:
        event=await session.get(AIUsageEvent,event_id,with_for_update=True)
        assert event and event.status=='RESERVED'
        job=AIBatchJob(environment=event.environment,request_ids=[request_id],
            requests_json=[{'custom_id':request_id,'method':'POST','url':endpoint,'body':payload}])
        session.add(job);await session.commit()
        return job.id


async def provider_request(method,path,*,json_body=None,files=None):
    auth=credentials(read_only=method=='GET')
    if path.split('?')[0] not in {'/v1/files','/v1/batches'} and not (
            path.startswith('/v1/files/') and path.endswith('/content') or path.startswith('/v1/batches/')):
        raise ValueError('Unsupported Batch endpoint')
    async with httpx.AsyncClient(timeout=60) as client:
        return await client.request(method,'https://api.openai.com'+path,
            headers=provider_headers(auth),json=json_body,files=files)


def accepted(response):
    if response.status_code>=400:raise AIControlError('AI_BATCH_PROVIDER_ERROR','Фоновый ИИ-сервис отклонил запрос. Пакет сохранён для проверки.')
    return response.json()


async def submit_one():
    if not settings.ai_batch_enabled or not settings.ai_requests_enabled:return False
    async with SessionMaker() as session:
        job=await session.scalar(select(AIBatchJob).where(AIBatchJob.status=='QUEUED',
            AIBatchJob.environment==settings.ai_environment).order_by(AIBatchJob.created_at).with_for_update(skip_locked=True).limit(1))
        if not job:return False
        job.status='PREPARING';ident=job.id;requests=list(job.requests_json);await session.commit()
    try:
        # A file is persisted before creating the provider batch. No API key
        # or authorization headers are stored in the JSONL or database.
        raw=''.join(json.dumps(row,separators=(',',':'),ensure_ascii=False)+'\n' for row in requests).encode()
        response=await provider_request('POST','/v1/files',files={
            'purpose':(None,'batch'),'file':('requests.jsonl',raw,'application/jsonl')})
        file_id=accepted(response)['id']
        async with SessionMaker() as session:
            job=await session.get(AIBatchJob,ident,with_for_update=True)
            job.input_file_id=file_id;job.status='SUBMITTING';await session.commit()
        response=await provider_request('POST','/v1/batches',json_body={'input_file_id':file_id,
            'endpoint':requests[0]['url'],'completion_window':'24h','metadata':{'nerra_batch_job_id':str(ident)}})
        batch_id=accepted(response)['id']
        async with SessionMaker() as session:
            job=await session.get(AIBatchJob,ident,with_for_update=True)
            job.provider_batch_id=batch_id;job.status='IN_PROGRESS'
            for event in await session.scalars(select(AIUsageEvent).where(AIUsageEvent.request_id.in_(job.request_ids))):
                event.status='SUBMITTED'
            await session.commit()
        return True
    except Exception:
        async with SessionMaker() as session:
            job=await session.get(AIBatchJob,ident,with_for_update=True)
            # Do not recreate an upload/batch after an ambiguous timeout. The
            # external job may already exist; an operator must reconcile it.
            job.error_code='BATCH_SUBMISSION_UNKNOWN';job.status='NEEDS_ATTENTION';await session.commit()
        return False


async def poll_one(ident):
    async with SessionMaker() as session:
        job=await session.get(AIBatchJob,ident)
        if not job or not job.provider_batch_id or job.status not in {'IN_PROGRESS','FINALIZING'}:return False
        provider_id=job.provider_batch_id;request_ids=set(job.request_ids)
    try:body=accepted(await provider_request('GET','/v1/batches/'+provider_id))
    except (httpx.HTTPError,AIControlError,ValueError):return False
    status=body.get('status')
    if status not in {'completed','failed','expired','cancelled'}:return False
    from app.services.ai_gateway import cache_result,failure_code
    found=set()
    for file_id in [body.get('output_file_id'),body.get('error_file_id')]:
        if not file_id:continue
        response=await provider_request('GET','/v1/files/'+file_id+'/content')
        if response.status_code!=200:return False
        for line in response.text.splitlines():
            try:row=json.loads(line)
            except ValueError:continue
            request_id=row.get('custom_id')
            if request_id not in request_ids or request_id in found:continue
            found.add(request_id);result=row.get('response') or {};payload=result.get('body')
            ok=result.get('status_code')==200 and isinstance(payload,dict)
            async with SessionMaker() as session:
                event=await session.scalar(select(AIUsageEvent).where(AIUsageEvent.request_id==request_id))
                if not event or event.status not in {'SUBMITTED','RESERVED'}:continue
                event_id=event.id
            await settle(event_id,payload,status='SUCCEEDED' if ok else 'FAILED',
                error_code=None if ok else failure_code(result.get('status_code',500),payload),
                provider_request_id=result.get('request_id'))
            await cache_result(request_id,payload or {},success=ok)
    for request_id in request_ids-found:
        async with SessionMaker() as session:
            event=await session.scalar(select(AIUsageEvent).where(AIUsageEvent.request_id==request_id))
            if not event or event.status not in {'SUBMITTED','RESERVED'}:continue
            event_id=event.id
        await settle(event_id,None,status='UNKNOWN',error_code='BATCH_RESULT_MISSING')
        await cache_result(request_id,{},success=False)
    async with SessionMaker() as session:
        job=await session.get(AIBatchJob,ident,with_for_update=True)
        job.output_file_id=body.get('output_file_id');job.status='COMPLETED' if status=='completed' and found==request_ids else 'NEEDS_ATTENTION'
        job.requests_json=[]  # The response cache retains results, not full input media forever.
        await session.commit()
    return True


async def scan_batches():
    try:credentials(read_only=True)
    except AIControlError:return 0
    async with SessionMaker() as session:
        ids=list(await session.scalars(select(AIBatchJob.id).where(AIBatchJob.environment==settings.ai_environment,
            AIBatchJob.status.in_(['IN_PROGRESS','FINALIZING'])).limit(20)))
    for ident in ids:await poll_one(ident)
    await submit_one()
    return len(ids)
