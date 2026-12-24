"""A finished download must not resurrect analysis of a superseded topic."""
from uuid import UUID,uuid4
import pytest
from app.db.base import SessionMaker
from app.db.models import CreativeCandidate
from app.db.auto_creative_models import CreativeFlow,FlowItem,VideoSuitabilityAnalysis
from app.services.autopilot_config import configuration,update_state,state
from app.services.creative_search import brief_for,brief_hash
from app.services.autopilot_service import save
from app.schemas.autopilot import DesignProfile
from test_autopilot_preview_mode import setup_preview


@pytest.mark.parametrize('status,change,expected',[
    ('ACQUIRED','topic','FAILED'),('ACQUIRING','topic','FAILED'),
    ('QUEUED','topic','FAILED'),('PASS','topic','PASS'),('REJECT','topic','REJECT'),
    ('ACQUIRED','design','ACQUIRED'),
])
async def test_topic_change_cancels_only_unfinished_obsolete_gate(auth_client,monkeypatch,status,change,expected):
    _,data=await setup_preview(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,UUID(data['id']))
        candidate=CreativeCandidate(user_id=flow.user_id,provider='youtube',provider_reference_id='abcdefghijk',
            url='https://www.youtube.com/watch?v=abcdefghijk',title='Existing reference')
        s.add(candidate);await s.flush()
        brief=brief_for(flow)
        gate=VideoSuitabilityAnalysis(creative_flow_id=flow.id,candidate_id=candidate.id,
            status=status,brief_hash=brief_hash(brief),brief_json=brief.model_dump(mode='json'))
        item=FlowItem(creative_flow_id=flow.id,candidate_id=candidate.id,dedup_key='old-reference',stage='CHECKING')
        s.add_all([gate,item]);await s.flush()
        update_state(flow,adaptiveGateCycle={'id':str(uuid4()),'candidateItems':[str(item.id)]})
        cfg=configuration(flow)
        if change=='topic':cfg=cfg.model_copy(update={'strategy':cfg.strategy.model_copy(update={'topic_description':'Прогулки в лесу'})})
        else:cfg=cfg.model_copy(update={'design':(cfg.design or DesignProfile()).model_copy(update={'caption_style':'BOLD'})})
        await save(s,flow.user_id,cfg,flow)
        assert gate.status==expected
        assert state(flow).get('adaptiveGateCycle') is None
        if expected=='FAILED':
            assert gate.error_code=='TOPIC_CONFIGURATION_CHANGED'
            assert gate.finished_at
        else:assert gate.error_code is None
