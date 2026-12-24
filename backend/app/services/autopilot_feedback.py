"""One preference record reused by discovery, montage and the existing feedback table."""
from app.db.auto_creative_models import CandidateFeedback
from app.services.autopilot_config import state,update_state

EDITING_REASONS={'BAD_EDIT','BAD_AUDIO','TOO_MUCH_TEXT','WEAK_HOOK','NO_PAYOFF'}


async def record(session,flow,item,reason,comment=''):
    if item.candidate_id:
        session.add(CandidateFeedback(creative_flow_id=flow.id,candidate_id=item.candidate_id,
            created_by=flow.user_id,feedback_type=reason,comment=comment))
    plan=item.data_json.get('plan') or {}
    entry={'type':reason,'comment':comment,'itemId':str(item.id),'strategy':plan.get('editingStrategy'),
        'contentType':plan.get('contentType'),'hookType':plan.get('hookType')}
    changes={'contentFeedback':[*state(flow).get('contentFeedback',[]),entry][-50:]}
    if reason in EDITING_REASONS:
        changes['editingFeedback']=[*state(flow).get('editingFeedback',[]),entry][-30:]
    update_state(flow,**changes)
    await session.flush()
