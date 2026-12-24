"""Depleted result pools guide discovery, never weaken relevance or add topic bans."""
from datetime import timedelta
from uuid import UUID,uuid4
from unittest.mock import AsyncMock
import json
import pytest
from app.db.base import SessionMaker
from app.db.models import utcnow
from app.db.auto_creative_models import CreativeFlow,CreativeSearchRun
from app.services.autopilot_discovery import query_history
from app.services import creative_search
from app.core.config import settings
from app.schemas.creative_search import SearchBrief,SearchQueryPlan
from test_autopilot_contract import setup


def query_plan():
    return SearchQueryPlan(queries=[{'kind':kind,'query':query} for kind,query in (
        ('DIRECT','winter forest walk'),('FORMAT','cozy snowy street'),('EMOTION','evening lights footage'),
        ('RELATED','quiet city life'),('FORMAT','snowfall nature shorts'))])


async def test_history_is_flow_scoped_completed_bounded_and_contains_no_raw_provider_payload(auth_client,monkeypatch):
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,UUID(data['id']))
        assert await query_history(session,flow)==[]
        other=CreativeFlow(user_id=flow.user_id,name='Other flow',settings_json={})
        session.add(other);await session.flush()
        for n in range(6):
            run=CreativeSearchRun(creative_flow_id=flow.id,status='COMPLETED',
                created_at=utcnow()+timedelta(seconds=n),
                plan_json={'queries':[{'query':f'exhausted winter direction {n}'}],'private':'not part of history'},
                result_json={'semanticPassed':n,'videoRequested':n,'providerToken':'not part of history'})
            session.add(run)
        for fid,status in ((other.id,'COMPLETED'),(flow.id,'FAILED'),(flow.id,'RUNNING')):
            session.add(CreativeSearchRun(creative_flow_id=fid,status=status,created_at=utcnow()+timedelta(hours=1),
                plan_json={'queries':[{'query':'must not enter context'}]},result_json={}))
        await session.flush()
        actual=await query_history(session,flow)
        assert actual==[{'type':'SEARCH_HISTORY','recentRuns':[
            {'queries':[f'exhausted winter direction {n}'],'newRelevantCandidates':n,
             'videoChecksRequested':n,'providerErrors':[]} for n in (5,4,3)]}]
        assert 'private' not in json.dumps(actual) and 'providerToken' not in json.dumps(actual)


@pytest.mark.parametrize('aware',[True,False])
async def test_planner_explores_in_v2_without_lowering_quality_or_blacklisting_topics(monkeypatch,aware):
    monkeypatch.setattr(settings,'creative_text_api_key','fixture')
    answer=query_plan()
    model=AsyncMock(return_value=answer);monkeypatch.setattr(creative_search,'ask_model',model)
    context=[{'type':'SEARCH_HISTORY','recentRuns':[{'queries':['winter walk'],'newRelevantCandidates':0}]}]
    brief=SearchBrief(topic_description='Winter scenery',genre_aware=aware)
    result=await creative_search.SearchQueryPlanner().plan(brief,owner=uuid4(),flow_id=uuid4(),feedback=context)
    assert result is answer
    payload=json.loads(model.call_args.args[2][0]['text'])
    assert payload['feedback']==context and payload['brief']['relevance_threshold']==70
    instruction=model.call_args.args[3]
    assert ('substantially different search phrases' in instruction)==aware
    if aware:
        assert 'source-license policy' in instruction and 'do not turn search history into negative keywords' in instruction
        model.call_args.kwargs['validate'](answer)
    else:assert 'validate' not in model.call_args.kwargs


async def test_exhausted_directions_must_actually_change_even_if_the_model_ignores_the_prompt(monkeypatch):
    monkeypatch.setattr(settings,'creative_text_api_key','fixture')
    old=query_plan();model=AsyncMock(return_value=old);monkeypatch.setattr(creative_search,'ask_model',model)
    history=[{'type':'SEARCH_HISTORY','recentRuns':[{'queries':['  '+q.query.upper()+'  ' for q in old.queries]}]}]
    await creative_search.SearchQueryPlanner().plan(SearchBrief(topic_description='Winter scenery',genre_aware=True),
        owner=uuid4(),flow_id=uuid4(),feedback=history)
    validate=model.call_args.kwargs['validate']
    with pytest.raises(ValueError,match='At least half'):validate(old)
    new=old.model_copy(deep=True)
    for row,text in zip(new.queries,('icy lakes vertical','snow-covered rooftops','frost patterns closeup')):row.query=text
    validate(new)


async def test_common_discovery_passes_history_to_query_planning_but_not_to_candidate_ranking(auth_client,monkeypatch):
    from app.services import auto_creative_search,autopilot_discovery,auto_creatives
    _,data=await setup(auth_client,monkeypatch)
    planner=AsyncMock(return_value=query_plan())
    monkeypatch.setattr(auto_creative_search.SearchQueryPlanner,'plan',planner)
    monkeypatch.setattr(auto_creatives.creative_mining,'search_youtube',AsyncMock(return_value=[]))
    ranking=AsyncMock();monkeypatch.setattr(autopilot_discovery,'finish_search',ranking)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,UUID(data['id']))
        session.add(CreativeSearchRun(creative_flow_id=flow.id,status='COMPLETED',
            plan_json={'queries':[{'query':'exhausted winter walking direction'}]},
            result_json={'semanticPassed':0,'videoRequested':0}))
        await session.commit()
        await auto_creative_search.discover(session,flow)
        assert planner.await_count==1 and ranking.await_count==1
        assert any(row.get('type')=='SEARCH_HISTORY' for row in planner.call_args.kwargs['feedback'])
        assert not any(row.get('type')=='SEARCH_HISTORY' for row in ranking.call_args.args[5])
