from types import SimpleNamespace
import uuid
import pytest
from app.schemas.creative_search import SearchBrief
from app.services import creative_mining,creative_search

@pytest.mark.parametrize(('views','mode','order'),[(0,'BALANCED','relevance'),(500000,'BALANCED','viewCount'),(500000,'FRESH','date'),(0,'FRESH','date')])
def test_popularity_floor_prefers_popular_results_without_changing_fresh_search(views,mode,order):
    assert creative_search.collection_order(SearchBrief(min_views=views,growth_mode=mode))==order

@pytest.mark.asyncio
async def test_exhausted_search_quota_does_not_purchase_query_plan(monkeypatch):
    async def capacity(*a,**kw):return 0
    async def forbidden(*a,**kw):raise AssertionError('No paid planning when collection is unavailable')
    monkeypatch.setattr(creative_mining,'remaining_youtube_searches',capacity)
    monkeypatch.setattr(creative_search.SearchQueryPlanner,'plan',forbidden)
    assert await creative_search.plan_with_search_budget(None,SearchBrief(),owner=uuid.uuid4(),flow_id=uuid.uuid4())==(None,0)

@pytest.mark.asyncio
async def test_available_capacity_is_returned_for_bounded_collection(monkeypatch):
    async def capacity(*a,**kw):return 2
    from types import SimpleNamespace
    plan=SimpleNamespace(queries=['first','second'])
    async def planner(*a,**kw):return plan
    monkeypatch.setattr(creative_mining,'remaining_youtube_searches',capacity)
    monkeypatch.setattr(creative_search.SearchQueryPlanner,'plan',planner)
    assert await creative_search.plan_with_search_budget(None,SearchBrief(),owner=uuid.uuid4(),flow_id=uuid.uuid4())==(plan,2)

@pytest.mark.asyncio
async def test_remaining_quota_never_goes_negative(monkeypatch):
    monkeypatch.setattr(creative_mining.settings,'mining_max_searches_per_day',80)
    class Session:
        async def scalar(self,*a):return 84
    assert await creative_mining.remaining_youtube_searches(Session())==0
