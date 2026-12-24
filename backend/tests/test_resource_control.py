"""Acceptance of hard caps, restart persistence and pre-I/O budget enforcement."""
import asyncio
from datetime import timedelta
from uuid import uuid4
from sqlalchemy import select
from unittest.mock import AsyncMock
import httpx
import pytest
from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import User,utcnow
from app.db.auto_creative_models import CreativeFlow
from app.db.resource_models import AutoCreativeProductionOperation as Operation,OperationResourceBudget as Budget,ResourceUsageEvent
from app.services.resource_policy import limits_for,enforce_search_budget,filter_yield,ResourceControlError
from app.services.resource_ledger import reserve


def test_ai_plan_of_fifteen_never_executes_more_than_four_backend_queries():
    plan=[{'query':'direction_'+str(n)} for n in range(15)]
    assert len(enforce_search_budget(plan,{'max_search_queries':4}))==4
    assert len(enforce_search_budget(plan,{'max_search_queries':4,'used_search_queries':3}))==1


def test_query_permutations_and_exact_duplicates_are_not_new_directions():
    result=enforce_search_budget(['  Best FOOTBALL goals','football best goals','tennis match point','tennis match point'],{'max_search_queries':4})
    assert len(result)==2


def test_122_unique_one_metadata_pass_is_filter_collapse():
    assert filter_yield(1,122)['status']=='FILTER_COLLAPSE'
    assert filter_yield(0,0)['status']=='FILTER_COLLAPSE'
    assert filter_yield(10,100)['status']=='NORMAL'


async def operation(auth_client,*,provider_requests=2,profiles=None):
    async with SessionMaker() as session:
        owner=await session.scalar(select(User.id))
        flow=CreativeFlow(user_id=owner,name='Resource test',settings_json={})
        session.add(flow);await session.flush()
        op=Operation(flow_id=flow.id,user_id=owner,idempotency_key=str(uuid4()),deficit_version='v1',strategy_version='v1',
            goal_ready_creatives=3,goal_pass_sources=1,status='SEARCHING',expires_at=utcnow()+timedelta(minutes=30),metadata_json={},progress_json={})
        session.add(op);await session.flush()
        limits=profiles or limits_for()
        limits['YOUTUBE']['max_provider_requests']=provider_requests
        for kind,values in limits.items():session.add(Budget(operation_id=op.id,kind=kind,limits_json=values,used_json={}))
        await session.commit();return op.id


async def test_reservations_survive_new_sessions_and_refuse_the_next_external_call(auth_client):
    ident=await operation(auth_client,provider_requests=2)
    for n in range(2):await reserve(ident,'YOUTUBE_API','YOUTUBE',{'provider_requests':1},dedup_key=str(n))
    with pytest.raises(ResourceControlError):await reserve(ident,'YOUTUBE_API','YOUTUBE',{'provider_requests':1},dedup_key='third')
    async with SessionMaker() as s:
        op=await s.get(Operation,ident)
        budget=await s.scalar(select(Budget).where(Budget.operation_id==ident,Budget.kind=='YOUTUBE'))
        assert op.status=='BUDGET_EXHAUSTED' and budget.used_json['used_provider_requests']==2


async def test_concurrent_workers_cannot_overdraw_the_operation(auth_client):
    ident=await operation(auth_client,provider_requests=2)
    results=await asyncio.gather(*[reserve(ident,'YOUTUBE_API','YOUTUBE',{'provider_requests':1},dedup_key=str(n)) for n in range(10)],return_exceptions=True)
    assert sum(isinstance(row,tuple) for row in results)==2
    assert all(isinstance(row,(tuple,ResourceControlError)) for row in results)


async def test_same_reservation_intent_is_not_charged_twice(auth_client):
    ident=await operation(auth_client)
    first=await reserve(ident,'PREVIEW_RENDER','PROCESSING',{'previews':1},dedup_key='preview:1')
    second=await reserve(ident,'PREVIEW_RENDER','PROCESSING',{'previews':1},dedup_key='preview:1')
    assert first[0]==second[0] and first[1] and not second[1]


async def test_provider_budget_zero_blocks_before_http_transport(auth_client,monkeypatch):
    from app.services.creative_mining_provider import YouTubeProvider
    monkeypatch.setattr(settings,'autocreative_resource_control_enabled',True)
    ident=await operation(auth_client,provider_requests=0)
    transport=AsyncMock(side_effect=AssertionError('No network is allowed'))
    with pytest.raises(ResourceControlError):
        await YouTubeProvider('fixture',operation_id=ident,transport=httpx.MockTransport(transport))._get('search',{'q':'forest snow'})
    transport.assert_not_awaited()


async def test_provider_cache_hits_do_not_charge_network_or_quota(auth_client):
    ident=await operation(auth_client,provider_requests=0)
    await reserve(ident,'YOUTUBE_API','YOUTUBE',{},cache_hit=True,method='search.list',dedup_key='cache')
    async with SessionMaker() as s:
        budget=await s.scalar(select(Budget).where(Budget.operation_id==ident,Budget.kind=='YOUTUBE'))
        event=await s.scalar(select(ResourceUsageEvent).where(ResourceUsageEvent.operation_id==ident))
        assert budget.used_json=={} and event.cache_hit and event.request_count==0 and event.quota_units==0


async def bounded_flow(client,monkeypatch):
    from test_autopilot_contract import setup
    from app.services.autopilot_config import configuration,state,update_state,legacy_settings,strategy_hash
    from app.schemas.autopilot import CampaignProfile
    from uuid import UUID
    _,data=await setup(client,monkeypatch)
    monkeypatch.setattr(settings,'autocreative_resource_control_enabled',True)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,UUID(data['id']))
        cfg=configuration(flow)
        cfg.publishing=cfg.publishing.model_copy(update={'mode':'PREVIEW_ONLY','preview_count':3,'account_ids':[]})
        cfg.strategy=cfg.strategy.model_copy(update={'source_language':'es'})
        flow.settings_json=legacy_settings(cfg,CampaignProfile.model_validate(state(flow)['campaignSnapshot']),flow.settings_json)
        flow.status='ACTIVE';update_state(flow,confirmedStrategyHash=strategy_hash(cfg))
        await session.commit();return flow.id


async def test_storage_failure_creates_one_blocked_operation_and_zero_external_requests(auth_client,monkeypatch):
    from app.services import resource_preflight,resource_discovery
    ident=await bounded_flow(auth_client,monkeypatch)
    monkeypatch.setattr(resource_preflight,'storage_health',lambda *args:{'passed':False,'code':'INSUFFICIENT_SPACE','message':'Недостаточно места'})
    network=AsyncMock(side_effect=AssertionError('No paid work before successful preflight'))
    monkeypatch.setattr(httpx.AsyncClient,'get',network)
    for tick in range(10):
        async with SessionMaker() as session:
            flow=await session.get(CreativeFlow,ident)
            await resource_discovery.discover(session,flow)
    async with SessionMaker() as session:
        rows=list(await session.scalars(select(Operation).where(Operation.flow_id==ident)))
        assert len(rows)==1 and rows[0].status=='INFRASTRUCTURE_BLOCKED'
        events=list(await session.scalars(select(ResourceUsageEvent).where(ResourceUsageEvent.operation_id==rows[0].id)))
        assert events==[]
    network.assert_not_awaited()


async def test_filter_collapse_122_to_one_stops_before_ai_and_does_not_repeat(auth_client,monkeypatch):
    from app.db.models import CreativeCandidate
    from app.db.auto_creative_models import FlowItem
    from app.services import production_operations,resource_discovery,autopilot_discovery
    from app.services.creative_search import brief_for
    ident=await bounded_flow(auth_client,monkeypatch)
    model=AsyncMock(side_effect=AssertionError('Collapse must stop before AI'))
    monkeypatch.setattr(autopilot_discovery,'rank_batch',model)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,ident)
        op,_=await production_operations.start(session,flow);rows=[]
        for n in range(122):
            c=CreativeCandidate(user_id=flow.user_id,provider='youtube',provider_reference_id=str(n),url='https://example.invalid/'+str(n),
                title='Saved candidate '+str(n),duration_seconds=30,metadata_json={'language':'es' if n==0 else 'en'})
            session.add(c);await session.flush()
            item=FlowItem(creative_flow_id=flow.id,candidate_id=c.id,kind='IDEA',dedup_key='candidate:'+str(n),data_json={})
            session.add(item);await session.flush();rows.append((item,c))
        await session.commit()
        await resource_discovery.process_candidates(session,flow,op,rows,brief_for(flow),from_reserve=True)
        assert op.status=='FILTER_COLLAPSE' and op.metadata_json['filterYield']['rate']==pytest.approx(1/122)
        for _ in range(10):assert await production_operations.admit_discovery(session,flow) is None
        assert len(list(await session.scalars(select(Operation).where(Operation.flow_id==ident))))==1
    model.assert_not_awaited()


async def test_bounded_discovery_uses_two_searches_one_metadata_batch_then_stops(auth_client,monkeypatch):
    from app.schemas.creative_search import SearchQueryPlan
    from app.services import resource_preflight,resource_search_cache,resource_discovery,production_operations
    ident=await bounded_flow(auth_client,monkeypatch)
    monkeypatch.setattr(resource_preflight,'check',AsyncMock(return_value={'passed':True}))
    plan=SearchQueryPlan(queries=[{'kind':['DIRECT','FORMAT','EMOTION'][n%3],'query':'direction_'+str(n)} for n in range(15)])
    monkeypatch.setattr(resource_search_cache,'query_plan',AsyncMock(return_value=(plan,True)))
    calls=[]
    async def transport(request):
        endpoint=request.url.path.split('/')[-1];calls.append(endpoint)
        if endpoint=='search':
            group=len(calls)-1
            return httpx.Response(200,json={'items':[{'id':{'videoId':f'v{group:02d}{n:08d}'}} for n in range(25)]})
        assert endpoint=='videos'
        return httpx.Response(200,json={'items':[{'id':video_id,'snippet':{'title':'Scenery','description':'','defaultAudioLanguage':'en'},
            'contentDetails':{'duration':'PT30S'},'statistics':{},'status':{'license':'creativeCommon'}}
            for video_id in request.url.params['id'].split(',')]})
    original=httpx.AsyncClient.__init__
    def client_init(self,*args,**kwargs):kwargs['transport']=httpx.MockTransport(transport);original(self,*args,**kwargs)
    monkeypatch.setattr(httpx.AsyncClient,'__init__',client_init)
    monkeypatch.setattr(settings,'youtube_api_key','fixture')
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,ident)
        await resource_discovery.discover(session,flow)
        assert calls==['search','search','videos']
        op=await session.scalar(select(Operation).where(Operation.flow_id==ident))
        await session.refresh(op)
        assert op.status=='FILTER_COLLAPSE'
        for _ in range(10):assert await production_operations.admit_discovery(session,flow) is None
        yt=await session.scalar(select(Budget).where(Budget.operation_id==op.id,Budget.kind=='YOUTUBE'))
        assert yt.used_json['used_search_cycles']==1 and yt.used_json['used_search_queries']==2
        assert yt.used_json['used_provider_requests']==3
    assert len(calls)==3


async def test_ai_operation_budget_enforced_atomically_before_third_transport(auth_client,monkeypatch):
    from decimal import Decimal
    from pydantic import SecretStr
    from app.db.ai_models import AIPriceProfile,AIUsageEvent
    from app.services import ai_gateway
    from app.services.ai_policy import AIContext,AIControlError
    ident=await operation(auth_client)
    for key,value in {'autocreative_resource_control_enabled':True,'ai_requests_enabled':True,'ai_allow_shared_credentials':True,
        'openai_api_key':SecretStr('offline-fixture'),'ai_daily_budget_usd':10.,'ai_daily_request_limit':20,
        'creative_text_model':'offline-model','ai_environment':'development','ai_model_routes_json':'{}'}.items():monkeypatch.setattr(settings,key,value)
    async with SessionMaker() as session:
        op=await session.get(Operation,ident)
        context=AIContext(user_id=op.user_id,flow_id=op.flow_id,operation_id=op.id)
        session.add(AIPriceProfile(provider='openai',model='offline-model',input_price=Decimal('1'),cached_input_price=Decimal('.1'),output_price=Decimal('2')))
        await session.commit()
    async def transport(*args):
        return httpx.Response(200,json={'id':'fixture','output':[],'usage':{
            'input_tokens':42,'output_tokens':10,'input_tokens_details':{'cached_tokens':0}}})
    network=AsyncMock(side_effect=transport);monkeypatch.setattr(ai_gateway,'transport_request',network)
    for n in range(2):
        await ai_gateway.request('SEARCH_QUERY_GENERATION',{'input':[{'role':'user','content':'fixture '+str(n)}]},context=context)
    with pytest.raises(AIControlError):
        await ai_gateway.request('SEARCH_QUERY_GENERATION',{'input':[{'role':'user','content':'fixture third'}]},context=context)
    assert network.await_count==2
    async with SessionMaker() as session:
        budget=await session.scalar(select(Budget).where(Budget.operation_id==ident,Budget.kind=='AI'))
        assert budget.used_json['used_ai_requests']==2 and budget.used_json['used_input_tokens']==84
        op=await session.get(Operation,ident);assert op.status=='BUDGET_EXHAUSTED'
        events=list(await session.scalars(select(AIUsageEvent).where(AIUsageEvent.operation_id==ident)))
        assert len(events)==3 and sum(row.status=='BLOCKED' for row in events)==1


def test_full_buffer_and_reserve_coverage_do_not_create_more_demand():
    from app.services.content_buffer import ContentBufferPlanner
    planner=ContentBufferPlanner()
    full=planner.plan(account_count=10,posts_per_day=3,buffer_days=5,ready_publications=70,
        scheduled_publications=60,in_progress_publications=20)
    assert full.required_publications==150 and full.missing_publications==0 and not full.search_required
    short=planner.plan(account_count=10,posts_per_day=3,buffer_days=5,ready_publications=70,
        scheduled_publications=54,in_progress_publications=20)
    assert short.missing_publications==6 and short.target_variants==6
    reserve=planner.plan(account_count=3,posts_per_day=3,buffer_days=5,ready_publications=10,
        scheduled_publications=25,in_progress_publications=6,usable_ready_variants=2,usable_candidate_reserve=2)
    assert reserve.missing_publications==0 and not reserve.search_required


async def test_settlement_overrun_stops_next_request_and_is_not_silently_accepted(auth_client):
    from app.services.resource_ledger import settle
    ident=await operation(auth_client)
    event,_=await reserve(ident,'SOURCE_DOWNLOAD','PROCESSING',{'downloads':1,'download_bytes':10},dedup_key='bytes')
    await settle(event,measured={'download_bytes':2*1024**3})
    async with SessionMaker() as session:
        op=await session.get(Operation,ident)
        assert op.status=='BUDGET_EXHAUSTED' and op.stop_reason=='RESOURCE_RESERVATION_EXCEEDED'
    with pytest.raises(ResourceControlError):await reserve(ident,'YOUTUBE_API','YOUTUBE',{'provider_requests':1})


async def test_one_active_operation_is_idempotent_including_stopped_states(auth_client,monkeypatch):
    from app.services.production_operations import start,pause,cancel
    ident=await bounded_flow(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,ident)
        first,created=await start(session,flow);assert created
        first_id=first.id;await pause(session,first);await session.commit()
    for _ in range(10):
        async with SessionMaker() as session:
            flow=await session.get(CreativeFlow,ident);same,created=await start(session,flow)
            assert not created and same.id==first_id and same.status=='PAUSED'
    response=await auth_client.get(f'/auto-creatives/operations/{first_id}/budgets')
    assert response.status_code==200 and set(response.json())=={'YOUTUBE','AI','PROCESSING'}
    assert (await auth_client.get('/auto-creatives/operations/'+str(uuid4())+'/budgets')).status_code==404
    assert (await auth_client.get('/admin/resource-usage')).status_code==403


async def test_resume_preserves_used_budget_and_only_wakes_its_own_jobs(auth_client,monkeypatch):
    from app.services import production_operations as ops,resource_preflight
    from app.db.auto_creative_models import CreativeFlowJob
    from app.schemas.resource_control import OperationResume
    ident=await bounded_flow(auth_client,monkeypatch)
    monkeypatch.setattr(resource_preflight,'check',AsyncMock(return_value={'passed':True}))
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,ident);op,_=await ops.start(session,flow)
        op.status='PAUSED'
        budget=await session.get(Budget,op.youtube_budget_id);budget.used_json={'used_provider_requests':2}
        one=CreativeFlowJob(creative_flow_id=ident,operation_id=op.id,key='ours',stage='VIDEO_ANALYSIS',status='DEFERRED')
        other=CreativeFlowJob(creative_flow_id=ident,key='legacy',stage='VIDEO_ANALYSIS',status='DEFERRED')
        session.add_all([one,other]);await session.commit()
        await ops.resume(session,flow,op,OperationResume());await session.commit()
        assert op.status=='PREFLIGHT' and one.status=='QUEUED' and other.status=='DEFERRED'
        assert budget.used_json['used_provider_requests']==2


async def test_candidate_reserve_is_used_without_new_provider_search(auth_client,monkeypatch):
    from app.services import resource_discovery,resource_preflight,production_operations as ops
    from app.db.models import CreativeCandidate
    from app.services.auto_creatives import attach_idea
    from app.services.resource_reserve import remember
    ident=await bounded_flow(auth_client,monkeypatch)
    monkeypatch.setattr(resource_preflight,'check',AsyncMock(return_value={'passed':True}))
    consumer=AsyncMock();monkeypatch.setattr(resource_discovery,'process_candidates',consumer)
    external=AsyncMock(side_effect=AssertionError('Reserve must precede external search'))
    monkeypatch.setattr(httpx.AsyncClient,'get',external)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,ident);op,_=await ops.start(session,flow)
        candidate=CreativeCandidate(user_id=flow.user_id,provider='youtube',provider_reference_id='cache-id',
            url='https://example.invalid/saved',title='Saved scenery',duration_seconds=30,metadata_json={'language':'es'})
        session.add(candidate);await session.flush();await attach_idea(session,flow,candidate)
        await remember(session,flow,candidate,operation_id=op.id);await session.commit()
        await resource_discovery.discover(session,flow)
        assert consumer.await_count==1 and consumer.call_args.kwargs['from_reserve']
    external.assert_not_awaited()


async def test_full_buffer_stops_before_preflight_search_or_ai(auth_client,monkeypatch):
    from app.services import autopilot_views,production_operations,resource_discovery,resource_preflight
    ident=await bounded_flow(auth_client,monkeypatch)
    monkeypatch.setattr(autopilot_views,'buffer_state',AsyncMock(return_value={'missingCount':0}))
    blocked=AsyncMock(side_effect=AssertionError('No paid work or downloader probe for a full buffer'))
    monkeypatch.setattr(resource_preflight,'check',blocked)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,ident)
        for _ in range(10):await resource_discovery.discover(session,flow)
        assert not list(await session.scalars(select(Operation).where(Operation.flow_id==ident)))
    blocked.assert_not_awaited()


async def test_cancel_does_not_create_new_automatic_operations(auth_client,monkeypatch):
    from app.services import production_operations as ops
    ident=await bounded_flow(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,ident);op,_=await ops.start(session,flow)
        await ops.cancel(session,op);await session.commit()
        from app.services.autopilot_config import update_state
        update_state(flow,productionGeneration=100)
        for _ in range(10):
            same,created=await ops.start(session,flow,automatic=True)
            assert not created and same.id==op.id and same.status=='CANCELLED'


async def test_scoped_circuit_breaker_stops_the_third_provider_request(auth_client,monkeypatch):
    from app.db.resource_models import ResourceCircuitBreaker
    monkeypatch.setattr(settings,'autocreative_resource_burst_limit',2)
    ident=await operation(auth_client,provider_requests=5)
    for n in range(2):await reserve(ident,'YOUTUBE_API','YOUTUBE',{'provider_requests':1},dedup_key=str(n))
    with pytest.raises(ResourceControlError) as caught:await reserve(ident,'YOUTUBE_API','YOUTUBE',{'provider_requests':1},dedup_key='third')
    assert caught.value.code=='RESOURCE_CIRCUIT_BREAKER_OPEN'
    async with SessionMaker() as session:
        breaker=await session.scalar(select(ResourceCircuitBreaker))
        assert breaker.status=='OPEN' and breaker.scope_key=='resource:YOUTUBE_API'
        budget=await session.scalar(select(Budget).where(Budget.operation_id==ident,Budget.kind=='YOUTUBE'))
        assert budget.used_json['used_provider_requests']==2


async def test_stopped_operation_reuses_analysis_cache_without_spend_or_resume(auth_client,monkeypatch):
    from app.services.ai_cache import AnalysisCache
    from app.services.ai_policy import scoped_context
    monkeypatch.setattr(settings,'autocreative_resource_control_enabled',True)
    ident=await operation(auth_client)
    async with SessionMaker() as session:
        op=await session.get(Operation,ident);op.status='NEEDS_ATTENTION';owner=op.user_id;flow=op.flow_id;await session.commit()
    cache=AnalysisCache('source_analysis','fixture-v1',owner=owner)
    await cache.put({'checksum':'fixture'},{'scene':'cached'})
    with scoped_context(user_id=owner,flow_id=flow,operation_id=ident,allow_paid_ai_calls=False):
        assert await cache.get({'checksum':'fixture'})=={'scene':'cached'}
    async with SessionMaker() as session:
        op=await session.get(Operation,ident);assert op.status=='NEEDS_ATTENTION'
        budget=await session.scalar(select(Budget).where(Budget.operation_id==ident,Budget.kind=='AI'));assert budget.used_json=={}
        events=list(await session.scalars(select(ResourceUsageEvent).where(ResourceUsageEvent.operation_id==ident)))
        assert len(events)==1 and events[0].cache_hit and events[0].request_count==0


async def test_local_sports_plans_are_diverse_cached_and_never_call_ai(auth_client,monkeypatch,tmp_path):
    from app.services import local_montage,ai_gateway
    from app.services.ai_cache import file_checksum
    from app.services.ai_policy import scoped_context
    from app.services.creative_timeline import validate_timeline
    monkeypatch.setattr(settings,'autocreative_resource_control_enabled',True)
    ident=await operation(auth_client)
    async with SessionMaker() as session:
        op=await session.get(Operation,ident);owner=op.user_id;flow=op.flow_id
    source=tmp_path/'already-downloaded.mp4';source.write_bytes(b'local cached source bytes')
    checksum=await file_checksum(source)
    catalog=[{'scene_id':n+1,'start':n*5.,'end':(n+1)*5.,'scene_type':'ACTION' if n%5<3 else 'REACTION',
        'classificationSource':'ai','confidence':.95,'summary':'Saved sports episode','score':.8,'reaction_score':.8} for n in range(20)]
    features={'complete':True,'hasAudio':False,'phraseBoundaries':[0,100]}
    audio=AsyncMock(return_value=features);monkeypatch.setattr(local_montage,'analyze_audio',audio)
    forbidden=AsyncMock(side_effect=AssertionError('No paid planner or frame analysis'))
    monkeypatch.setattr(ai_gateway,'transport_request',forbidden)
    payload={'productionOperationId':str(ident),'count':3,'minSeconds':15,'maxSeconds':25,'language':'ru','platform':'instagram',
        'autopilot':{'sourceGate':{'video_analyzed':True,'sampling_complete':True,'checksum':checksum,'content_type':'SPORTS_ACTION'},
        'design':{'captionStyle':'NONE','normalizeAudio':True,'preserveOriginalAudio':False,'previewHeight':960,'hookText':False}}}
    with scoped_context(user_id=owner,flow_id=flow,operation_id=ident):
        plans,facts=await local_montage.generate(source,catalog,[],100,uuid4(),owner,payload,speech_checked=True,has_audio=False,step=AsyncMock())
        assert len(plans)==3 and facts['paidPlannerCalls']==0
        assert len({p['segments'][0]['start'] for p in plans})==3
        assert all(not validate_timeline(p,100,[],features)['errors'] and not p['diversityErrors'] for p in plans)
        reused_asset=uuid4()
        reused,_=await local_montage.generate(source,catalog,[],100,reused_asset,owner,payload,speech_checked=True,has_audio=False,step=AsyncMock())
        assert [p['segments'] for p in reused]==[p['segments'] for p in plans]
        assert all(p['assetId']==str(reused_asset) and all(s['assetId']==str(reused_asset) for s in p['sceneSequence']) for p in reused)
    assert audio.await_count==1
    forbidden.assert_not_awaited()


async def test_gateway_cannot_buy_autopilot_work_without_production_scope(auth_client,monkeypatch):
    from app.services import ai_gateway,production_operations
    from app.services.ai_policy import AIContext,AIControlError
    ident=await bounded_flow(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,ident);context=AIContext(user_id=flow.user_id,flow_id=flow.id)
        with pytest.raises(AIControlError) as caught:await ai_gateway.production_context('VIDEO_GATE',context)
        assert caught.value.code=='PRODUCTION_OPERATION_REQUIRED'
        assert (await ai_gateway.production_context('autopilot_strategy',context)).operation_id is None
        operation,_=await production_operations.start(session,flow);await session.commit()
        assert (await ai_gateway.production_context('VIDEO_GATE',context)).operation_id==operation.id


async def test_unmetered_paid_voiceover_is_blocked_before_http(monkeypatch,tmp_path):
    from app.services import tts
    from app.services.ai_policy import AIControlError,scoped_context
    monkeypatch.setattr(settings,'autocreative_resource_control_enabled',True)
    network=AsyncMock(side_effect=AssertionError('Paid voiceover is not authorized by an unmetered provider'))
    monkeypatch.setattr(httpx.AsyncClient,'post',network)
    with scoped_context(operation_id=uuid4()):
        with pytest.raises(AIControlError) as caught:await tts._elevenlabs('fixture','fixture',tmp_path/'voice.mp3')
        assert caught.value.code=='UNMETERED_AI_PROVIDER_BLOCKED'
        with pytest.raises(AIControlError):await tts._yandex('fixture','fixture',tmp_path/'voice.mp3')
    network.assert_not_awaited()


async def test_three_spent_operations_without_preview_open_flow_breaker(auth_client):
    ident=await operation(auth_client,provider_requests=5)
    async with SessionMaker() as session:
        current=await session.get(Operation,ident)
        for n in range(3):
            old=uuid4()
            await session.execute(Operation.__table__.insert().values(id=old,flow_id=current.flow_id,user_id=current.user_id,
                idempotency_key='previous-'+str(n),deficit_version='v1',strategy_version=current.strategy_version,
                active_slot=None,status='CANCELLED',goal_ready_creatives=3,goal_pass_sources=1,
                finished_at=utcnow(),expires_at=utcnow(),progress_json={'new_previews':0},metadata_json={}))
            session.add(ResourceUsageEvent(operation_id=old,flow_id=current.flow_id,user_id=current.user_id,
                resource_type='YOUTUBE_API',environment=settings.ai_environment,dedup_key='previous-request',request_count=1,status='SUCCEEDED'))
        await session.commit()
    with pytest.raises(ResourceControlError) as caught:
        await reserve(ident,'YOUTUBE_API','YOUTUBE',{'provider_requests':1})
    assert caught.value.code=='RESOURCE_CIRCUIT_BREAKER_OPEN'
    async with SessionMaker() as session:
        budget=await session.scalar(select(Budget).where(Budget.operation_id==ident,Budget.kind=='YOUTUBE'))
        assert budget.used_json=={}


async def test_assisted_operation_finishes_with_real_reviewable_previews_and_no_fake_ready_creatives(auth_client,monkeypatch):
    from app.services import production_operations as ops
    from test_autopilot_preview_mode import add_preview
    from app.services.autopilot_views import buffer_state
    ident=await bounded_flow(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,ident);op,_=await ops.start(session,flow)
        for n in range(3):await add_preview(session,flow,n)
        assert await ops.complete_if_ready(session,flow,op)
        assert op.status=='COMPLETED' and op.progress_json['new_ready_creatives']==0
        assert (await ops.describe(session,op))['goalKind']=='PREVIEW'
        assert (await buffer_state(session,flow))['readyCount']==3


async def test_missing_preview_files_do_not_fill_the_calendar(auth_client,monkeypatch):
    from test_autopilot_preview_mode import add_preview
    from app.services.autopilot_views import buffer_state
    from app.services.storage import storage
    ident=await bounded_flow(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,ident)
        for n in range(3):await add_preview(session,flow,n)
        assert (await buffer_state(session,flow))['missingCount']==0
        storage.path('fixtures/preview.mp4').unlink()
        result=await buffer_state(session,flow)
        assert result['readyCount']==0 and result['missingCount']==3


async def test_auto_reuses_one_existing_preview_before_search_and_never_qa_checks_siblings_in_same_operation(auth_client,monkeypatch):
    from test_autopilot_actions import reviewed_fixture
    from app.db.auto_creative_models import FlowItem,CreativeFlowJob
    from app.services.autopilot_config import update_state
    from app.services import production_operations as ops,resource_reuse
    data=await reviewed_fixture(auth_client,monkeypatch)
    monkeypatch.setattr(settings,'autocreative_resource_control_enabled',True)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,data['flow']);item=await session.get(FlowItem,data['item'])
        update_state(flow,calibrationCompleted=10)
        item.qa_json={'status':'WARNINGS','errors':[],'warnings':['Not selected'],
            'components':{**{k:{'status':'PASS'} for k in ('technical','source','timeline','audio')},'creative':{'status':'NOT_SELECTED'}}}
        op,_=await ops.start(session,flow)
        assert await resource_reuse.ready_preview(session,flow,op)
        assert op.goal_ready_creatives==1 and op.metadata_json['goalKind']=='CREATIVE' and op.metadata_json['continuationOnly']
        assert item.stage=='CREATING' and item.data_json['forceAiQa']
        assert not await resource_reuse.ready_preview(session,flow,op)
        jobs=list(await session.scalars(select(CreativeFlowJob).where(CreativeFlowJob.operation_id==op.id)))
        assert [j.stage for j in jobs]==['ADVANCE']


async def test_missing_preview_restores_saved_plan_without_external_analysis(auth_client,monkeypatch):
    from test_autopilot_actions import reviewed_fixture
    from app.services import production_operations as ops,resource_reuse,resource_preflight,tasks,ai_gateway
    from app.services.storage import storage
    from app.db.models import StudioOutput
    from app.db.auto_creative_models import FlowItem
    data=await reviewed_fixture(auth_client,monkeypatch)
    monkeypatch.setattr(settings,'autocreative_resource_control_enabled',True)
    monkeypatch.setattr(resource_preflight,'check',AsyncMock(return_value={'passed':True}))
    queued=AsyncMock();monkeypatch.setattr(tasks,'enqueue',queued)
    paid=AsyncMock(side_effect=AssertionError('No paid analysis while restoring a preview'))
    monkeypatch.setattr(ai_gateway,'transport_request',paid)
    storage.path('fixtures/preview.mp4').unlink()
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,data['flow']);item=await session.get(FlowItem,data['item'])
        op,_=await ops.start(session,flow)
        assert await resource_reuse.missing_preview(session,flow,op)
        assert op.metadata_json['recoveryOnly'] and op.metadata_json['goalKind']=='PREVIEW'
        assert item.preview_output_id!=data['preview'] and item.stage=='CREATING'
        output=await session.get(StudioOutput,item.preview_output_id)
        assert output.metadata_json['allow_paid_ai_calls'] is False
        assert output.metadata_json['creative']['productionOperationId']==str(op.id)
        assert await session.get(StudioOutput,data['preview'])
        assert not await resource_reuse.missing_preview(session,flow,op)
    queued.assert_awaited_once();paid.assert_not_awaited()


async def test_api_start_reports_dead_queue_without_waiting_for_a_scheduler_tick(auth_client,monkeypatch):
    from app.services import resource_preflight
    from app.db.auto_creative_models import CreativeFlowJob
    ident=await bounded_flow(auth_client,monkeypatch)
    monkeypatch.setattr(resource_preflight,'check',AsyncMock(return_value={'passed':False,'code':'QUEUE_WORKER_UNAVAILABLE','message':'Очередь недоступна'}))
    first=await auth_client.post(f'/auto-creatives/flows/{ident}/operations/start',json={})
    assert first.status_code==202 and first.json()['operation']['status']=='INFRASTRUCTURE_BLOCKED'
    repeated=await auth_client.post(f'/auto-creatives/flows/{ident}/operations/start',json={})
    assert repeated.json()['operation']['id']==first.json()['operation']['id']
    async with SessionMaker() as session:
        assert not list(await session.scalars(select(CreativeFlowJob).where(CreativeFlowJob.creative_flow_id==ident)))


async def test_regular_start_and_run_now_preserve_provider_hold_and_report_dead_queue(auth_client,monkeypatch):
    from app.services import resource_preflight
    from app.services.autopilot_config import update_state,state
    ident=await bounded_flow(auth_client,monkeypatch)
    monkeypatch.setattr(resource_preflight,'check',AsyncMock(return_value={'passed':False,'code':'QUEUE_WORKER_UNAVAILABLE','message':'Очередь недоступна'}))
    until=(utcnow()+timedelta(days=1)).isoformat()
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,ident);flow.status='PAUSED';update_state(flow,providerUnavailableUntil=until);await session.commit()
    started=await auth_client.post(f'/auto-creatives/flows/{ident}/start')
    assert started.status_code==200 and started.json()['status']=='INFRASTRUCTURE_BLOCKED'
    now=await auth_client.post(f'/auto-creatives/flows/{ident}/run-now')
    assert now.status_code==202 and now.json()['status']=='INFRASTRUCTURE_BLOCKED'
    async with SessionMaker() as session:assert state(await session.get(CreativeFlow,ident))['providerUnavailableUntil']==until


async def test_new_operation_endpoint_preserves_requested_limits_on_a_draft_flow(auth_client,monkeypatch):
    from app.services import resource_preflight
    ident=await bounded_flow(auth_client,monkeypatch)
    monkeypatch.setattr(resource_preflight,'check',AsyncMock(return_value={'passed':True}))
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,ident);flow.status='DRAFT';await session.commit()
    response=await auth_client.post(f'/auto-creatives/flows/{ident}/operations/start',json={'goalReadyCreatives':2,'aiLimits':{'max_ai_requests':0}})
    assert response.status_code==202,response.text
    value=response.json()['operation']
    assert value['goalReadyCreatives']==2 and value['budgets']['AI']['limits']['max_ai_requests']==0


async def test_search_repair_cannot_bypass_the_search_cycle_limit(auth_client,monkeypatch):
    from app.services import resource_preflight,resource_search_repair,creative_search
    ident=await operation(auth_client,provider_requests=5)
    monkeypatch.setattr(resource_preflight,'check',AsyncMock(return_value={'passed':True}))
    paid=AsyncMock(side_effect=AssertionError('Repair must not buy a plan after its cycle budget is spent'))
    monkeypatch.setattr(creative_search,'ask_model',paid)
    async with SessionMaker() as session:
        op=await session.get(Operation,ident);flow=await session.get(CreativeFlow,op.flow_id)
        op.status='FILTER_COLLAPSE'
        budget=await session.scalar(select(Budget).where(Budget.operation_id==op.id,Budget.kind=='YOUTUBE'))
        op.youtube_budget_id=budget.id;budget.limits_json={**budget.limits_json,'max_search_cycles':1};budget.used_json={'used_search_cycles':1}
        await session.commit()
        with pytest.raises(ResourceControlError) as caught:await resource_search_repair.repair(session,flow,op)
        assert caught.value.code=='SEARCH_REPAIR_BUDGET_EXHAUSTED'
    paid.assert_not_awaited()


def test_resource_migration_round_trip_preserves_old_media_and_matches_models():
    import importlib.util
    from pathlib import Path
    from sqlalchemy import MetaData,create_engine,inspect,text
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from app.db.base import Base
    from app.db import resource_models
    new_tables={cls.__tablename__ for cls in (resource_models.AutoCreativeProductionOperation,
        resource_models.OperationResourceBudget,resource_models.ResourceUsageEvent,resource_models.OperationQuery,
        resource_models.CandidateReserve,resource_models.ProviderSearchCache,resource_models.ResourceWorkerHeartbeat,
        resource_models.ResourceCircuitBreaker)}
    old=MetaData()
    for table in Base.metadata.sorted_tables:
        if table.name in new_tables:continue
        copy=table.to_metadata(old)
        if copy.name in {'ai_usage_events','creative_flow_jobs'}:
            copy.indexes={idx for idx in copy.indexes if 'operation_id' not in idx.columns}
            copy._columns.remove(copy.c.operation_id)
    engine=create_engine('sqlite://');old.create_all(engine)
    path=Path(__file__).parents[1]/'app/alembic/versions/0047_resource_control.py'
    spec=importlib.util.spec_from_file_location('resource_migration',path);module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    with engine.begin() as conn:
        conn.execute(text('create table protected_media (id integer primary key,path text not null)'))
        conn.execute(text("insert into protected_media values (1,'old-source-and-preview.mp4')"))
        module.op=Operations(MigrationContext.configure(conn));module.upgrade()
        schema=inspect(conn)
        for name in new_tables|{'ai_usage_events','creative_flow_jobs'}:
            assert {c['name'] for c in schema.get_columns(name)}==set(Base.metadata.tables[name].columns.keys())
        module.downgrade()
        assert not new_tables.intersection(inspect(conn).get_table_names())
        assert conn.scalar(text('select path from protected_media where id=1'))=='old-source-and-preview.mp4'


@pytest.mark.real_ffmpeg
async def test_recovery_renders_actual_preview_with_zero_external_calls(auth_client,monkeypatch):
    from app.services import ffmpeg as ff,cache_recovery,resource_preflight,ai_gateway,creative_search,tasks
    from app.services.storage import storage
    from app.schemas.autopilot import CacheRecoveryRequest
    from app.db.models import StudioMediaJob,StudioOutput
    from app.db.auto_creative_models import FlowItem,CreativeSearchRun
    from test_autopilot_recovery import own_file
    from app.services.creative_content_type import ContentClassification
    if not ff.ffmpeg_available():pytest.skip('ffmpeg unavailable')
    ident=await bounded_flow(auth_client,monkeypatch)
    monkeypatch.setattr(resource_preflight,'check',AsyncMock(return_value={'passed':True}))
    monkeypatch.setattr(tasks,'enqueue',AsyncMock())
    forbidden=AsyncMock(side_effect=AssertionError('Recovery must not call external APIs'))
    monkeypatch.setattr(ai_gateway,'transport_request',forbidden)
    monkeypatch.setattr(creative_search,'ask_model',forbidden)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,ident);asset,candidate,source=await own_file(session,flow)
        asset.duration_ms=40000;asset.width=320;asset.height=180;asset.fps=30
        item=FlowItem(creative_flow_id=ident,candidate_id=candidate.id,source_id=source.id,dedup_key='source',title='Offline sports fixture')
        session.add(item);await session.commit()
        path=storage.path(asset.source_path)
        await ff.run([ff.ffmpeg_bin(),'-v','error','-f','lavfi','-i','testsrc2=size=320x180:rate=30:duration=40',
            '-f','lavfi','-i','sine=frequency=440:sample_rate=44100:duration=40','-c:v','libx264','-preset','ultrafast','-c:a','aac','-y',str(path)],
            timeout=60,what='offline source')
        catalog=[{'scene_id':n+1,'start':n*4.,'end':(n+1)*4.,'scene_type':'ACTION' if n<2 else 'REACTION',
            'classificationSource':'ai','confidence':.9,'summary':'Cached sports action','score':.8,'reaction_score':.8} for n in range(10)]
        classification=ContentClassification(content_type='SPORTS_ACTION',confidence=.95,audio_role='AMBIENCE',audio_role_confidence=.95,
            speech_essential=False,independent_scenes=False,important_scene_ids=[1,2,3],warnings=[],explanation='Cached source',episode_groups=[])
        async def saved(*args):return source,asset,catalog,[],classification,{'complete':True,'hasAudio':True,'phraseBoundaries':[0,40]},40.,'fixture-checksum'
        monkeypatch.setattr(cache_recovery,'inputs',saved)
        request=await cache_recovery.request_recovery(session,flow,item,CacheRecoveryRequest())
        from uuid import UUID
        job=await session.get(StudioMediaJob,UUID(request['operation_id']))
    _,result=await cache_recovery.execute(job)
    assert result['recoveryStatus']=='RECOVERY_PREVIEW_READY' and result['paidAiCalls']==0
    async with SessionMaker() as session:
        completed=await session.scalar(select(Operation).where(Operation.flow_id==ident))
        assert completed.status=='COMPLETED' and completed.active_slot is None
        assert completed.metadata_json['reviewRequiredItemId']
        output=await session.get(StudioOutput,result['previewOutputId'])
        info=await ff.probe(storage.path(output.output_path))
        assert (info.width,info.height)==(540,960) and info.has_video and info.has_audio
        assert not list(await session.scalars(select(CreativeSearchRun).where(CreativeSearchRun.creative_flow_id==ident)))
        events=list(await session.scalars(select(ResourceUsageEvent).where(ResourceUsageEvent.flow_id==ident)))
        assert len([e for e in events if e.resource_type=='PREVIEW_RENDER'])==1
        assert not [e for e in events if e.resource_type.startswith('OPENAI') or e.resource_type in {'YOUTUBE_API','SOURCE_DOWNLOAD'}]
        import os,shutil,json
        from pathlib import Path
        artifact=os.environ.get('RESOURCE_ACCEPTANCE_ARTIFACT_DIR')
        if artifact:
            folder=Path(artifact);folder.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(storage.path(output.output_path),folder/'offline-recovery-preview.mp4')
            (folder/'offline-recovery.json').write_text(json.dumps({'width':info.width,'height':info.height,
                'duration':info.duration,'hasVideo':info.has_video,'hasAudio':info.has_audio,
                'paidAiCalls':0,'youtubeRequests':0,'downloads':0,'previewCount':1}),encoding='utf8')
    forbidden.assert_not_awaited()
