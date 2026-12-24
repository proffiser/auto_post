"""Stable strategy plans and public provider result caches; no flow/job timestamps in keys."""
from datetime import timedelta
from sqlalchemy import select
from app.db.models import utcnow
from app.db.resource_models import ProviderSearchCache
from app.services.ai_policy import digest
from app.services.resource_policy import normalize_query
from app.services.resource_ledger import utc


def query_cache_key(query,*,language,region,freshness_hours,license_policy,channel_id=None):
    # Relative dates are bucketed; they must not change the cache every second.
    ttl=3*3600 if freshness_hours and freshness_hours<=48 else 12*3600 if freshness_hours and freshness_hours<=168 else 86400
    scope={'provider':'youtube','query':normalize_query(query),'language':language,'region':region,
        'freshnessHours':freshness_hours,'bucket':int(utcnow().timestamp()//ttl),'license':license_policy}
    # Keep safe global cache entries reusable for flows without a channel.
    # A channel-scoped request must never share their identity.
    if channel_id is not None:scope['channelId']=channel_id
    key=digest(scope)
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
    from app.services.creative_search import SearchQueryPlanner
    from app.schemas.creative_search import SearchQueryPlan
    from app.services.autopilot_config import strategy_hash,configuration
    from app.services.resource_search_context import saved_search_feedback,search_context_fingerprint
    cfg=configuration(flow)
    feedback=saved_search_feedback(flow)
    cache=AnalysisCache('query_plan','operation-query-plan-v2',owner=flow.user_id)
    key={'strategy':strategy_hash(cfg),'provider':'youtube','language':brief.language,
         'version':2,'contextFingerprint':search_context_fingerprint(flow)}
    cached=await cache.get(key,validate=SearchQueryPlan.model_validate)
    if cached:return cached,True
    # Pre-v2 saved plans have no proof of which example evidence reached the
    # planner. Do not import them; the durable v2 cache reuses verified plans.
    plan=await SearchQueryPlanner().plan(brief,owner=flow.user_id,flow_id=flow.id,feedback=feedback)
    await cache.put(key,plan.model_dump(),ttl_seconds=86400);return plan,False