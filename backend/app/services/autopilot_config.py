"""Translate the product contract into existing flow/search/Studio settings."""
import hashlib,json
from app.schemas.autopilot import AutopilotInput,CampaignProfile
from app.schemas.auto_creatives import FlowInput
from app.schemas.creative_search import SearchBrief

VERSION=2


def is_autopilot(flow):
    return (flow.settings_json or {}).get('autopilot',{}).get('version')==VERSION


def state(flow):
    return dict((flow.settings_json or {}).get('autopilot') or {})


def configuration(flow):
    return AutopilotInput.model_validate(state(flow)['configuration'])


def preview_only(flow):
    return is_autopilot(flow) and configuration(flow).publishing.mode=='PREVIEW_ONLY'


def selected_files_only(flow):
    strategy=configuration(flow).strategy
    return strategy.source_policy=='EXPLICIT_SOURCES' and bool(strategy.source_asset_ids) and not strategy.source_channel_ids


def strategy_hash(value):
    data=value.strategy.model_dump(mode='json',by_alias=True)
    if data.get('sourcePolicy')=='EXPLICIT_SOURCES':data.pop('sourcePolicy',None)
    # Popularity is a local discovery constraint, not a change of topic/rights.
    # Editing it must not buy another AI interpretation or reset calibration.
    data.pop('minViews',None)
    data['campaignId']=str(value.campaign_id)
    return hashlib.sha256(json.dumps(data,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def update_state(flow,**changes):
    flow.settings_json={**flow.settings_json,'autopilot':{**state(flow),**changes}}


def legacy_settings(value:AutopilotInput,campaign:CampaignProfile,previous=None):
    design=value.design or campaign.design
    brief=SearchBrief(topic_description=value.strategy.topic_description,
        negative_description=value.strategy.negative_description,
        desired_content_types=value.strategy.content_types,genre_aware=True,
        language=value.strategy.source_language,freshness_hours=value.strategy.freshness_hours,
        min_views=value.strategy.min_views,
        min_duration_seconds=value.min_seconds,max_duration_seconds=300,max_candidates=150,max_ai_checks=60,
        positive_examples=[e.url for e in value.strategy.positive_examples if e.url],
        negative_examples=[e.model_dump(mode='json',exclude_none=True) for e in value.strategy.negative_examples],
        seed_channels=value.strategy.source_channel_ids[:20],allow_black_bars=True,overlay_policy='BLOCK_ALL_FOREIGN')
    pub=value.publishing
    old=FlowInput(name=value.name,campaign_id=str(value.campaign_id),geo=campaign.geo or ['US'],language=campaign.language,
        platforms=pub.platforms,account_group_ids=pub.account_group_ids,
        topic_description=value.strategy.topic_description,search_brief=brief,execution_mode='ASSISTED',approval_mode='ALL',
        generation_settings={'variants':value.variants_per_idea,'min_seconds':value.min_seconds,'max_seconds':value.max_seconds,
            'caption_style':design.caption_style,'semantic_analysis':True},
        publishing_settings={'account_ids':pub.account_ids,'saved_view_id':pub.saved_view_ids[0] if pub.saved_view_ids else None,
            'per_account_daily':pub.posts_per_day,'window_start':pub.window_start,'window_end':pub.window_end,
            'timezone':pub.timezone,'randomize_minutes':pub.randomize_minutes,'auto_description':pub.auto_description,
            'caption':pub.caption,'hashtags':pub.hashtags},
        discovery_settings={'automatic':True,'sources':['youtube','internal'],'scan_hours':1},
        localization_settings=design.localization.model_dump(mode='json',by_alias=True) if design.localization else
            {'source_language':'auto','target_language':campaign.language,'subtitles':design.caption_style!='NONE'},
        banner_settings=design.banner.model_dump(mode='json',by_alias=True) if design.banner else {},
        responsible_text=campaign.responsible_text,forbidden_claims=campaign.forbidden_claims)
    data=old.model_dump(mode='json',by_alias=True,exclude={'name'})
    prior=(previous or {}).get('autopilot',{})
    data['autopilot']={**prior,'version':VERSION,'configuration':value.model_dump(mode='json',by_alias=True),
        'campaignSnapshot':campaign.model_dump(mode='json',by_alias=True)}
    if prior.get('confirmedStrategyHash')!=strategy_hash(value):
        data['autopilot'].update(confirmedStrategyHash=None,calibrationApprovals={},calibrationCompleted=0)
    return data


def calibrated(flow):
    cfg=configuration(flow)
    return int(state(flow).get('calibrationCompleted',0))>=cfg.calibration_target


def effective_approval_mode(flow):
    """The selected post-calibration mode applies only after actual approvals."""
    cfg=configuration(flow)
    if preview_only(flow):return 'PREVIEW_ONLY'
    if not calibrated(flow):return 'CALIBRATION'
    return cfg.after_calibration if cfg.approval_mode=='CALIBRATION' else cfg.approval_mode


def demand_budget(flow,missing):
    """One bounded demand-driven cycle; a full calendar has zero new work."""
    import math
    from app.services.ai_policy import mode_profile
    cfg=configuration(flow);opt=cfg.optimization
    quality=opt.quality_mode if opt else cfg.strategy.quality_mode
    quality='MAX_QUALITY' if quality=='MAXIMUM' else quality
    policy=mode_profile(quality);wanted=max(0,int(missing))
    if not wanted:return {'candidates':0,'semantic':0,'video':0,'queries':0,'targetPassSources':0,'topK':0,'targetVariants':0}
    cap,semantic,queries={'ECONOMY':(100,20,5),'BALANCED':(150,40,10),'MAX_QUALITY':(150,60,15)}[quality]
    expected=policy['variants_per_source']
    target=min(policy['target_pass_sources_per_run'],math.ceil(math.ceil(wanted/max(1,expected))*(opt.source_reserve_factor if opt else 1.25)))
    return {'candidates':cap,'semantic':semantic,'video':policy['max_full_video_analyses_per_run'],
        'queries':queries,'targetPassSources':target,'topK':opt.semantic_top_k if opt else 15,'targetVariants':wanted}
