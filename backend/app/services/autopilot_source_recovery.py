"""Recheck sources after policy changes and retire routine candidate rejections without operator chores."""
import uuid
from app.core.errors import Invalid,Conflict
from app.db.models import MediaAsset,utcnow
from app.db.auto_creative_models import VideoSuitabilityAnalysis
from app.services.autopilot_exceptions import resolve,report
from app.services.creative_search import brief_for,brief_hash

ROUTINE_REJECTIONS={'CANDIDATE_REJECTED','VIDEO_GATE_REJECTED','SOURCE_TOO_SHORT','OPEN_LICENSE_NOT_VERIFIED'}


async def retire_unusable_montage(session,flow,item):
    """Consume only a completed, diagnosed source-planning refusal; retain real failures."""
    from sqlalchemy import select
    from app.db.models import StudioMediaJob
    from app.db.auto_creative_models import FlowItem,FlowSource
    from app.services.autopilot_config import configuration
    from app.services.autopilot_orchestrator import event
    if item.data_json.get('recoveryHandled'):return True
    if item.kind!='IDEA' or not item.analysis_job_id or not item.source_id or item.data_json.get('autopilotLegacy'):return False
    job=await session.get(StudioMediaJob,item.analysis_job_id)
    source=await session.get(FlowSource,item.source_id)
    if (not job or job.status!='failed' or job.kind!='creative_analysis' or job.user_id!=flow.user_id
            or not source or source.creative_flow_id!=flow.id or source.asset_id!=job.asset_id):return False
    evidence=(job.result_json or {}).get('montageDiagnostics')
    if not isinstance(evidence,dict):return False
    reason=evidence.get('reason');count=evidence.get('candidateCount')
    if (type(count) is not int or count<0 or reason not in {'NO_COMPLETE_WINDOW','TIMELINE_REJECTED'}
            or reason=='NO_COMPLETE_WINDOW' and count!=0
            or reason=='TIMELINE_REJECTED' and (not count or not evidence.get('timelineRejections'))):return False
    if await session.scalar(select(FlowItem.id).where(FlowItem.creative_flow_id==flow.id,
            FlowItem.analysis_job_id==job.id,FlowItem.kind=='VARIANT').limit(1)):return False
    cfg=configuration(flow)
    selected=source.metadata_json.get('autopilotSelectedAsset') or source.asset_id in cfg.strategy.source_asset_ids
    if evidence.get('minimumSeconds')!=cfg.min_seconds or evidence.get('maximumSeconds')!=cfg.max_seconds:
        if selected:
            item.data_json={**item.data_json,'autopilotPlanningAttempts':0,
                'autopilotPlanningRetryPending':True,'autopilotPlanningRetryAt':None}
            await resolve(session,flow,code='SELECTED_SOURCE_MONTAGE_UNSUITABLE',item=item)
        return False
    # A primary planner refusal is not evidence that the file itself is unusable.
    # Exhaust cached local alternatives before allowing another paid discovery cycle.
    from app.services.cache_recovery import request_recovery
    from app.schemas.autopilot import CacheRecoveryRequest
    await resolve(session,flow,code='PLANNING_FAILED',item=item)
    try:
        await request_recovery(session,flow,item,CacheRecoveryRequest())
    except (Invalid,Conflict) as exc:
        from app.services.autopilot_config import update_state
        update_state(flow,montageRecoveryHold=True)
        item.stage='NEEDS_ATTENTION'
        item.data_json={**item.data_json,'primaryPlannerFailed':True,'recoveryUnavailable':True}
        item.error_message=exc.detail
        await report(session,flow,'CACHE_RECOVERY_UNAVAILABLE',exc.detail,item=item,category='EDITING',
                     action='Создать ролик из сохранённого анализа',retry=False)
    return True


async def retire(session,flow,item,code,message):
    from app.services.autopilot_orchestrator import event
    item.stage='SKIPPED';item.error_message=message
    if code in ROUTINE_REJECTIONS:await resolve(session,flow,item=item)
    else:await report(session,flow,code,message,item=item,category='SOURCE',retry=False,action='Выбрать другой источник')
    event(flow,'Исходник не подошёл — продолжаем с другими материалами',item=item)


async def refresh_changed_policy(session,flow,item):
    if item.kind!='IDEA':return False
    if item.stage in {'SKIPPED','REJECTED'}:
        # These candidates have already been retired. An unavailable provider
        # remains a separate flow-level exception; published variants are not touched.
        await resolve(session,flow,item=item);return True
    if item.stage not in {'NEEDS_ATTENTION','CHECKING'} or item.analysis_job_id or not item.data_json.get('videoGateId'):return False
    previous=await session.get(VideoSuitabilityAnalysis,uuid.UUID(item.data_json['videoGateId']))
    if not previous or previous.brief_hash==brief_hash(brief_for(flow)):return False
    from app.services.autopilot_orchestrator import job_allowed
    if not job_allowed(flow,'VIDEO_ANALYSIS'):
        await resolve(session,flow,item=item);return True
    if item.data_json.get('feedbackRejected'):
        await retire(session,flow,item,'CANDIDATE_REJECTED','Вы отклонили этот исходник');return True
    from app.services import auto_creatives as auto
    from app.services.auto_creative_search import request_video_check,creation_operation,create_when_allowed
    if not auto.config(flow).search_brief:return False
    try:
        async with session.begin_nested():
            scoped=auto.AtomicSession(session)
            asset=await session.get(MediaAsset,previous.asset_id) if previous.asset_id else None
            from app.services.storage import storage
            if asset and (asset.user_id!=flow.user_id or asset.status!='ready' or not asset.source_path
                    or not storage.path(asset.source_path).is_file() or asset.metadata_json.get('quarantineExpired')):asset=None
            gate=await request_video_check(scoped,flow,item,asset=asset,retry=True)
            if previous.status not in {'PASS','WARN','REJECT','FAILED'}:
                previous.status='FAILED';previous.error_code='VIDEO_GATE_POLICY_SUPERSEDED'
                previous.error_message='Правила проверки обновлены. Материал проверяется по актуальным правилам.'
                previous.finished_at=utcnow()
            if gate.status in {'PASS','WARN'}:
                operation=await creation_operation(session,flow,item)
                if operation and operation.status in {'FAILED','BLOCKED'}:
                    from app.services.auto_creative_sources import request_creation
                    from app.schemas.auto_creatives import CandidateCreation
                    await request_creation(scoped,flow,item,CandidateCreation(creative_flow_id=flow.id,retry=True),flow.user_id)
                else:await create_when_allowed(scoped,flow,item,gate)
            await resolve(session,flow,item=item)
    except (Invalid,Conflict) as exc:
        await session.refresh(item);await retire(session,flow,item,exc.code,exc.detail)
    return True
