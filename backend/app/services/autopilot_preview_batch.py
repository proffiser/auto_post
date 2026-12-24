"""One reusable, bounded preview workspace for a confirmed topic; never edit its live schedule."""
from copy import deepcopy
from datetime import datetime
from app.core.errors import Invalid
from app.services.autopilot_config import configuration,state,update_state,strategy_hash,preview_only


async def prepare(session,parent,count):
    from app.services import autopilot_service as service
    from app.services.auto_creatives import queue_job,utc
    from app.db.models import utcnow
    from app.db.auto_creative_models import CreativeFlow
    from app.services.ai_policy import identifier
    service.require_enabled();cfg=configuration(parent);s=state(parent);fingerprint=strategy_hash(cfg)
    from app.schemas.autopilot import CampaignProfile
    from app.services.autopilot_campaigns import own_campaign
    campaign=await own_campaign(session,parent.user_id,cfg.campaign_id)
    if CampaignProfile.model_validate(campaign.settings_json)!=CampaignProfile.model_validate(s.get('campaignSnapshot') or {}):
        raise Invalid('Требования кампании изменились. Подтвердите актуальные настройки темы.','CAMPAIGN_SETTINGS_CHANGED')
    if parent.status=='ARCHIVED':raise Invalid('Этот поток в архиве. Сначала создайте его копию.','FLOW_ARCHIVED')
    if (s.get('confirmedStrategyHash')!=fingerprint or s.get('interpretationHash')!=fingerprint or not s.get('interpretation')
            or s['interpretation'].get('clarification')):
        raise Invalid('Сначала подтвердите понимание темы в настройках потока.','STRATEGY_CONFIRMATION_REQUIRED')
    pause=s.get('aiControlPause')
    if pause:
        raise Invalid('AI-анализ этой темы приостановлен. Проверьте лимит или причину остановки в обзоре.','PREVIEW_AI_PAUSED')
    target=parent if preview_only(parent) else None
    if target is None:
        ident=identifier(s.get('previewWorkspaceId'))
        candidate=await session.get(CreativeFlow,ident,with_for_update=True) if ident else None
        if (candidate and candidate.user_id==parent.user_id and candidate.status!='ARCHIVED' and preview_only(candidate)
                and state(candidate).get('previewParentFlowId')==str(parent.id)
                and strategy_hash(configuration(candidate))==fingerprint
                and state(candidate).get('campaignSnapshot')==s.get('campaignSnapshot')):
            target=candidate
    created=target is None;extended=False
    if created:
        value=cfg.model_copy(update={'name':(parent.name[:140]+' · Превью')[:160],
            'publishing':cfg.publishing.model_copy(update={'mode':'PREVIEW_ONLY','preview_count':count,
                'account_ids':[],'account_group_ids':[],'saved_view_ids':[]}),
            'approval_mode':'CALIBRATION','variants_per_idea':1})
        target=await service.save(session,parent.user_id,value)
        assert strategy_hash(configuration(target))==fingerprint
        update_state(target,interpretation=deepcopy(s['interpretation']),interpretationHash=fingerprint,
            exampleEvidence=deepcopy(s.get('exampleEvidence')),previewParentFlowId=str(parent.id),
            confirmationInheritedFromFlowId=str(parent.id))
        await service.confirm(session,target,fingerprint)
        update_state(parent,previewWorkspaceId=str(target.id))
    else:
        if state(target).get('aiControlPause'):
            raise Invalid('AI-анализ пробного подбора приостановлен. Проверьте его лимит в обзоре.','PREVIEW_AI_PAUSED')
        goal=configuration(target).publishing.preview_count
        if count>goal:
            config=configuration(target);new=config.model_copy(update={'publishing':config.publishing.model_copy(update={'preview_count':count})})
            update_state(target,configuration=new.model_dump(mode='json',by_alias=True))
            extended=True
        # A smaller request opens the existing results rather than discarding
        # finished previews or silently purchasing a second search/analysis.
    cooldowns={k:[state(target).get(k),s.get(k)] for k in ('providerUnavailableUntil','youtubeDownloadUnavailableUntil','aiUnavailableUntil')}
    if target.status!='ACTIVE':
        await service.start(session,target)
    elif extended:
        await queue_job(session,target,'AUTOPILOT_RECONCILE',key='preview-count:'+str(configuration(target).publishing.preview_count))
    future={}
    for key,values in cooldowns.items():
        dates=[]
        for value in values:
            try:
                if value and utc(datetime.fromisoformat(value))>utcnow():dates.append(utc(datetime.fromisoformat(value)))
            except (TypeError,ValueError):pass
        if dates:future[key]=max(dates).isoformat()
    update_state(target,**future)
    await session.flush();return target
