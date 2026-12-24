"""Bounded automatic repairs through the same actions used by the operator."""
from app.core.errors import Invalid,Conflict
from app.services.autopilot_config import is_autopilot


async def repair_preview(session,flow,item):
    if (flow.status!='ACTIVE' or not is_autopilot(flow) or item.kind!='VARIANT'
            or item.stage not in {'REVIEW','NEEDS_ATTENTION'} or item.approved_at
            or item.data_json.get('recoveryFromCache')
            or item.data_json.get('autopilotLegacy') or item.data_json.get('finalReviewRequired')
            or not item.preview_output_id):return False
    qa=item.qa_json or {};components=qa.get('components') or {}
    if (components.get('creative') or {}).get('status')=='NOT_SELECTED':return False
    if qa.get('status') not in {'WARNINGS','FAILED'}:return False
    if any((components.get(kind) or {}).get('status') in {'FAIL','FAILED'} for kind in ('source','technical')):
        return False
    from app.services import autopilot_actions as actions
    from app.services import auto_creatives as auto
    plan=item.data_json.get('plan') or {}
    attempted=list(item.data_json.get('automaticRepairs') or [])
    if len(attempted)>=2:return False
    used={entry.get('kind') for entry in attempted}
    operation=None;kind=None
    if 'qa-incomplete' not in used and actions.incomplete_preview_qa(qa):
        kind='qa-incomplete';operation=actions.retry_preview_review
    elif (not qa.get('errors') and 'overlay-recheck' not in used
            and any(o.get('type')=='UNKNOWN_OVERLAY' for o in (qa.get('videoAnalysis') or {}).get('overlays',[]))):
        kind='overlay-recheck';operation=actions.retry_preview_review
    elif ('audio-continuity' not in used and (components.get('audio') or {}).get('status') in {'FAIL','WARN'}
            and (plan.get('audioPlan') or {}).get('mode')=='SCENE_SYNC'):
        kind='audio-continuity';operation=actions.repair_audio
    if operation is None:return False
    attempt={'kind':kind,'outputId':item.preview_output_id,'renderHash':auto.render_identity(plan),'status':'ATTEMPTED'}
    item.data_json={**item.data_json,'automaticRepairs':[*attempted,attempt]}
    await session.flush()
    try:
        async with session.begin_nested():
            changed=await operation(auto.AtomicSession(session),flow,item)
    except Exception as exc:
        # An unsupported/stale repair becomes an ordinary review exception.
        # Keep the original QA and never bypass source/identity validation.
        await session.refresh(item);await session.refresh(flow)
        code=exc.code if isinstance(exc,(Invalid,Conflict)) else 'AUTOMATIC_REPAIR_FAILED'
        if code=='AUTOMATIC_REPAIR_FAILED':
            import logging
            logging.getLogger(__name__).warning('Automatic preview repair failed: %s',type(exc).__name__)
        attempt={**attempt,'status':'REVIEW_REQUIRED','errorCode':code}
        changed=False
    else:attempt={**attempt,'status':'QUEUED' if changed else 'NOT_APPLICABLE'}
    item.data_json={**item.data_json,'automaticRepairs':[*attempted,attempt]}
    return changed
