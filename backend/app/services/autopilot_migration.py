"""One read-only adapter for CLI/UI migration; Studio's saved workflow is authoritative."""
import uuid
from sqlalchemy import select
from app.db.auto_creative_models import FlowSource,FlowItem
from app.schemas.autopilot import AutopilotInput,ContentStrategy,PublishSettings,DesignProfile


async def migration_draft(session,flow,campaign_id=None):
    from app.services.auto_creatives import config
    from app.services.studio_channel_profile import flow_project
    from app.services.studio_workflow_contract import read_workflow
    from app.services.autopilot_campaigns import import_labels
    old=config(flow);project=await flow_project(session,flow)
    workflow=read_workflow(project,flow) if project else None
    brief=workflow.search_brief if workflow else old.search_brief
    pub=workflow.publishing_settings if workflow else old.publishing_settings
    generation=workflow.variant_settings if workflow else old.generation_settings
    design=DesignProfile().model_dump(mode='json',by_alias=True)
    design.update(workflow.design_settings.model_dump(mode='json',by_alias=True) if workflow else {
        'captionStyle':generation.caption_style,'cta':generation.cta,
        'localization':old.localization_settings.model_dump(mode='json',by_alias=True)})
    if not design.get('banner') and old.banner_settings:
        design['banner']=dict(old.banner_settings)
    topic=(workflow.channel_profile.description if workflow and workflow.channel_profile else None) or (brief.topic_description if brief else None) or old.topic_description or old.theme or flow.name
    platforms=workflow.platforms if workflow else old.platforms
    selected_campaign=campaign_id
    if not selected_campaign:
        # Importing existing labels is metadata-only; it never confirms rules.
        campaigns=await import_labels(session,flow.user_id)
        matching=[c for c in campaigns if set(platforms)<=set(c.settings_json.get('platforms',[]))]
        preferred=next((c for c in matching if str(c.id)==str(old.campaign_id) or c.name.casefold() in {old.name.casefold(),old.theme.casefold()}),None)
        selected_campaign=preferred.id if preferred else matching[0].id if len(matching)==1 else None
    sources=list(await session.scalars(select(FlowSource).where(FlowSource.creative_flow_id==flow.id,FlowSource.rights_confirmed.is_(True))))
    draft=AutopilotInput(name=flow.name,campaign_id=selected_campaign or uuid.UUID(int=0),
        strategy=ContentStrategy(topic_description=topic,negative_description=brief.negative_description if brief else old.negative_description,
            content_types=brief.desired_content_types if brief else old.content_types,source_language=brief.language if brief else 'any',
            freshness_hours=brief.freshness_hours if brief else 168,min_views=brief.min_views if brief else 0,
            source_asset_ids=[s.asset_id for s in sources]),
        approval_mode='CALIBRATION')
    result=draft.model_dump(mode='json',by_alias=True)
    channel=workflow.channel_profile if workflow else None
    result['strategy']['sourceChannelIds']=list(channel.source_channel_ids if channel and channel.source_channel_ids else brief.seed_channels if brief else [])
    if channel:
        result['strategy']['positiveExamples']=[v.model_dump(mode='json',by_alias=True) for v in channel.positive_examples]
        result['strategy']['negativeExamples']=[v.model_dump(mode='json',by_alias=True) for v in channel.negative_examples]
    elif brief:
        result['strategy']['positiveExamples']=[{'url':v,'comment':''} for v in brief.positive_examples]
    # This is an editable migration draft, not a saved v2 configuration. Keep
    # old values even when the new interval policy cannot fit them; the normal
    # save validator requires an explicit correction instead of silently
    # changing a publish window, volume, banner or duration.
    result['publishing']={**PublishSettings().model_dump(mode='json',by_alias=True),
        'platforms':platforms,'accountIds':[str(v) for v in pub.account_ids],
        'accountGroupIds':workflow.account_group_ids if workflow else old.account_group_ids,
        'savedViewIds':[str(pub.saved_view_id)] if pub.saved_view_id else [],
        'postsPerDay':pub.per_account_daily,'windowStart':pub.window_start,'windowEnd':pub.window_end,
        'timezone':pub.timezone,'randomizeMinutes':pub.randomize_minutes,
        'autoDescription':pub.auto_description,'caption':pub.caption,'hashtags':list(pub.hashtags)}
    result.update(design=design,variantsPerIdea=generation.variants,
        minSeconds=generation.min_seconds,maxSeconds=generation.max_seconds)
    if not selected_campaign:result['campaignId']=''
    return result
