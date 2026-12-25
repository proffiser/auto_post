"""Flow-owned candidate reserve; rejected/used/private material is never promoted by reuse."""
from sqlalchemy import select,or_
from app.db.models import CreativeCandidate,utcnow
from app.db.auto_creative_models import FlowItem
from app.db.resource_models import CandidateReserve
from app.services.resource_ledger import utc
from app.services.autopilot_config import configuration,strategy_hash


def _channel_matches(candidate,channels):
    return candidate.provider!='youtube' or not channels or candidate.channel_id in channels


async def available(session,flow,limit=60):
    cfg=configuration(flow);version=strategy_hash(cfg);channels=set(cfg.strategy.source_channel_ids);rows=[]
    reserves=list(await session.scalars(select(CandidateReserve).where(CandidateReserve.flow_id==flow.id,
        CandidateReserve.status.in_(['AVAILABLE','RESERVED'])).order_by(
        CandidateReserve.video_gate_status.desc().nullslast(),CandidateReserve.semantic_score.desc().nullslast()).limit(limit)))
    for row in reserves:
        if row.expires_at and utc(row.expires_at)<=utcnow():row.status='EXPIRED';continue
        if row.metadata_json.get('strategyVersion')!=version:row.status='INVALIDATED';continue
        candidate=await session.get(CreativeCandidate,row.candidate_id)
        item=await session.scalar(select(FlowItem).where(FlowItem.creative_flow_id==flow.id,FlowItem.candidate_id==row.candidate_id,FlowItem.kind=='IDEA'))
        if (not candidate or candidate.user_id!=flow.user_id or not item or item.stage in {'SKIPPED','REJECTED'}
                or item.data_json.get('feedbackRejected') or item.data_json.get('configurationSuperseded')):
            row.status='INVALIDATED';continue
        if not _channel_matches(candidate,channels):
            row.status='INVALIDATED';row.metadata_json={**row.metadata_json,'reason':'SOURCE_CHANNEL_MISMATCH'};continue
        if item.source_id or item.analysis_job_id or item.stage in {'SELECTED','DOWNLOADING','CREATING','PUBLISHED'}:
            row.status='USED';row.used_at=row.used_at or utcnow();continue
        rows.append((item,candidate,row))
    if len(rows)>=limit:return rows
    # Backfill unresolved results from earlier operations before another search.
    previous=await session.scalars(select(FlowItem).where(FlowItem.creative_flow_id==flow.id,FlowItem.kind=='IDEA',
        FlowItem.stage.in_(['IDEAS','CHECKING'])).order_by(FlowItem.created_at).limit(limit))
    for item in previous:
        if item.data_json.get('feedbackRejected') or item.data_json.get('configurationSuperseded'):continue
        candidate=await session.get(CreativeCandidate,item.candidate_id)
        if not candidate or candidate.user_id!=flow.user_id or candidate.provider=='internal':continue
        # A current strategy stamp is not evidence that an old result matches
        # its selected channels. Discard it before counting reserve coverage.
        if not _channel_matches(candidate,channels):continue
        reserve=await session.scalar(select(CandidateReserve).where(CandidateReserve.flow_id==flow.id,CandidateReserve.candidate_id==candidate.id))
        if reserve:continue
        reserve=CandidateReserve(flow_id=flow.id,candidate_id=candidate.id,status='AVAILABLE',
            metadata_json={'strategyVersion':version,'origin':'SAVED_CANDIDATE'})
        session.add(reserve);await session.flush();rows.append((item,candidate,reserve))
    return rows


async def update_gate(session,flow,item,gate):
    row=await session.scalar(select(CandidateReserve).where(CandidateReserve.flow_id==flow.id,CandidateReserve.candidate_id==item.candidate_id))
    if row is None:return
    row.video_gate_status=gate.status;row.source_status='READY' if gate.asset_id else 'PENDING'
    row.semantic_score=(item.data_json.get('semanticAnalysis') or {}).get('overall_relevance_score')
    if gate.status in {'REJECT','FAILED'}:row.status='BLOCKED'
    elif gate.status=='WARN':row.status='BLOCKED';row.metadata_json={**row.metadata_json,'reason':'VIDEO_GATE_WARN_REQUIRES_REVIEW'}
    elif gate.status=='PASS':row.status='USED' if item.source_id else 'AVAILABLE'


async def remember(session,flow,candidate,*,operation_id,status='AVAILABLE',reason=None):
    row=await session.scalar(select(CandidateReserve).where(CandidateReserve.flow_id==flow.id,CandidateReserve.candidate_id==candidate.id))
    if row is None:row=CandidateReserve(flow_id=flow.id,candidate_id=candidate.id);session.add(row)
    row.operation_id=operation_id;row.status=status
    row.metadata_json={**(row.metadata_json or {}),'strategyVersion':strategy_hash(configuration(flow)),'reason':reason}
    await session.flush();return row


async def coverage(session,flow,items,*,counted_ids,expected_yield):
    """Material capacity is separate from finished files; never count a source twice."""
    from app.db.models import MediaAsset,StudioMediaJob
    from app.db.auto_creative_models import VideoSuitabilityAnalysis,FlowSource
    from app.services.creative_search import brief_for,brief_hash
    from app.services.storage import storage
    from app.services.auto_creative_sources import rights,DIRECT_RIGHTS
    from app.services.creative_timeline import validate_timeline
    variants=[i for i in items if i.kind=='VARIANT']
    occupied_sources={i.source_id for i in variants if i.id in counted_ids}
    occupied_candidates={i.candidate_id for i in variants if i.id in counted_ids}
    planned=0;reserve=0;seen=set()
    for idea in items:
        if idea.kind!='IDEA' or idea.stage in {'SKIPPED','REJECTED','NEEDS_ATTENTION'} or idea.data_json.get('configurationSuperseded'):continue
        if idea.source_id in occupied_sources or idea.candidate_id in occupied_candidates:continue
        gate=await session.scalar(select(VideoSuitabilityAnalysis).where(VideoSuitabilityAnalysis.creative_flow_id==flow.id,
            VideoSuitabilityAnalysis.candidate_id==idea.candidate_id,VideoSuitabilityAnalysis.status=='PASS',
            VideoSuitabilityAnalysis.brief_hash==brief_hash(brief_for(flow))))
        if not gate or not gate.asset_id:continue
        asset=await session.get(MediaAsset,gate.asset_id)
        candidate=await session.get(CreativeCandidate,idea.candidate_id)
        if not asset or not candidate or asset.user_id!=flow.user_id or rights(candidate) not in DIRECT_RIGHTS:continue
        evidence=gate.result_json or {};checksum=evidence.get('checksum')
        if not checksum or checksum in seen or not evidence.get('video_analyzed') or not evidence.get('sampling_complete'):continue
        if asset.status!='ready' or not asset.source_path or not storage.path(asset.source_path).is_file():continue
        if (asset.metadata_json or {}).get('videoGateChecksum')!=checksum:continue
        seen.add(checksum)
        job=await session.get(StudioMediaJob,idea.analysis_job_id) if idea.analysis_job_id else None
        valid=[]
        if job and job.status=='ready':
            result=job.result_json or {}
            represented={str(i.variant_id) for i in variants if i.parent_id==idea.id}
            for plan in result.get('plans',[]):
                if str(plan.get('variantId')) in represented:continue
                if not validate_timeline(plan,(asset.duration_ms or 0)/1000,result.get('sourceWords',[]),result.get('audioFeatures'))['errors']:
                    valid.append(plan)
        if valid:planned+=len(valid)
        elif not job and not any(i.parent_id==idea.id for i in variants):reserve+=max(1,int(expected_yield))
    return {'usable_ready_variants':planned,'usable_candidate_reserve':reserve}
