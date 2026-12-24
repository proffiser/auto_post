"""Stable strategy plans and public provider result caches; no flow/job timestamps in keys."""
from datetime import datetime,timedelta,UTC
from sqlalchemy import select
from app.db.models import utcnow
from app.db.resource_models import ProviderSearchCache
from app.services.ai_policy import digest
from app.services.resource_policy import normalize_query
from app.services.resource_ledger import utc


def query_cache_key(query,*,language,region,freshness_hours,license_policy):
    # Relative dates are bucketed; they must not change the cache every second.
    ttl=3*3600 if freshness_hours and freshness_hours<=48 else 12*3600 if freshness_hours and freshness_hours<=168 else 86400
    key=digest({'provider':'youtube','query':normalize_query(query),'language':language,'region':region,
        'freshnessHours':freshness_hours,'bucket':int(utcnow().timestamp()//ttl),'license':license_policy})
    return key,ttl


async def result_get(session,key):
    row=await session.scalar(select(ProviderSearchCache).where(ProviderSearchCache.cache_key==key))
    if not row or utc(row.expires_at)<=utcnow():return None
    return row.value_json


async def result_put(session,key,value,ttl):
    from app.services.resource_ledger import lock
    await lock(session,'resource-search-cache:'+key)
    row=await session.scalar(select(ProviderSearchCache).where(ProviderSearchCache.cache_key==key).with_for_update())
    if row is None:row=ProviderSearchCache(cache_key=key);session.add(row)
    row.value_json=value;row.expires_at=utcnow()+timedelta(seconds=ttl)
    await session.flush()


async def query_plan(session,flow,brief):
    from app.services.ai_cache import AnalysisCache
    from app.services.creative_search import SearchQueryPlanner,brief_hash
    from app.schemas.creative_search import SearchBrief,SearchQueryPlan
    from app.db.auto_creative_models import CreativeSearchRun
    from app.services.autopilot_config import state,strategy_hash,configuration
    cfg=configuration(flow)
    cache=AnalysisCache('query_plan','operation-query-plan-v1',owner=flow.user_id)
    key={'strategy':strategy_hash(cfg),'provider':'youtube','language':brief.language,
         'version':1,'feedback':state(flow).get('contentFeedback',[])[-30:]}
    cached=await cache.get(key,validate=SearchQueryPlan.model_validate)
    if cached:return cached,True
    # Import the last compatible saved plan once, rather than buying a new
    # plan just because resource control was enabled or a worker restarted.
    if not key['feedback']:
        for previous in await session.scalars(select(CreativeSearchRun).where(CreativeSearchRun.creative_flow_id==flow.id,
                CreativeSearchRun.created_at>=utcnow()-timedelta(hours=24)).order_by(CreativeSearchRun.created_at.desc()).limit(20)):
            try:
                old=SearchBrief.model_validate(previous.brief_json)
                if brief_hash(old)!=brief_hash(brief.model_copy(update={'query_count':old.query_count})):continue
                plan=SearchQueryPlan.model_validate(previous.plan_json)
            except (ValueError,TypeError):continue
            await cache.put(key,plan.model_dump(),ttl_seconds=86400);return plan,True
    plan=await SearchQueryPlanner().plan(brief,owner=flow.user_id,flow_id=flow.id,feedback=key['feedback'])
    await cache.put(key,plan.model_dump(),ttl_seconds=86400);return plan,False
