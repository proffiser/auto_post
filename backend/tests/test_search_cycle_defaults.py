"""Extra global cycles share the same operation ceilings; no external calls."""
from unittest.mock import AsyncMock
import pytest
from sqlalchemy import select
from app.core.config import settings
from app.db.base import SessionMaker
from app.db.auto_creative_models import CreativeFlow
from app.db.resource_models import OperationResourceBudget as Budget,OperationQuery
from app.services.resource_policy import limits_for,ResourceControlError
from app.services import production_operations,resource_preflight,resource_search_repair,creative_search,auto_creatives
from app.services.resource_ledger import reserve
from test_resource_control import bounded_flow


@pytest.fixture(autouse=True)
def unconfigured_profiles(monkeypatch):
    monkeypatch.setattr(settings,'autocreative_resource_profiles_json','{}')


def test_preview_has_an_initial_and_repair_cycle_with_the_original_request_and_cost_caps():
    profile=limits_for(preview=True)
    assert profile['YOUTUBE']=={'max_search_cycles':2,'max_search_queries':4,'max_provider_requests':5,
        'max_quota_units':5,'max_raw_results':100,'max_unique_candidates':60}
    assert profile['AI']['max_ai_requests']==4 and profile['AI']['max_estimated_cost_usd']==.5
    assert profile['PROCESSING']['max_downloads']==2 and profile['PROCESSING']['max_previews']==3


@pytest.mark.parametrize('quality',['ECONOMY','BALANCED','MAX_QUALITY'])
def test_production_modes_have_three_cycles_with_original_shared_caps(quality):
    profile=limits_for(preview=False,quality=quality)
    assert profile['YOUTUBE']['max_search_cycles']==3
    assert profile['YOUTUBE']['max_search_queries']==8
    assert profile['YOUTUBE']['max_provider_requests']==profile['YOUTUBE']['max_quota_units']==12
    assert profile['AI']['max_ai_requests']==4 and profile['AI']['max_estimated_cost_usd']==.5


def test_explicit_smaller_operation_or_admin_limit_is_still_honored(monkeypatch):
    assert limits_for(overrides={'YOUTUBE':{'max_search_cycles':1}})['YOUTUBE']['max_search_cycles']==1
    monkeypatch.setattr(settings,'autocreative_resource_profiles_json','{"PREVIEW":{"YOUTUBE":{"max_search_cycles":0}}}')
    assert limits_for()['YOUTUBE']['max_search_cycles']==0
    assert limits_for(preview=False)['YOUTUBE']['max_search_cycles']==3


async def test_existing_budget_snapshot_and_spend_are_not_rewritten_by_new_defaults(auth_client,monkeypatch):
    ident=await bounded_flow(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,ident);op,created=await production_operations.start(s,flow)
        assert created
        budget=await s.get(Budget,op.youtube_budget_id)
        assert budget.limits_json['max_search_cycles']==2
        budget.limits_json={**budget.limits_json,'max_search_cycles':1}
        budget.used_json={'used_search_cycles':1,'used_provider_requests':3};await s.commit()
        same,created=await production_operations.start(s,flow)
        assert not created and same.id==op.id
        await s.refresh(budget)
        assert budget.limits_json['max_search_cycles']==1
        assert budget.used_json=={'used_search_cycles':1,'used_provider_requests':3}
        assert limits_for()['YOUTUBE']['max_search_cycles']==2


async def test_one_repair_fits_remaining_two_requests_and_cannot_buy_a_sixth(auth_client,monkeypatch):
    ident=await bounded_flow(auth_client,monkeypatch)
    monkeypatch.setattr(resource_preflight,'check',AsyncMock(return_value={'passed':True}))
    from app.schemas.creative_search import SearchQueryPlan
    planned=AsyncMock(return_value=SearchQueryPlan(queries=[{'kind':['DIRECT','FORMAT','EMOTION'][n%3],'query':query} for n,query in enumerate([
        'mountain landscape dawn','forest walking scenery','ocean waves at sunset',
        'snowy forest trail','wildlife meadow morning'])]))
    queued=AsyncMock()
    monkeypatch.setattr(creative_search,'ask_model',planned)
    monkeypatch.setattr(auto_creatives,'queue_job',queued)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,ident);op,_=await production_operations.start(s,flow)
        op.status='FILTER_COLLAPSE';op.stop_reason='STOP_FILTER_COLLAPSE'
        budget=await s.get(Budget,op.youtube_budget_id)
        used={'used_search_cycles':1,'used_search_queries':2,'used_provider_requests':3,'used_quota_units':3}
        budget.used_json=used
        s.add(OperationQuery(operation_id=op.id,query_hash='a'*64,normalized_query='previous nature direction',status='COMPLETED'))
        await s.commit()
        await resource_search_repair.repair(s,flow,op)
        assert op.status=='SEARCHING' and op.metadata_json['queryPlanRepairs']==1
        assert op.metadata_json['repairFamilyLimit']==1
        assert len(op.metadata_json['repairedQueries'])==1
        assert budget.used_json==used
        op_id=op.id
    planned.assert_awaited_once();queued.assert_awaited_once()
    await reserve(op_id,'YOUTUBE_API','YOUTUBE',{'search_cycles':1,'search_queries':1,'provider_requests':1,'quota_units':1},dedup_key='fixture-repair-search')
    await reserve(op_id,'YOUTUBE_API','YOUTUBE',{'provider_requests':1,'quota_units':1},dedup_key='fixture-repair-metadata')
    with pytest.raises(ResourceControlError):
        await reserve(op_id,'YOUTUBE_API','YOUTUBE',{'provider_requests':1,'quota_units':1},dedup_key='fixture-forbidden-sixth')
    async with SessionMaker() as s:
        budget=await s.scalar(select(Budget).where(Budget.operation_id==op_id,Budget.kind=='YOUTUBE'))
        assert budget.used_json['used_search_cycles']==2
        assert budget.used_json['used_provider_requests']==5
        assert budget.used_json['used_quota_units']==5
