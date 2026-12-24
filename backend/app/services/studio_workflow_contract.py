"""Compatibility mapping. Existing files, IDs, queues and publications stay put."""
from app.schemas.studio_workflow import WorkflowInput
from app.schemas.auto_creatives import FlowInput

VERSION = 1


def project_type(workflow):
    if workflow.auto_repeat:
        return 'AUTO_FLOW'
    return {'SMART_CLIPS': 'SMART_CLIPS', 'MULTI_SOURCE': 'MULTI_SOURCE',
            'VARIANTS_ONLY': 'VARIANTS_ONLY'}.get(workflow.source_mode, 'ONE_TIME')


def flow_input(workflow: WorkflowInput) -> FlowInput:
    generation = workflow.variant_settings.model_dump(by_alias=True, exclude={'variation_mode', 'strategies', 'similarity_threshold'})
    generation.update(semanticAnalysis=True, captionStyle=workflow.design_settings.caption_style, cta=workflow.design_settings.cta)
    brief = workflow.search_brief.model_copy(deep=True)
    if not brief.topic_description:
        brief.topic_description = 'Сохранить содержание и связный сюжет выбранного пользователем видео. Найти сильное начало и понятную развязку.'
    # Manual choices must not be discarded because their file has no publication date.
    if workflow.source_mode != 'SEARCH':
        brief.freshness_hours = None
        brief.max_duration_seconds = None
    publishing = workflow.publishing_settings.model_copy(update={'auto_schedule': False})
    return FlowInput(name=workflow.name,vertical=workflow.vertical,allowed_geos=workflow.allowed_geos,
        responsible_text=workflow.responsible_text,forbidden_claims=workflow.forbidden_claims,
        age_restriction=workflow.age_restriction, topic_description=brief.topic_description, search_brief=brief,
        language=workflow.language, platforms=workflow.platforms, geo=workflow.geo,
        campaign_id=workflow.campaign_id, account_group_ids=workflow.account_group_ids,
        execution_mode=workflow.approval_mode if workflow.auto_repeat else 'MANUAL',
        approval_mode='AUTO' if workflow.approval_mode == 'AUTO' else 'ALL',
        generation_settings=generation, localization_settings=workflow.design_settings.localization,
        publishing_settings=publishing,
        discovery_settings={'automatic': workflow.source_mode == 'SEARCH',
                            'scan_hours':workflow.search_interval_hours,
                            'sources': ['youtube'] if workflow.source_mode == 'SEARCH' else ['manual']})


def read_workflow(project,flow=None):
    settings = project.settings_json or {}
    if settings.get('workflow'):
        inherited=workflow_from_flow(flow).model_dump(mode='json',by_alias=True) if flow else {}
        return WorkflowInput.model_validate({**inherited,**settings['workflow']})
    # A lossless lazy adapter for pre-unification projects; never rewrite their settings.
    return WorkflowInput(name=project.name[:160], source_mode='VARIANTS_ONLY' if
        settings.get('creativeVariationEnabled') or settings.get('uniquization') else 'UPLOAD')


def workflow_from_flow(flow):
    from app.services.auto_creatives import config
    cfg = config(flow)
    return WorkflowInput(name=cfg.name, source_mode='SEARCH', search_brief=cfg.search_brief or {},
        vertical=cfg.vertical,allowed_geos=cfg.allowed_geos,responsible_text=cfg.responsible_text,
        forbidden_claims=cfg.forbidden_claims,age_restriction=cfg.age_restriction,search_interval_hours=cfg.discovery_settings.scan_hours,
        language=cfg.language, platforms=cfg.platforms, geo=cfg.geo, campaign_id=cfg.campaign_id,
        auto_repeat=True, approval_mode=cfg.execution_mode,
        account_group_ids=cfg.account_group_ids, publishing_settings=cfg.publishing_settings,
        variant_settings=cfg.generation_settings.model_dump(),
        design_settings={'caption_style': cfg.generation_settings.caption_style, 'cta': cfg.generation_settings.cta,
                         'localization': cfg.localization_settings})
