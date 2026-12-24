"""An optional application cap must not masquerade as a provider quota."""
from datetime import datetime,UTC
from uuid import uuid4
from unittest.mock import AsyncMock
from types import SimpleNamespace
import httpx
import pytest
from sqlalchemy import select
from app.core.config import Settings,settings
from app.db.base import SessionMaker
from app.db.models import User,MiningSearchRun
from app.services import creative_mining,creative_search
from app.services.creative_mining_provider import YouTubeProvider,MiningProviderError


def test_zero_is_valid_and_configured_limits_are_not_capped_at_one_hundred():
    assert Settings(_env_file=None,MINING_MAX_SEARCHES_PER_DAY=0).mining_max_searches_per_day==0
    assert Settings(_env_file=None,MINING_MAX_SEARCHES_PER_DAY=200).mining_max_searches_per_day==200
    with pytest.raises(ValueError):Settings(_env_file=None,MINING_MAX_SEARCHES_PER_DAY=-1)


async def test_disabled_cap_allows_a_real_collection_path_after_one_hundred_prior_requests(auth_client,monkeypatch):
    monkeypatch.setattr(settings,'mining_max_searches_per_day',0)
    monkeypatch.setattr(settings,'creative_mining_enabled',True)
    monkeypatch.setattr(settings,'youtube_api_key','fixture')
    provider=AsyncMock(return_value=[]);monkeypatch.setattr(YouTubeProvider,'search',provider)
    async with SessionMaker() as s:
        owner=await s.scalar(select(User.id))
        s.add_all([MiningSearchRun(user_id=owner,provider='youtube',query='prior-'+str(n),status='ready') for n in range(100)])
        await s.commit()
        assert await creative_mining.remaining_youtube_searches(s) is None
    response=await auth_client.post('/studio/mining/search',json={'query':'mountain hiking'})
    assert response.status_code==200,response.text
    provider.assert_awaited_once()
    assert (await auth_client.get('/studio/mining/config')).json()['searchesPerDay']==0


async def test_disabled_cap_still_respects_the_actual_provider_quota(auth_client,monkeypatch):
    monkeypatch.setattr(settings,'mining_max_searches_per_day',0)
    monkeypatch.setattr(settings,'creative_mining_enabled',True)
    monkeypatch.setattr(settings,'youtube_api_key','fixture')
    provider=AsyncMock(side_effect=MiningProviderError('QUOTA_EXCEEDED'));monkeypatch.setattr(YouTubeProvider,'search',provider)
    response=await auth_client.post('/studio/mining/search',json={'query':'mountain hiking'})
    assert response.status_code==429 and response.json()['code']=='QUOTA_EXCEEDED'
    assert 'YouTube' in response.json()['detail']
    provider.assert_awaited_once()


async def test_unlimited_search_is_bounded_by_the_current_query_plan(monkeypatch):
    from app.schemas.creative_search import SearchBrief,SearchQueryPlan
    brief=SearchBrief(topic_description='Mountain hiking')
    plan=SearchQueryPlan(queries=[{'kind':kind,'query':'mountain hiking '+str(n)} for n,kind in enumerate(['DIRECT','FORMAT','EMOTION','RELATED','DIRECT'])],negative_keywords=[])
    monkeypatch.setattr(creative_mining,'remaining_youtube_searches',AsyncMock(return_value=None))
    planner=AsyncMock(return_value=plan);monkeypatch.setattr(creative_search.SearchQueryPlanner,'plan',planner)
    result,count=await creative_search.plan_with_search_budget(None,brief,owner=uuid4(),flow_id=uuid4())
    assert result==plan and count==5


async def test_configured_cap_preflight_does_not_spend_ai(monkeypatch):
    from app.schemas.creative_search import SearchBrief
    monkeypatch.setattr(creative_mining,'remaining_youtube_searches',AsyncMock(return_value=0))
    planner=AsyncMock(side_effect=AssertionError('AI must not run'))
    monkeypatch.setattr(creative_search.SearchQueryPlanner,'plan',planner)
    assert await creative_search.plan_with_search_budget(None,SearchBrief(topic_description='Mountain hiking'),owner=uuid4(),flow_id=uuid4())==(None,0)
    planner.assert_not_awaited()


async def test_google_quota_response_keeps_its_provider_code():
    async def transport(request):
        return httpx.Response(403,json={'error':{'errors':[{'reason':'quotaExceeded'}]}})
    with pytest.raises(MiningProviderError) as error:
        await YouTubeProvider('fixture',transport=httpx.MockTransport(transport))._get('search',{})
    assert error.value.code=='QUOTA_EXCEEDED'


@pytest.mark.parametrize('unit,limit,code',[
    ('1/d/{project}','defaultSearchListPerDayPerProject','QUOTA_EXCEEDED'),
    ('1/min/{project}','RequestsPerMinutePerProject','RATE_LIMITED'),
    ('','','RATE_LIMITED'),
])
async def test_google_429_uses_structured_quota_period_instead_of_generic_reason(unit,limit,code):
    async def transport(request):
        return httpx.Response(429,json={'error':{'errors':[{'reason':'rateLimitExceeded'}],
            'details':[{'@type':'type.googleapis.com/google.rpc.ErrorInfo','metadata':{
                'quota_metric':'youtube.googleapis.com/search_list','quota_limit':limit,'quota_unit':unit}}]}})
    with pytest.raises(MiningProviderError) as error:
        await YouTubeProvider('fixture',transport=httpx.MockTransport(transport))._get('search',{})
    assert error.value.code==code


async def test_non_json_429_remains_a_transient_rate_limit():
    async def transport(request):return httpx.Response(429,text='Too many requests')
    with pytest.raises(MiningProviderError) as error:
        await YouTubeProvider('fixture',transport=httpx.MockTransport(transport))._get('search',{})
    assert error.value.code=='RATE_LIMITED'


@pytest.mark.parametrize('code',['RATE_LIMITED','SOURCE_ERROR','METADATA_ERROR','QUOTA_EXCEEDED','SEARCH_DAILY_LIMIT_REACHED'])
async def test_provider_outage_retries_do_not_buy_new_ai_plans(monkeypatch,code):
    from app.schemas.creative_search import SearchBrief,SearchQueryPlan
    brief=SearchBrief(topic_description='Mountain hiking')
    plan=SearchQueryPlan(queries=[{'kind':kind,'query':'mountain hiking '+str(n)}
        for n,kind in enumerate(['DIRECT','FORMAT','EMOTION','RELATED','DIRECT'])])
    run=SimpleNamespace(status='PARTIAL',brief_json=brief.model_dump(mode='json'),plan_json=plan.model_dump(),
        result_json={'found':0,'errors':[code],'candidateIds':[],'semanticChecked':0,'videoRequested':0})
    session=SimpleNamespace(scalar=AsyncMock(return_value=run))
    monkeypatch.setattr(creative_mining,'remaining_youtube_searches',AsyncMock(return_value=2))
    planner=AsyncMock(side_effect=AssertionError('A provider outage must not spend AI'))
    monkeypatch.setattr(creative_search.SearchQueryPlanner,'plan',planner)
    owner,flow_id=uuid4(),uuid4()
    for tick in range(5):
        result,count=await creative_search.plan_with_search_budget(session,brief,owner=owner,flow_id=flow_id,
            feedback=[{'type':'SEARCH_HISTORY','retry':tick}])
        assert result==plan and count==2
    planner.assert_not_awaited()


@pytest.mark.parametrize('change',['strategy','results','success','invalid_plan','unknown_error'])
async def test_provider_retry_plan_does_not_hide_new_work_or_invalid_cache(monkeypatch,change):
    from app.schemas.creative_search import SearchBrief,SearchQueryPlan
    brief=SearchBrief(topic_description='Mountain hiking')
    plan=SearchQueryPlan(queries=[{'kind':kind,'query':'mountain hiking '+str(n)}
        for n,kind in enumerate(['DIRECT','FORMAT','EMOTION','RELATED','DIRECT'])])
    run=SimpleNamespace(status='PARTIAL',brief_json=brief.model_dump(mode='json'),plan_json=plan.model_dump(),
        result_json={'found':0,'errors':['RATE_LIMITED']})
    if change=='strategy':brief=brief.model_copy(update={'topic_description':'Ocean wildlife'})
    if change=='results':run.result_json['found']=1
    if change=='success':run.status='COMPLETED'
    if change=='invalid_plan':run.plan_json={'queries':[]}
    if change=='unknown_error':run.result_json['errors']=['NEW_ERROR']
    session=SimpleNamespace(scalar=AsyncMock(return_value=run))
    monkeypatch.setattr(creative_mining,'remaining_youtube_searches',AsyncMock(return_value=None))
    planner=AsyncMock(return_value=plan);monkeypatch.setattr(creative_search.SearchQueryPlanner,'plan',planner)
    await creative_search.plan_with_search_budget(session,brief,owner=uuid4(),flow_id=uuid4())
    planner.assert_awaited_once()


async def test_saved_plan_lookup_is_flow_scoped_and_ignores_the_current_running_job(auth_client,monkeypatch):
    from app.db.auto_creative_models import CreativeFlow,CreativeSearchRun
    from app.db.models import utcnow
    from app.schemas.creative_search import SearchBrief,SearchQueryPlan
    from datetime import timedelta
    brief=SearchBrief(topic_description='Mountain hiking')
    plan=SearchQueryPlan(queries=[{'kind':kind,'query':'mountain hiking '+str(n)}
        for n,kind in enumerate(['DIRECT','FORMAT','EMOTION','RELATED','DIRECT'])])
    monkeypatch.setattr(creative_mining,'remaining_youtube_searches',AsyncMock(return_value=None))
    planner=AsyncMock(side_effect=AssertionError('No new paid planning during provider retry'))
    monkeypatch.setattr(creative_search.SearchQueryPlanner,'plan',planner)
    async with SessionMaker() as session:
        owner=await session.scalar(select(User.id))
        flow=CreativeFlow(user_id=owner,name='Retry test',settings_json={})
        other=CreativeFlow(user_id=owner,name='Other flow',settings_json={})
        session.add_all([flow,other]);await session.flush()
        session.add(CreativeSearchRun(creative_flow_id=flow.id,status='PARTIAL',
            brief_json=brief.model_dump(mode='json'),plan_json=plan.model_dump(),
            result_json={'found':0,'errors':['RATE_LIMITED']}))
        for fid,status in [(flow.id,'RUNNING'),(other.id,'COMPLETED')]:
            session.add(CreativeSearchRun(creative_flow_id=fid,status=status,
                created_at=utcnow()+timedelta(seconds=1),plan_json={},result_json={}))
        await session.commit()
        result,count=await creative_search.plan_with_search_budget(session,brief,owner=owner,flow_id=flow.id)
        assert result==plan and count==5
    planner.assert_not_awaited()
