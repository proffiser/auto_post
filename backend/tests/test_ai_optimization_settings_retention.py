"""Changing spend/quantity must preserve existing strategy approval and content."""
from uuid import UUID
from app.db.base import SessionMaker
from app.db.auto_creative_models import CreativeFlow,FlowItem
from app.services.autopilot_config import configuration,update_state,strategy_hash,state
from test_autopilot_contract import setup


async def test_cost_mode_change_does_not_invalidate_calibration_or_existing_content(auth_client,monkeypatch):
    value,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,UUID(data['id']))
        fingerprint=strategy_hash(configuration(flow))
        update_state(flow,confirmedStrategyHash=fingerprint,calibrationCompleted=10,
            calibrationApprovals={'retained-fixture':'existing-proof'})
        item=FlowItem(creative_flow_id=flow.id,kind='IDEA',stage='IDEAS',dedup_key='retained-cost-change',data_json={})
        session.add(item);await session.commit();ident=item.id
    value['optimization']={'qualityMode':'ECONOMY','dailyAiBudgetUsd':3}
    value['variantsPerIdea']=2;value['publishing']['bufferDays']=3
    response=await auth_client.patch('/auto-creatives/flows/'+data['id'],json=value)
    assert response.status_code==200,response.text
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,UUID(data['id']));item=await session.get(FlowItem,ident)
        assert state(flow)['confirmedStrategyHash']==fingerprint
        assert state(flow)['calibrationCompleted']==10
        assert not item.data_json.get('autopilotLegacy') and not item.data_json.get('configurationSuperseded')


async def test_budget_only_patch_keeps_requested_calendar_volume(auth_client,monkeypatch):
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,UUID(data['id']))
        cfg=configuration(flow).model_dump(mode='json',by_alias=True)
        cfg['publishing']['bufferDays']=7;cfg['variantsPerIdea']=5
        update_state(flow,configuration=cfg);await session.commit()
    response=await auth_client.patch('/auto-creatives/flows/'+data['id']+'/optimization',json={'dailyAiBudgetUsd':2})
    assert response.status_code==200,response.text
    async with SessionMaker() as session:
        cfg=configuration(await session.get(CreativeFlow,UUID(data['id'])))
        assert cfg.publishing.buffer_days==7 and cfg.variants_per_idea==5 and cfg.optimization.daily_ai_budget_usd==2
