"""Configurable routing; strict environment isolation with an explicit override."""
import hashlib,json
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass,replace
from decimal import Decimal
from uuid import UUID
from app.core.config import settings
from app.core.errors import Invalid


class AIControlError(Invalid):
    def __init__(self,code,message=None):
        super().__init__(message or {
            'AI_ENVIRONMENT_DISABLED':'ИИ-запросы этого окружения выключены.',
            'AI_ENVIRONMENT_NOT_CONFIGURED':'Проверьте серверную настройку ключа и проекта ИИ для этого окружения.',
            'AI_SHARED_KEY_BLOCKED':'Общий ключ между окружениями запрещён. Подключите отдельный проект ИИ.',
            'AI_SCOPE_REQUIRED':'Не определён владелец ИИ-запроса.',
            'AI_PRICE_NOT_CONFIGURED':'Не настроена расчётная стоимость модели. ИИ-анализ приостановлен.',
            'AI_BUDGET_EXCEEDED':'AI-лимит потока исчерпан. Обработка продолжится после обновления лимита.',
            'AI_CIRCUIT_BREAKER_OPEN':'ИИ-анализ временно остановлен из-за повторных сбоев или роста расходов.',
            'DUPLICATE_RETRY_BLOCKED':'Повтор такого же ИИ-запроса остановлен: данные и параметры не изменились.',
            'AI_REQUEST_IN_PROGRESS':'Такая проверка уже выполняется. Дождитесь результата.',
            'AI_BATCH_PENDING':'Фоновая ИИ-проверка поставлена в очередь.',
            'AI_BATCH_DISABLED':'Фоновая обработка AI не включена для этого окружения.',
        }.get(code,'ИИ-проверка не завершена.'),code)


def identifier(value):
    try:return UUID(str(value)) if value is not None else None
    except (ValueError,TypeError):return None


def canonical(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),default=str)


def digest(value):return hashlib.sha256(canonical(value).encode()).hexdigest()


@dataclass(frozen=True)
class AIContext:
    user_id:object=None
    flow_id:object=None
    operation_id:object=None
    campaign_id:object=None
    candidate_id:object=None
    source_id:object=None
    variant_id:object=None
    source_checksum:str|None=None
    frame_count:int=0
    execution_mode:str='REALTIME'
    cache_kind:str='request'
    cache_version:str='v1'
    ttl_seconds:int|None=None
    previous_request_id:str|None=None
    retry_reason:str|None=None
    changed_parameters:dict|None=None
    budget_bucket:str='discovery'
    urgent:bool=False
    force_recheck:bool=False
    allow_paid_ai_calls:bool=True
    cache_only_recovery:bool=False


ai_context:ContextVar[AIContext]=ContextVar('ai_context',default=AIContext())
paid_calls_forbidden:ContextVar[bool]=ContextVar('ai_paid_calls_forbidden',default=False)


def require_paid_ai_allowed(context=None):
    if paid_calls_forbidden.get() or not (context or ai_context.get()).allow_paid_ai_calls:
        raise AIControlError('PAID_AI_CALL_BLOCKED_BY_OPERATION_POLICY',
            'Платный AI запрещён для восстановления из сохранённого анализа.')


def require_metered_provider(provider):
    require_paid_ai_allowed()
    if settings.autocreative_resource_control_enabled and ai_context.get().operation_id:
        raise AIControlError('UNMETERED_AI_PROVIDER_BLOCKED',
            'Платная озвучка этого провайдера не подключена к бюджету операции. Используется доступный бесплатный вариант.')


@contextmanager
def scoped_context(context=None,**changes):
    value=replace(context or ai_context.get(),**changes)
    token=ai_context.set(value)
    policy=paid_calls_forbidden.set(paid_calls_forbidden.get() or not value.allow_paid_ai_calls)
    try:yield value
    finally:
        paid_calls_forbidden.reset(policy)
        ai_context.reset(token)


def job_context(kind):
    """Bind every nested model call, including manual Studio jobs, to its owner."""
    from functools import wraps
    def decorate(function):
        @wraps(function)
        async def wrapped(job_id,*args,**kwargs):
            from app.db.base import SessionMaker
            from app.db.models import StudioMediaJob,MediaAsset
            from app.db.auto_creative_models import CreativeFlowJob,CreativeFlow,FlowItem,FlowSource
            async with SessionMaker() as session:
                job=await session.get(StudioMediaJob if kind=='studio' else CreativeFlowJob,identifier(job_id))
                if job is None:return
                flow_id=identifier((job.payload_json or {}).get('creativeFlowId')) if kind=='studio' else job.creative_flow_id
                flow=await session.get(CreativeFlow,flow_id) if flow_id else None
                owner=job.user_id if kind=='studio' else flow.user_id if flow else None
                if flow and flow.user_id!=owner:raise AIControlError('AI_SCOPE_REQUIRED')
                if kind=='studio' and flow and job.kind=='creative_analysis':
                    from app.services.autopilot_config import is_autopilot
                    if is_autopilot(flow):
                        from app.services.autopilot_optimization import require_deficit
                        try:await require_deficit(session,flow)
                        except Exception as error:
                            if getattr(error,'code',None)!='CONTENT_BUFFER_FULL':raise
                            job.status='waiting_buffer';job.error_message=error.detail
                            await session.commit();return
                item=await session.get(FlowItem,job.entity_id) if kind=='flow' and job.entity_id else None
                source=await session.get(FlowSource,item.source_id) if item and item.source_id else None
                parent=await session.get(FlowItem,item.parent_id) if item and item.parent_id else None
                winner=kind=='flow' and (job.stage=='WINNER_MUTATION' or bool(item and (item.data_json or {}).get('mutation'))
                    or bool(parent and (parent.data_json or {}).get('mutation')))
                asset_id=job.asset_id if kind=='studio' else source.asset_id if source else None
                asset=await session.get(MediaAsset,asset_id) if asset_id else None
                if asset and asset.user_id!=owner:raise AIControlError('AI_SCOPE_REQUIRED')
                checksum=None
                if asset:
                    from app.services.ai_cache import file_checksum
                    from app.services.storage import storage
                    try:checksum=await file_checksum(storage.path(asset.source_path))
                    except OSError:checksum=None  # The job's existing file validation reports the missing source.
                campaign=identifier((flow.settings_json or {}).get('campaignId') or (flow.settings_json or {}).get('campaign_id')) if flow else None
                operation_id=getattr(job,'operation_id',None) if kind=='flow' else identifier((job.payload_json or {}).get('productionOperationId'))
                if operation_id is None and flow:
                    operation_id=identifier((flow.settings_json or {}).get('autopilot',{}).get('productionOperationId'))
                if operation_id and flow and kind=='flow' and job.stage in {'ADVANCE','FINAL_CAPTION'}:
                    from app.services.production_operations import enabled as resource_control
                    if resource_control():
                        from app.db.resource_models import AutoCreativeProductionOperation
                        previous=await session.get(AutoCreativeProductionOperation,operation_id)
                        current_id=identifier((flow.settings_json or {}).get('autopilot',{}).get('productionOperationId'))
                        current=await session.get(AutoCreativeProductionOperation,current_id) if current_id else None
                        if previous and previous.status=='COMPLETED' and current and current.active_slot and current.user_id==owner:
                            operation_id=current.id
                context=AIContext(user_id=owner,flow_id=flow_id,operation_id=operation_id,campaign_id=campaign,
                    allow_paid_ai_calls=(job.payload_json or {}).get('allow_paid_ai_calls',True) if kind=='studio' else True,
                    source_id=asset_id,source_checksum=checksum,candidate_id=item.candidate_id if item else None,
                    variant_id=item.variant_id if item else None,
                    budget_bucket=('winner_mutation' if winner else
                        (job.payload_json or {}).get('aiBudgetBucket','discovery') if kind=='studio' else 'discovery'))
                if flow:
                    from app.services.autopilot_config import is_autopilot,configuration,state
                    cfg=configuration(flow) if is_autopilot(flow) else None
                    background=bool(cfg and cfg.optimization and cfg.optimization.batch_background_analysis)
                    manual_search=kind=='flow' and job.stage=='DISCOVERY' and not job.key.rsplit(':',1)[-1].isdigit()
                    urgent=bool((job.payload_json or {}).get('urgent')) if kind=='studio' else job.stage not in {'DISCOVERY','VIDEO_ANALYSIS'} or bool(state(flow).get('manualRunKey')) or manual_search
                    context=replace(context,execution_mode='BATCH' if background and not urgent else 'REALTIME',urgent=urgent)
                    from app.services.production_operations import enabled as resource_control
                    if resource_control() and operation_id:
                        # A finite production deadline cannot wait for an
                        # unrelated overnight batch; library jobs may still batch.
                        context=replace(context,execution_mode='REALTIME',urgent=True)
            with scoped_context(context):return await function(job_id,*args,**kwargs)
        return wrapped
    return decorate


def credentials(*,read_only=False):
    require_paid_ai_allowed()
    if not read_only and not settings.ai_requests_enabled:raise AIControlError('AI_ENVIRONMENT_DISABLED')
    environment=settings.ai_environment.lower()
    key=settings.openai_api_key.get_secret_value()
    if environment not in {'production','staging','development'} or not key:
        raise AIControlError('AI_ENVIRONMENT_NOT_CONFIGURED')
    if any(ord(c)<33 or ord(c)>126 for c in key+settings.openai_project_id):
        raise AIControlError('AI_ENVIRONMENT_NOT_CONFIGURED')
    fingerprint=hashlib.sha256(key.encode()).hexdigest()
    # Temporary server-side exception authorized by the operator. This only
    # relaxes credential isolation; enablement, budgets and breakers still apply.
    if settings.ai_allow_shared_credentials:
        return key,settings.openai_project_id,environment,'key_'+fingerprint[:12]
    if not settings.openai_project_id:raise AIControlError('AI_ENVIRONMENT_NOT_CONFIGURED')
    try:registry=json.loads(settings.ai_environment_key_fingerprints_json)
    except ValueError:raise AIControlError('AI_ENVIRONMENT_NOT_CONFIGURED') from None
    if not isinstance(registry,dict):raise AIControlError('AI_ENVIRONMENT_NOT_CONFIGURED')
    if any(other!=environment and expected==fingerprint for other,expected in registry.items()):
        raise AIControlError('AI_SHARED_KEY_BLOCKED')
    if registry.get(environment)!=fingerprint or environment!='production' and not registry.get('production'):
        raise AIControlError('AI_ENVIRONMENT_NOT_CONFIGURED')
    return key,settings.openai_project_id,environment,'key_'+fingerprint[:12]


def configured():
    return bool(settings.ai_requests_enabled and (settings.openai_project_id or settings.ai_allow_shared_credentials)
        and settings.openai_api_key.get_secret_value())


def provider_headers(auth):
    key,project,_,_=auth
    headers={'Authorization':'Bearer '+key}
    # With a shared legacy key, use its existing default project when the
    # operator has not specified a project. Never send an empty project header.
    if project:headers['OpenAI-Project']=project
    return headers


OPERATIONS={
    'query_plan':'SEARCH_QUERY_GENERATION','candidate_semantic':'METADATA_RERANK',
    'video_suitability':'VIDEO_GATE','audio_analysis':'AUDIO_ANALYSIS','variant_qa':'FINAL_QA',
    'variant_plan':'VARIANT_PLANNING','description':'DESCRIPTION_GENERATION',
    'creative_search_plan':'SEARCH_QUERY_GENERATION','autopilot_strategy':'SEARCH_QUERY_GENERATION',
    'creative_semantic_relevance':'METADATA_RERANK','autopilot_candidate_ranking':'METADATA_RERANK',
    'reference_dna_suggestion':'THUMBNAIL_CLASSIFICATION',
    'creative_video_frames':'VIDEO_GATE','creative_video_suitability':'VIDEO_GATE',
    'autocreative_unified_gate':'VIDEO_GATE','autocreative_gate_escalation':'VIDEO_GATE_ESCALATION',
    'autocreative_gameplay_overlay_evidence':'VIDEO_GATE_ESCALATION',
    'autocreative_final_qa':'FINAL_QA','autopilot_final_caption':'DESCRIPTION_GENERATION',
    'creative_audio_role':'AUDIO_ANALYSIS','creative_music_boundaries':'AUDIO_ANALYSIS',
    'creative_content_type':'VARIANT_PLANNING','creative_scene_meaning_v3':'VARIANT_PLANNING',
    'creative_speech_context':'VARIANT_PLANNING','creative_hooks':'VARIANT_PLANNING',
    'creative_translation':'DESCRIPTION_GENERATION',
}
OUTPUT_LIMITS={'SEARCH_QUERY_GENERATION':300,'METADATA_RERANK':300,'THUMBNAIL_CLASSIFICATION':300,
    'VIDEO_GATE':600,'VIDEO_GATE_ESCALATION':600,'AUDIO_ANALYSIS':600,'VARIANT_PLANNING':1000,
    'FINAL_QA':400,'DESCRIPTION_GENERATION':400}


@dataclass(frozen=True)
class ModelRoute:
    operation:str
    primary_model:str
    fallback_model:str|None
    max_output_tokens:int
    temperature:float|None
    image_detail:str
    daily_limit:int
    cost_priority:str


class AIModelRouter:
    def route(self,operation,*,escalation=False):
        kind=OPERATIONS.get(operation,operation if operation in OUTPUT_LIMITS else 'VARIANT_PLANNING')
        model=settings.creative_audio_model if kind=='AUDIO_ANALYSIS' else settings.creative_text_model
        base={'primary_model':model,'fallback_model':None,'max_output_tokens':OUTPUT_LIMITS[kind],
              'temperature':None,'image_detail':settings.video_ai_escalation_detail if escalation else settings.video_ai_default_detail,
              'daily_limit':0,'cost_priority':'LOW_COST'}
        try:overrides=json.loads(settings.ai_model_routes_json).get(kind,{})
        except (ValueError,AttributeError):raise AIControlError('AI_ENVIRONMENT_NOT_CONFIGURED') from None
        if set(overrides)-set(base):raise AIControlError('AI_ENVIRONMENT_NOT_CONFIGURED')
        base.update(overrides)
        if not 1<=int(base['max_output_tokens'])<=6000:raise AIControlError('AI_ENVIRONMENT_NOT_CONFIGURED')
        if escalation and base['fallback_model']:base['primary_model']=base['fallback_model']
        return ModelRoute(operation=kind,**base)


MODE_DEFAULTS={
    'ECONOMY':{'buffer_days':3,'target_pass_sources_per_run':2,'max_full_video_analyses_per_run':4,
        'variants_per_source':2,'ai_final_qa_variants':1,'audio_ai_max_calls_per_source':1},
    'BALANCED':{'buffer_days':5,'target_pass_sources_per_run':3,'max_full_video_analyses_per_run':6,
        'variants_per_source':3,'ai_final_qa_variants':2,'audio_ai_max_calls_per_source':1},
    'MAX_QUALITY':{'buffer_days':7,'target_pass_sources_per_run':5,'max_full_video_analyses_per_run':10,
        'variants_per_source':5,'ai_final_qa_variants':3,'audio_ai_max_calls_per_source':2}}


def mode_profile(mode):
    mode='MAX_QUALITY' if mode=='MAXIMUM' else mode
    if mode not in MODE_DEFAULTS:raise AIControlError('AI_ENVIRONMENT_NOT_CONFIGURED')
    try:overrides=json.loads(settings.ai_mode_profiles_json).get(mode,{})
    except (ValueError,AttributeError):raise AIControlError('AI_ENVIRONMENT_NOT_CONFIGURED') from None
    result={**MODE_DEFAULTS[mode],**overrides}
    if set(overrides)-set(MODE_DEFAULTS[mode]) or any(not isinstance(v,int) or v<0 for v in result.values()):
        raise AIControlError('AI_ENVIRONMENT_NOT_CONFIGURED')
    return result
