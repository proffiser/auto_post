"""An outstanding gate must not starve creation or the one-time calibration batch."""
from uuid import UUID,uuid4
import pytest
from app.db.base import SessionMaker
from app.db.auto_creative_models import CreativeFlow,FlowItem
from app.services.autopilot_config import configuration,update_state
from app.services.autopilot_orchestrator import creation_need
from app.services.autopilot_views import buffer_state
from test_autopilot_contract import setup
from test_autopilot_actions import reviewed_fixture


async def test_first_passing_source_can_proceed_while_other_candidates_are_checked(auth_client,monkeypatch):
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,UUID(data['id']))
        cfg=configuration(flow).model_dump(mode='json',by_alias=True)
        cfg['publishing'].update(postsPerDay=1,bufferDays=3)
        update_state(flow,configuration=cfg)
        items=[FlowItem(creative_flow_id=flow.id,kind='IDEA',stage='CHECKING',dedup_key=f'gate-{i}',
            data_json={'videoGateId':str(uuid4())}) for i in range(9)]
        session.add_all(items);await session.flush()
        before=await buffer_state(session,flow)
        assert before['preparingSourceCount']==9 and before['discoveryNeeded']==3
        assert before['committedSourceCount']==0
        assert await creation_need(session,flow)==3
        items[0].stage='DOWNLOADING';await session.flush()
        assert await creation_need(session,flow)==3
        update_state(flow,calibrationCompleted=10)
        assert await creation_need(session,flow)==3
        items[0].stage='SKIPPED';await session.flush()
        assert await creation_need(session,flow)==3


async def test_no_accounts_does_not_spend_ai_on_a_calibration_batch(auth_client,monkeypatch):
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,UUID(data['id']))
        cfg=configuration(flow).model_dump(mode='json',by_alias=True)
        cfg['publishing'].update(accountIds=[],accountGroupIds=[],savedViewIds=[])
        # The adapter's existing account selector reads the legacy publishing
        # contract; save through the actual API so both representations agree.
    response=await auth_client.patch('/auto-creatives/flows/'+data['id'],json=cfg)
    assert response.status_code==200,response.text
    async with SessionMaker() as session:
        assert await creation_need(session,await session.get(CreativeFlow,UUID(data['id'])))==0


@pytest.mark.parametrize('completed,qa,need,discovery',[
    (0,{'status':'WARNINGS','errors':[],'warnings':['Needs review']},2,3),
    (10,{'status':'WARNINGS','errors':[],'warnings':['Needs review']},3,3),
    (10,{'status':'PASSED','errors':[],'warnings':[]},2,2),
    (10,{'status':'PASSED','errors':[],'warnings':['Stale mixed result']},3,3),
])
async def test_warning_reviews_do_not_fill_the_post_calibration_calendar(auth_client,monkeypatch,completed,qa,need,discovery):
    data=await reviewed_fixture(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,data['flow']);item=await session.get(FlowItem,data['item'])
        cfg=configuration(flow).model_dump(mode='json',by_alias=True)
        cfg['publishing'].update(postsPerDay=1,bufferDays=3)
        update_state(flow,configuration=cfg,calibrationCompleted=completed)
        item.stage='REVIEW';item.qa_json=qa;await session.flush()
        current=await buffer_state(session,flow)
        assert current['awaitingApprovalCount']==1
        assert current['readyCount']==0 and current['scheduledCount']==0
        assert current['discoveryNeeded']==discovery
        assert await creation_need(session,flow)==need
