"""Single metered transport for all OpenAI model calls; cache precedes spend."""
import asyncio,copy,json,uuid
from contextvars import ContextVar
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
import httpx
from sqlalchemy import select
from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import utcnow
from app.db.ai_models import AIUsageEvent,AIAnalysisCache
from app.services.ai_policy import AIContext,AIControlError,AIModelRouter,ai_context,credentials,digest,identifier,provider_headers
from app.services.ai_budget import AIBudgetManager,lock_environment,settle,utc
from app.services.ai_cost import input_shape

last_request_id:ContextVar[str|None]=ContextVar('ai_last_request_id',default=None)
TTL={'query_plan':86400,'candidate_semantic':14*86400,'description':None,'variant_qa':None,
     'source_analysis':None,'video_suitability':None,'audio_analysis':None,'variant_plan':None}


def shaped_payload(payload,route,version):
    value=copy.deepcopy(payload);value['model']=route.primary_model;value['store']=False
    name='max_completion_tokens' if 'messages' in value else 'max_output_tokens'
    value[name]=min(int(value.get(name,route.max_output_tokens)),route.max_output_tokens)
    if route.temperature is not None:value['temperature']=route.temperature
    if settings.ai_prompt_caching_enabled:
        value['prompt_cache_key']='nerra-'+route.operation.lower()+'-'+digest(version)[:12]
    def details(node):
        if isinstance(node,dict):
            if node.get('type')=='input_image':node['detail']=route.image_detail
            elif node.get('type')=='image_url' and isinstance(node.get('image_url'),dict):node['image_url']['detail']=route.image_detail
            for child in list(node.values()):details(child)
        elif isinstance(node,list):
            for child in node:details(child)
    details(value)
    return value


def new_event(context,route,key,shape,environment,project='',masked=''):
    return AIUsageEvent(request_id=str(uuid.uuid4()),environment=environment,openai_project_id=project,api_key_id_masked=masked,
        user_id=identifier(context.user_id),flow_id=identifier(context.flow_id),campaign_id=identifier(context.campaign_id),
        operation_id=identifier(context.operation_id),
        candidate_id=identifier(context.candidate_id),source_id=identifier(context.source_id),variant_id=identifier(context.variant_id),
        source_checksum=context.source_checksum,operation_type=route.operation,model=route.primary_model,
        execution_mode=context.execution_mode,budget_bucket=context.budget_bucket,request_hash=key,image_count=shape['image_count'],image_detail=shape['image_detail'],
        frame_count=context.frame_count,previous_request_id=context.previous_request_id,retry_reason=context.retry_reason,
        changed_parameters=context.changed_parameters or {},reserved_cost_usd=Decimal(0),cache_hit=False)


async def reserve(context,route,payload,endpoint):
    environment=settings.ai_environment.lower();shape=input_shape(payload)
    key=digest({'owner':str(context.user_id),'endpoint':endpoint,'kind':context.cache_kind,'version':context.cache_version,
        'operation':route.operation,'body':payload})
    owner=environment+':'+str(context.user_id)
    error=None;cached_body=None;event=None;auth=None
    async with SessionMaker() as session:
        await lock_environment(session,environment)
        cached=await session.scalar(select(AIAnalysisCache).where(AIAnalysisCache.owner_key==owner,
            AIAnalysisCache.kind==context.cache_kind,AIAnalysisCache.cache_key==key).with_for_update())
        event=new_event(context,route,key,shape,environment)
        valid=bool(cached and cached.status=='READY' and (not cached.expires_at or utc(cached.expires_at)>utcnow()))
        if valid and not context.force_recheck:
            event.cache_hit=True;event.status='CACHE_HIT';event.finished_at=utcnow();event.estimated_cost_usd=Decimal(0)
            event.input_tokens=event.cached_input_tokens=event.output_tokens=event.audio_input_tokens=event.audio_output_tokens=0
            event.previous_request_id=cached.request_id;cached_body=cached.value_json
        else:
            try:
                if not identifier(context.user_id):raise AIControlError('AI_SCOPE_REQUIRED')
                auth=credentials();event.openai_project_id=auth[1];event.api_key_id_masked=auth[3]
                if context.execution_mode=='BATCH' and not settings.ai_batch_enabled:raise AIControlError('AI_BATCH_DISABLED')
                if cached and cached.status=='PENDING':
                    pending_error=AIControlError('AI_REQUEST_IN_PROGRESS');pending_error.request_id=cached.request_id
                    raise pending_error
                previous=await session.scalar(select(AIUsageEvent).where(AIUsageEvent.environment==environment,
                    AIUsageEvent.user_id==identifier(context.user_id),AIUsageEvent.request_hash==key,
                    AIUsageEvent.status.in_(['FAILED','UNKNOWN'])).order_by(AIUsageEvent.started_at.desc()).limit(1))
                if previous and not context.force_recheck:
                    allowed=(context.previous_request_id==previous.request_id and bool(context.changed_parameters)
                        and context.retry_reason in {'NETWORK_TIMEOUT','HTTP_5XX','JSON_REPAIR','LOW_CONFIDENCE_ESCALATION'}
                        and previous.attempt_number<3)
                    if not allowed:raise AIControlError('DUPLICATE_RETRY_BLOCKED')
                    event.attempt_number=previous.attempt_number+1
                if context.previous_request_id:
                    parent=await session.scalar(select(AIUsageEvent).where(AIUsageEvent.request_id==context.previous_request_id,
                        AIUsageEvent.environment==environment,AIUsageEvent.user_id==identifier(context.user_id)))
                    if not parent or not context.changed_parameters or parent.attempt_number>=3:
                        raise AIControlError('DUPLICATE_RETRY_BLOCKED')
                    event.attempt_number=parent.attempt_number+1
                await AIBudgetManager().enforce(session,context,route,event,payload)
                if not cached:
                    cached=AIAnalysisCache(owner_key=owner,kind=context.cache_kind,cache_key=key,version=context.cache_version)
                    session.add(cached)
                cached.status='PENDING';cached.value_json={};cached.request_id=event.request_id
                ttl=context.ttl_seconds if context.ttl_seconds is not None else TTL.get(context.cache_kind,86400)
                cached.expires_at=utcnow()+timedelta(seconds=ttl) if ttl else None
                event.status='RESERVED'
            except AIControlError as exc:
                exc.budget_bucket=context.budget_bucket
                error=exc;event.status='BLOCKED';event.error_code=exc.code;event.finished_at=utcnow()
                event.estimated_cost_usd=Decimal(0);event.reserved_cost_usd=Decimal(0)
        session.add(event);await session.commit()
        ident=event.id;request_id=event.request_id
    if error:
        error.request_id=getattr(error,'request_id',None) or request_id;last_request_id.set(request_id)
        raise error
    return ident,request_id,cached_body,auth


async def cache_result(request_id,body,*,success):
    async with SessionMaker() as session:
        cached=await session.scalar(select(AIAnalysisCache).where(AIAnalysisCache.request_id==request_id).with_for_update())
        if cached:cached.status='READY' if success else 'FAILED';cached.value_json=body if success else {}
        await session.commit()


async def record_external_cache_hit(operation,context,cache_key):
    """Existing validated file/analysis caches remain visible in the same ledger."""
    route=AIModelRouter().route(operation)
    event=new_event(context,route,digest(cache_key),{'image_count':0,'image_detail':None},settings.ai_environment)
    event.cache_hit=True;event.status='CACHE_HIT';event.finished_at=utcnow();event.estimated_cost_usd=Decimal(0)
    event.input_tokens=event.cached_input_tokens=event.output_tokens=event.audio_input_tokens=event.audio_output_tokens=0
    async with SessionMaker() as session:session.add(event);await session.commit()
    from app.services.production_operations import enabled
    if enabled() and context.operation_id:
        from app.services.resource_ledger import reserve
        resource='OPENAI_AUDIO' if route.operation=='AUDIO_ANALYSIS' else 'OPENAI_VISION' if route.operation in {'VIDEO_GATE','FINAL_QA','VIDEO_GATE_ESCALATION','THUMBNAIL_CLASSIFICATION'} else 'OPENAI_TEXT'
        await reserve(context.operation_id,resource,'AI',{},dedup_key='ai-cache:'+event.request_id,
            cache_hit=True,provider='openai',method=route.operation)


async def invalidate_response(code='INVALID_JSON'):
    request_id=last_request_id.get()
    if not request_id:return
    async with SessionMaker() as session:
        event=await session.scalar(select(AIUsageEvent).where(AIUsageEvent.request_id==request_id).with_for_update())
        if event and event.cache_hit and event.previous_request_id:
            request_id=event.previous_request_id
            event=await session.scalar(select(AIUsageEvent).where(AIUsageEvent.request_id==request_id).with_for_update())
        if event:event.status='FAILED';event.error_code=code
        await session.commit()
    await cache_result(request_id,{},success=False)


async def transport_request(endpoint,payload,auth,timeout):
    from app.services.ai_policy import require_paid_ai_allowed
    require_paid_ai_allowed()
    async with httpx.AsyncClient(timeout=timeout) as client:
        return await client.post('https://api.openai.com'+endpoint,
            headers=provider_headers(auth),json=payload)


def failure_code(status,body):
    error=body.get('error') if isinstance(body,dict) else None
    code=error.get('code') if isinstance(error,dict) else None
    if status==429:return 'AI_QUOTA_EXHAUSTED' if code in {'insufficient_quota','credit_balance_exhausted','billing_hard_limit_reached'} else 'AI_RATE_LIMITED'
    return {401:'AI_AUTH_REQUIRED',403:'AI_ACCESS_DENIED'}.get(status,'AI_SERVICE_UNAVAILABLE' if status>=500 else 'AI_REQUEST_REJECTED')


async def request(operation,payload,*,endpoint='/v1/responses',context=None,escalation=False):
    from app.services.ai_policy import require_paid_ai_allowed
    require_paid_ai_allowed(context)
    if endpoint not in {'/v1/responses','/v1/chat/completions'}:raise ValueError('Unsupported AI endpoint')
    context=context or ai_context.get()
    context=await production_context(operation,context)
    if context.urgent and context.execution_mode=='BATCH':context=replace(context,execution_mode='REALTIME')
    route=AIModelRouter().route(operation,escalation=escalation)
    # Audio hearing is not one of the supported background Batch operations.
    if route.operation=='AUDIO_ANALYSIS' and context.execution_mode=='BATCH':
        context=replace(context,execution_mode='REALTIME')
    payload=shaped_payload(payload,route,context.cache_version)
    for attempt in range(3):
        ident,request_id,cached,auth=await reserve(context,route,payload,endpoint)
        last_request_id.set(request_id)
        if cached is not None:
            from app.services.production_operations import enabled
            if enabled() and context.operation_id:
                from app.services.resource_ledger import reserve as resource_reserve
                resource='OPENAI_AUDIO' if route.operation=='AUDIO_ANALYSIS' else 'OPENAI_VISION' if input_shape(payload)['image_count'] else 'OPENAI_TEXT'
                await resource_reserve(context.operation_id,resource,'AI',{},dedup_key='ai-response-cache:'+request_id,
                    cache_hit=True,provider='openai',method=route.operation)
            return cached
        if context.execution_mode=='BATCH':
            from app.services.ai_batch import enqueue
            await enqueue(ident,request_id,payload,endpoint,context)
            error=AIControlError('AI_BATCH_PENDING');error.request_id=request_id
            raise error
        timeout=min(180,settings.ai_request_timeout_seconds*(1+attempt*.5))
        try:
            response=await transport_request(endpoint,payload,auth,timeout)
        except httpx.HTTPError:
            code='AI_CONNECTION_ERROR'
            await settle(ident,None,status='FAILED',error_code=code)
            await cache_result(request_id,{},success=False)
            if attempt==2:raise AIControlError(code,'ИИ-сервис временно недоступен. Повторы ограничены.') from None
            context=replace(context,previous_request_id=request_id,retry_reason='NETWORK_TIMEOUT',
                changed_parameters={'timeoutSeconds':min(180,settings.ai_request_timeout_seconds*(1+(attempt+1)*.5))})
            await asyncio.sleep(min(2**attempt,4))
            continue
        try:body=response.json()
        except ValueError:body={}
        provider_id=response.headers.get('x-request-id') or (body.get('id') if isinstance(body,dict) else None)
        if response.status_code>=400:
            code=failure_code(response.status_code,body)
            await settle(ident,body,status='FAILED',error_code=code,provider_request_id=provider_id)
            await cache_result(request_id,{},success=False)
            if response.status_code>=500 and attempt<2:
                context=replace(context,previous_request_id=request_id,retry_reason='HTTP_5XX',changed_parameters={'timeoutSeconds':timeout+30})
                await asyncio.sleep(min(2**attempt,4))
                continue
            raise AIControlError(code,'ИИ-сервис отклонил запрос. Проверьте подключение и доступные лимиты.')
        await settle(ident,body,status='SUCCEEDED',provider_request_id=provider_id)
        await cache_result(request_id,body,success=True)
        return body


async def production_context(name,context):
    """A forgotten caller scope cannot bypass a running autopilot's hard ceiling."""
    from app.services.production_operations import enabled
    if not enabled() or not context.flow_id or name=='autopilot_strategy':return context
    from app.db.auto_creative_models import CreativeFlow
    from app.db.resource_models import AutoCreativeProductionOperation
    from app.services.autopilot_config import is_autopilot
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,identifier(context.flow_id))
        if not flow or flow.user_id!=identifier(context.user_id):raise AIControlError('AI_SCOPE_REQUIRED')
        if not is_autopilot(flow):return context
        operation=await session.get(AutoCreativeProductionOperation,identifier(context.operation_id)) if context.operation_id else await session.scalar(
            select(AutoCreativeProductionOperation).where(AutoCreativeProductionOperation.flow_id==flow.id,AutoCreativeProductionOperation.active_slot.is_(True)))
        if not operation or operation.flow_id!=flow.id or operation.user_id!=flow.user_id:
            raise AIControlError('PRODUCTION_OPERATION_REQUIRED','Сначала запустите ограниченную операцию автопилота.')
        return replace(context,operation_id=operation.id)
