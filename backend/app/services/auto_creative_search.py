"""Flow-owned search and quarantine checks using the shared collector/importer/jobs."""
import asyncio,hashlib,json,uuid
from datetime import UTC,datetime,timedelta
from types import SimpleNamespace
from sqlalchemy import select,func
from app.core.errors import Invalid
from app.db.models import (Account,CreativeCandidate,ImportJob,ImportSourceType,ImportStatus,MediaAsset,
    StudioAssetStatus,Post,PostStatus,Video,CreativeSource,StudioProjectAsset,SceneDetectionResult,utcnow)
from app.db.auto_creative_models import (CreativeFlow,FlowItem,FlowSource,CreativeSearchRun,VideoSuitabilityAnalysis,CandidateFeedback,DownloadSourceJob)
from app.schemas.creative_search import SearchBrief
from app.services.creative_search import SearchQueryPlanner,CandidateSemanticReranker,brief_for,brief_hash,metadata_rejection
from app.services.creative_understanding import SemanticAnalysisError
from app.services.storage import storage

FINAL={'PASS','WARN','REJECT','FAILED'}

def stale_ocr_failure(gate):
    from app.services.video_suitability import ANALYZER_VERSION
    return bool(gate and gate.status=='FAILED' and gate.error_code=='AI_ANALYSIS_FAILED'
        and gate.error_message=='OCR не смог проверить кадр'
        and (gate.result_json or {}).get('analyzerVersion')!=ANALYZER_VERSION)


def stale_ai_limit_failure(gate,*,at=None):
    if not (gate and gate.status=='FAILED' and gate.error_code=='AI_ANALYSIS_FAILED'
            and gate.error_message=='Дневной лимит AI-проверок исчерпан' and gate.finished_at):return False
    from app.core.config import settings
    if settings.effective_mining_ai_limit()==0:return True
    now=at or datetime.now(UTC)
    now=now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC)
    finished=gate.finished_at
    finished=finished.replace(tzinfo=UTC) if finished.tzinfo is None else finished.astimezone(UTC)
    return finished<now.replace(hour=0,minute=0,second=0,microsecond=0)


def stale_analysis_failure(gate):
    return stale_ocr_failure(gate) or stale_ai_limit_failure(gate)

async def discover(session,flow):
    from app.services.legacy_resource_guard import require_controlled
    require_controlled(flow)
    from app.services.production_operations import enabled
    if enabled():
        from app.services.autopilot_config import is_autopilot
        if is_autopilot(flow):
            from app.services.resource_discovery import discover as bounded_discover
            return await bounded_discover(session,flow)
    from app.services.autopilot_optimization import require_deficit
    await require_deficit(session,flow)
    from app.services import auto_creatives as service
    from app.api.routes.creative_mining import add_reference,ReferenceInput
    cfg=service.config(flow);brief=brief_for(flow)
    from app.services.autopilot_config import is_autopilot,demand_budget,configuration
    v2=is_autopilot(flow);budget=None
    if v2:
        from app.services.autopilot_config import selected_files_only
        if selected_files_only(flow):return
        from app.services.autopilot_source_availability import discovery_blocked
        if await discovery_blocked(session,flow):
            await session.commit();return
    if v2:
        from app.services.autopilot_views import buffer_state
        demand=await buffer_state(session,flow)
        budget=demand_budget(flow,demand['discoveryNeeded'])
    collection_limit=budget['candidates'] if budget else brief.max_candidates
    query_brief=brief.model_copy(update={'query_count':budget['queries']}) if budget else brief
    feedback=list(await session.scalars(select(CandidateFeedback).where(CandidateFeedback.creative_flow_id==flow.id)
        .order_by(CandidateFeedback.created_at.desc()).limit(30)))
    examples=[]
    if v2:
        from app.services.autopilot_preferences import search_preferences
        examples.extend(await search_preferences(session,flow))
    for f in reversed(feedback):
        c=await session.get(CreativeCandidate,f.candidate_id)
        examples.append({'type':f.feedback_type,'title':c.title if c else '', 'channel':c.channel_id if c else None,'comment':f.comment})
    run=await session.scalar(select(CreativeSearchRun).where(CreativeSearchRun.creative_flow_id==flow.id,
        CreativeSearchRun.status=='WAITING_AI').order_by(CreativeSearchRun.created_at.desc()).limit(1)) if v2 else None
    if run and brief_hash(SearchBrief.model_validate(run.brief_json))!=brief_hash(brief):
        run.status='CANCELLED';run=None
    if run is None:
        run=CreativeSearchRun(creative_flow_id=flow.id,brief_json=brief.model_dump(mode='json'),result_json={})
        session.add(run)
    run.status='RUNNING';run.error_message=None;await session.commit()
    errors=[];candidates={};origins={};planned_negatives=[]
    async def collect(c,query):
        if c.user_id!=flow.user_id:return
        candidates[c.id]=c;origins.setdefault(str(c.id),[]).append(query)
    try:
        checkpoint=(run.result_json or {}).get('metadataCheckpoint')
        if v2 and checkpoint:
            from app.services.autopilot_discovery import finish_search
            eligible=[]
            for ident in checkpoint['itemIds']:
                item=await session.get(FlowItem,uuid.UUID(ident))
                if item and item.stage not in {'REJECTED','SKIPPED'}:
                    candidate=await session.get(CreativeCandidate,item.candidate_id)
                    if candidate and candidate.user_id==flow.user_id:eligible.append((item,candidate))
            await finish_search(session,flow,run,eligible,brief,examples,checkpoint['origins'],
                checkpoint['errors'],checkpoint['filtered'],budget)
            return
        # Resolve examples before planning. A bare URL is never treated as
        # evidence about a video's story. Own winners are measured references.
        for url in ([] if v2 else brief.positive_examples):
            try:
                data=await add_reference(ReferenceInput(url=url),SimpleNamespace(id=flow.user_id),session)
                example=await session.get(CreativeCandidate,uuid.UUID(data['id']))
                examples.append({'type':'POSITIVE_EXAMPLE','title':example.title,'description':example.metadata_json.get('description','')[:2000]})
            except Exception:errors.append('EXAMPLE_UNAVAILABLE')
        if brief.growth_mode=='WINNERS':
            winners=list(await session.scalars(select(FlowItem).where(FlowItem.creative_flow_id==flow.id,FlowItem.winner_at.is_not(None)).limit(10)))
            for winner in winners:examples.append({'type':'OWN_WINNER','title':winner.title,'pattern':winner.data_json.get('plan',{}).get('strategy')})
        channels=[]
        if brief.seed_channels:
            from app.core.config import settings
            from app.services.creative_mining_provider import YouTubeProvider
            provider=YouTubeProvider(settings.youtube_api_key)
            for channel in brief.seed_channels:
                channels.append(await provider.resolve_channel(channel))
        if cfg.discovery_settings.automatic and 'youtube' in cfg.discovery_settings.sources:
            query_examples=list(examples)
            if v2:
                from app.services.autopilot_discovery import query_history
                query_examples.extend(await query_history(session,flow))
            from app.services.creative_search import plan_with_search_budget,collection_order
            plan,search_capacity=await plan_with_search_budget(session,query_brief,owner=flow.user_id,flow_id=flow.id,feedback=query_examples)
            if plan is None:
                errors.append('SEARCH_DAILY_LIMIT_REACHED')
                run.plan_json={'queries':[],'reason':'NERRA_SEARCH_BUDGET_EXHAUSTED'}
            else:
                planned_negatives=plan.negative_keywords
                run.plan_json=plan.model_dump()
            await session.commit()
            for index,query in enumerate(plan.queries[:search_capacity] if plan else []):
                if len(candidates)>=collection_limit:break
                negatives=list(dict.fromkeys([*brief.negative_keywords,*plan.negative_keywords]))[:10]
                q=query.query+' '+ ' '.join('-"'+word.replace('"','')+'"' for word in negatives)
                channel=channels[index%len(channels)] if channels else None
                try:
                    rows=await service.creative_mining.search_youtube(session,flow.user_id,q.strip(),
                        region=cfg.geo[index%len(cfg.geo)],language=None if brief.language=='any' else brief.language,
                        max_age_hours=brief.freshness_hours,channel_id=channel,
                        duration='short' if brief.max_duration_seconds and brief.max_duration_seconds<=240 else None,
                        order=collection_order(brief),
                        limit=min(50,max(5,(collection_limit+len(plan.queries)-1)//len(plan.queries))),
                        **({'video_license':'creativeCommon'} if v2 and configuration(flow).strategy.source_policy=='OPEN_LICENSES' else {}),
                        **({'hd_only':True} if brief.hd_only else {}))
                    for c in rows:
                        if c.id in candidates or len(candidates)<collection_limit:await collect(c,query.query)
                except Exception as exc:
                    errors.append(getattr(exc,'code',type(exc).__name__))
                    if getattr(exc,'code',None) in {'QUOTA_EXCEEDED','SEARCH_DAILY_LIMIT_REACHED','RATE_LIMITED'}:break
        for url in cfg.discovery_settings.manual_urls:
            try:
                data=await add_reference(ReferenceInput(url=url),SimpleNamespace(id=flow.user_id),session)
                await collect(await session.get(CreativeCandidate,uuid.UUID(data['id'])),'Ручная ссылка')
            except Exception as exc:errors.append(getattr(exc,'code',type(exc).__name__))
        if 'internal' in cfg.discovery_settings.sources:
            from app.services.creative_mining_provider import ReferenceMetadata
            posts=list(await session.scalars(select(Post).join(Account).where(Account.user_id==flow.user_id,
                Post.status==PostStatus.published).order_by(Post.actual_time.desc()).limit(50)))
            for post in posts:
                if not (post.stats_json or {}).get('collected_at'):continue
                video=await session.get(Video,post.video_id);account=await session.get(Account,post.account_id);stats=post.stats_json
                meta=ReferenceMetadata('internal',str(post.id),post.post_url or '',video.name or 'Наша публикация',post.caption or '',
                    str(account.id),account.login,post.actual_time,round(video.duration_sec or 0),stats.get('views'),stats.get('likes'),stats.get('comments'),None,cfg.language,cfg.vertical)
                c=await service.creative_mining.upsert_candidate(session,flow.user_id,meta)
                await collect(c,'Наши публикации')
        eligible=[];filtered=0;passed=0
        latest={}
        for f in feedback:latest.setdefault(f.candidate_id,f.feedback_type)
        rejected_ids={cid for cid,kind in latest.items() if kind!='SUITABLE' and (not v2 or kind not in {'BAD_EDIT','BAD_AUDIO'})}
        for c in candidates.values():
            from app.services.studio_channel_profile import apply_source_consent
            await apply_source_consent(session,flow,c)
            if v2:
                from app.services.autopilot_discovery import apply_consent
                await apply_consent(session,flow,c)
            item=await service.attach_idea(session,flow,c)
            # Never reset already created variants or an operator rejection.
            if item.analysis_job_id or item.stage not in {'IDEAS','CHECKING','NEEDS_ATTENTION','REJECTED'}:continue
            metadata_brief=brief.model_copy(update={'negative_keywords':list(dict.fromkeys([*brief.negative_keywords,*planned_negatives]))})
            reason='Вы отметили видео как неподходящее' if c.id in rejected_ids else metadata_rejection(c,metadata_brief)
            item.data_json={**item.data_json,'searchRunId':str(run.id),'foundByQueries':list(dict.fromkeys(origins[str(c.id)])),
                'searchBriefHash':brief_hash(brief)}
            if reason:
                filtered+=1;item.stage='REJECTED';item.data_json={**item.data_json,'selectionReasons':[reason],'metadataRejected':True}
            else:eligible.append((item,c))
        def growth_rank(row):
            c=row[1]
            if brief.growth_mode=='FRESH':return service.utc(c.published_at).timestamp() if c.published_at else 0
            if brief.growth_mode=='GROWING':return (c.views_velocity or 0)+(c.velocity_acceleration or 0)
            return (c.trend_score or 0)+(c.velocity_acceleration or 0)/1000
        eligible.sort(key=growth_rank,reverse=True)
        await session.commit()  # Persist candidates before reserving AI quota in its own transaction.
        if v2:
            from app.services.autopilot_discovery import finish_search
            run.result_json={**run.result_json,'metadataCheckpoint':{'itemIds':[str(i.id) for i,_ in eligible],
                'origins':origins,'errors':errors,'filtered':filtered}}
            await session.commit()
            await finish_search(session,flow,run,eligible,brief,examples,origins,errors,filtered,budget)
            return
        for item,c in eligible[brief.max_ai_checks:]:
            item.stage='CHECKING'
            item.data_json={**item.data_json,'semanticAnalysis':{'status':'DEFERRED'}}
        for item,c in eligible[:brief.max_ai_checks]:
            try:
                analysis=await CandidateSemanticReranker().analyze(c,brief,owner=flow.user_id,flow_id=flow.id,feedback=examples)
                item.data_json={**item.data_json,'semanticAnalysis':{**analysis.model_dump(),'status':'COMPLETED','briefHash':brief_hash(brief)},
                    'selectionReasons':analysis.reasons}
                if analysis.overall_relevance_score<brief.relevance_threshold:item.stage='REJECTED'
                else:
                    passed+=1;item.stage='CHECKING'
                    gate=await request_video_check(session,flow,item)
                    await create_when_allowed(session,flow,item,gate)
            except Invalid as exc:
                item.stage='REJECTED' if exc.code in {'VIDEO_GATE_REJECTED','CANDIDATE_REJECTED'} else 'NEEDS_ATTENTION'
                item.error_message=exc.detail
            except SemanticAnalysisError as exc:
                item.stage='NEEDS_ATTENTION';item.error_message=str(exc)
                item.data_json={**item.data_json,'semanticAnalysis':{'status':'AI_ANALYSIS_FAILED'}}
            await session.commit()
        run.status='PARTIAL' if errors else 'COMPLETED'
        run.result_json={'found':len(candidates),'metadataRejected':filtered,'semanticChecked':min(len(eligible),brief.max_ai_checks),
            'semanticPassed':passed,'candidateIds':[str(c) for c in candidates],'queries':origins,'errors':errors}
    except Exception as exc:
        from app.services.ai_policy import AIControlError
        if isinstance(exc,AIControlError):
            run.status='WAITING_AI';run.error_message=exc.detail;await session.commit()
            raise
        run.status='FAILED';run.error_message=str(exc) if isinstance(exc,(Invalid,SemanticAnalysisError)) else 'Поиск не завершён'
    run.finished_at=utcnow();flow.last_run_at=utcnow();flow.next_run_at=utcnow()+timedelta(hours=cfg.discovery_settings.scan_hours)
    flow.last_error=run.error_message or ('Часть источников временно недоступна' if errors else None)
    await session.commit()

async def explicit_owned_file(session,flow,candidate,asset):
    """A selected, permitted file is judged from its contents, not its filename."""
    if not asset or asset.user_id!=flow.user_id or not candidate or candidate.user_id!=flow.user_id:return False
    if candidate.provider!='own_storage' or candidate.provider_reference_id!=str(asset.id):return False
    from app.services import auto_creatives as service
    source=await session.scalar(select(FlowSource).where(FlowSource.creative_flow_id==flow.id,
        FlowSource.asset_id==asset.id,FlowSource.rights_confirmed.is_(True),FlowSource.usage_mode=='DIRECT_SOURCE'))
    if not source or source.rights_status=='BLOCKED' or (source.rights_status not in service.USABLE and source.usage_type not in service.USABLE):return False
    if source.metadata_json.get('autopilotSelectedAsset'):
        from app.services.autopilot_config import configuration
        cfg=configuration(flow)
        if asset.id not in cfg.strategy.source_asset_ids or not cfg.strategy.source_rights_confirmed:return False
    return True


async def request_video_check(session,flow,item,*,asset=None,retry=False):
    from app.services.autopilot_optimization import require_deficit
    await require_deficit(session,flow)
    from app.services.video_suitability import ANALYZER_VERSION
    from app.services import auto_creatives as service
    brief=brief_for(flow);digest=brief_hash(brief)
    c=await session.get(CreativeCandidate,item.candidate_id)
    from app.services.autopilot_source_rights import require_selected_file
    await require_selected_file(session,flow,c,asset_id=asset.id if asset else None)
    previous_gate=await current_gate(session,flow,item)
    # Freshness qualified this candidate when its check was first requested.
    # A queued/retried check must not expire a selected video as the clock moves.
    checked_at=previous_gate.created_at if previous_gate else None
    if checked_at and checked_at.tzinfo is None:checked_at=checked_at.replace(tzinfo=UTC)
    file_check=await explicit_owned_file(session,flow,c,asset)
    # Discovery metadata is useful for ranking found videos. An uploaded filename
    # carries no topic evidence: retain real duration checks and run the file gate.
    if file_check:
        duration=(asset.duration_ms or 0)/1000
        reason=('Не подходит длительность' if duration and (duration<brief.min_duration_seconds
            or brief.max_duration_seconds is not None and duration>brief.max_duration_seconds) else None)
    else:reason=metadata_rejection(c,brief,now=checked_at)
    if item.data_json.get('feedbackRejected'):reason='Вы отклонили это видео'
    if reason:
        item.stage='REJECTED';item.error_message=reason;item.data_json={**item.data_json,'selectionReasons':[reason]}
        await session.commit()
        raise Invalid(reason,'CANDIDATE_REJECTED')
    semantic=item.data_json.get('semanticAnalysis') or {}
    if file_check:
        semantic={'status':'FILE_CHECK_REQUIRED','basis':'EXPLICIT_OWNED_FILE','briefHash':digest}
        item.data_json={**item.data_json,'semanticAnalysis':semantic,'selectionReasons':[]}
    elif semantic.get('briefHash')!=digest or semantic.get('status')!='COMPLETED':
        await session.commit()
        analysis=await CandidateSemanticReranker().analyze(c,brief,owner=flow.user_id,flow_id=flow.id)
        semantic={**analysis.model_dump(),'status':'COMPLETED','briefHash':digest}
        item.data_json={**item.data_json,'semanticAnalysis':semantic,'selectionReasons':analysis.reasons}
    if not file_check and semantic['overall_relevance_score']<brief.relevance_threshold:
        item.stage='REJECTED';await session.commit()
        raise Invalid('Видео не соответствует описанию поиска','CANDIDATE_REJECTED')
    await session.execute(select(CreativeFlow.id).where(CreativeFlow.id==flow.id).with_for_update())
    gate=await session.scalar(select(VideoSuitabilityAnalysis).where(VideoSuitabilityAnalysis.creative_flow_id==flow.id,
        VideoSuitabilityAnalysis.candidate_id==item.candidate_id,VideoSuitabilityAnalysis.brief_hash==digest))
    if gate and gate.status=='REJECT':
        previous_version=(gate.result_json or {}).get('analyzerVersion')
        if not retry or previous_version==ANALYZER_VERSION:
            raise Invalid('Видео отклонено проверкой. Измените описание поиска или выберите другое видео','VIDEO_GATE_REJECTED')
        from app.services.creative_mining_audit import record_event
        record_event(session,flow.user_id,'video_gate_reanalysis_requested',candidate_id=item.candidate_id,
            details={'creativeFlowId':str(flow.id),'previousDecision':gate.status,'previousVersion':previous_version,
                'newVersion':ANALYZER_VERSION,'previousReasons':gate.result_json.get('reasons',[])})
    recover_limit=stale_ai_limit_failure(gate)
    retry=retry or recover_limit
    if gate and (not retry or gate.status not in {'FAILED','REJECT'}):
        item.data_json={**item.data_json,'videoGateId':str(gate.id)}
        if gate.status in {'PASS','WARN'} and not item.analysis_job_id:
            item.stage='DOWNLOADING' if item.data_json.get('operationId') else 'IDEAS'
        await session.commit()
        return gate
    if not gate:
        from app.core.config import settings
        gate=VideoSuitabilityAnalysis(creative_flow_id=flow.id,candidate_id=item.candidate_id,brief_hash=digest,
            brief_json=brief.model_dump(mode='json'),expires_at=utcnow()+timedelta(hours=settings.creative_quarantine_ttl_hours))
        session.add(gate);await session.flush()
    if recover_limit:
        from app.core.config import settings
        gate.expires_at=utcnow()+timedelta(hours=settings.creative_quarantine_ttl_hours)
        if gate.asset_id:
            cached_asset=await session.get(MediaAsset,gate.asset_id)
            if (not cached_asset or cached_asset.status!=StudioAssetStatus.ready
                    or not cached_asset.source_path or not storage.path(cached_asset.source_path).is_file()):
                gate.asset_id=None;gate.import_job_id=None
    if retry and gate.error_code=='SOURCE_FILE_INVALID':gate.asset_id=None;gate.import_job_id=None
    gate.status='QUEUED';gate.attempt=(gate.attempt or 0)+1;gate.error_code=gate.error_message=None
    item.error_message=None
    if retry:gate.result_json={};gate.finished_at=None
    gate.result_json={**(gate.result_json or {}),'analyzerVersion':ANALYZER_VERSION}
    if asset:gate.asset_id=asset.id
    item.data_json={**item.data_json,'videoGateId':str(gate.id)}
    if item.analysis_job_id:
        item.data_json={**item.data_json,'videoCheckPreviousStage':item.stage if item.stage in {'SELECTED','CREATING'} else 'SELECTED'}
    # The scanner advances active checks. Leaving a retried item SKIPPED or
    # NEEDS_ATTENTION would strand its completed/failed import indefinitely.
    item.stage='CHECKING'
    await service.queue_job(session,flow,'VIDEO_ACQUISITION',item=item,key='gate-acquire:'+str(gate.id)+':'+str(gate.attempt))
    await session.commit()
    return gate

async def acquire_for_gate(session,flow,item):
    if item.stage in {'SKIPPED','REJECTED'}:return
    gate=await session.get(VideoSuitabilityAnalysis,uuid.UUID(item.data_json['videoGateId']))
    if not gate or gate.status not in {'QUEUED','FAILED'}:return
    c=await session.get(CreativeCandidate,item.candidate_id)
    from app.services.autopilot_source_rights import require_selected_file
    await require_selected_file(session,flow,c,asset_id=gate.asset_id)
    if gate.asset_id:
        gate.status='ACQUIRED';await session.commit();return
    if c.provider=='internal':
        post=await session.get(Post,int(c.provider_reference_id));account=await session.get(Account,post.account_id) if post else None
        if not account or account.user_id!=flow.user_id:raise Invalid('Наш исходник не найден','SOURCE_UNAVAILABLE')
        video=await session.get(Video,post.video_id)
        # The original owned file is retained; cleanup never deletes this path.
        key=video.processed_path or video.source_path
        from app.services.studio_import import media_details
        details=await media_details(storage.path(key),video.name or 'internal.mp4','video')
        asset=MediaAsset(user_id=flow.user_id,source_path=key,filename=video.name or 'internal.mp4',type='video',
            size_bytes=storage.path(key).stat().st_size,status='ready',**details)
        asset.metadata_json={**(asset.metadata_json or {}),'origin':'OWN_STORAGE','originalVideoId':video.id}
        session.add(asset);await session.flush();gate.asset_id=asset.id;gate.status='ACQUIRED'
        c.metadata_json={**c.metadata_json,'rightsStatus':'OWNED'}
    else:
        from app.services.auto_creative_sources import cached_import_asset,import_matches_flow
        cached=await cached_import_asset(session,flow.user_id,c.url)
        if cached:
            imported,asset=cached
            gate.asset_id=asset.id;gate.import_job_id=imported.id;gate.status='ACQUIRED'
            await session.commit();return
        previous=await session.scalar(select(ImportJob).where(ImportJob.user_id==flow.user_id,ImportJob.source_url==c.url,
            ImportJob.status.not_in([ImportStatus.failed,ImportStatus.cancelled])).order_by(ImportJob.created_at.desc()).limit(1))
        if previous and previous.status!=ImportStatus.ready and not import_matches_flow(previous,flow,c):
            previous=None
        if previous and previous.status==ImportStatus.ready:
            cached_asset=await session.get(MediaAsset,previous.media_asset_id) if previous.media_asset_id else None
            if (not cached_asset or cached_asset.status!=StudioAssetStatus.ready
                    or not cached_asset.source_path or not storage.path(cached_asset.source_path).is_file()):previous=None
        if not previous:
            if c.provider not in {'youtube','manual'}:raise Invalid('Источник не предоставляет поддерживаемый видеофайл','DOWNLOAD_PROVIDER_UNSUPPORTED')
            previous=ImportJob(user_id=flow.user_id,source_type=ImportSourceType.external_provider if c.provider=='youtube' else ImportSourceType.direct_url,
                provider=c.provider if c.provider=='youtube' else None,source_url=c.url,status=ImportStatus.queued,
                source_metadata_json={'referenceId':str(c.id),'creativeFlowId':str(flow.id),'quarantine':True,
                    'quarantineExpiresAt':gate.expires_at.isoformat(),'usageMode':'REFERENCE_ONLY','analysisOnly':True})
            session.add(previous);await session.flush()
        gate.import_job_id=previous.id;gate.status='ACQUIRING'
        from app.services.production_operations import enabled
        if enabled() and previous.status!=ImportStatus.ready:
            previous.source_metadata_json={**previous.source_metadata_json,
                'productionOperationId':(flow.settings_json or {}).get('autopilot',{}).get('productionOperationId')}
    await session.commit()

async def run_video_gate(session,flow,item):
    if item.stage in {'SKIPPED','REJECTED'}:return
    from app.services import auto_creatives as service
    from app.services.video_suitability import VideoSuitabilityAnalyzer,ANALYZER_VERSION
    from app.services.studio_render import detect_scenes
    from app.services.subtitles import source_timings,available
    from app.services.auto_creative_sources import validate_file
    from app.services import ffmpeg as ff
    gate=await session.get(VideoSuitabilityAnalysis,uuid.UUID(item.data_json['videoGateId']))
    if gate.status in FINAL:return
    from app.services.resource_processing import operation_id as production_id,claim
    production=await production_id(flow.id,item.data_json.get('productionOperationId'))
    gate_event=None
    gate.result_json={**(gate.result_json or {}),'analyzerVersion':ANALYZER_VERSION}
    phase='FILE_VALIDATION'
    try:
        if gate.import_job_id and not gate.asset_id:
            imported=await session.get(ImportJob,gate.import_job_id)
            if imported.status==ImportStatus.failed:
                from app.services.auto_creative_sources import cached_import_asset
                candidate=await session.get(CreativeCandidate,item.candidate_id)
                cached=await cached_import_asset(session,flow.user_id,candidate.url)
                if not cached:raise Invalid(imported.error_message or 'Не удалось получить файл',imported.error_code or 'SOURCE_UNAVAILABLE')
                retained,asset=cached;gate.asset_id=asset.id;gate.import_job_id=retained.id
            elif imported.status==ImportStatus.cancelled:
                raise Invalid(imported.error_message or 'Загрузка отменена',imported.error_code or 'SOURCE_UNAVAILABLE')
            elif imported.status!=ImportStatus.ready:return
            else:gate.asset_id=imported.media_asset_id
        asset=await session.get(MediaAsset,gate.asset_id)
        if not asset or asset.user_id!=flow.user_id:raise Invalid('Видеофайл не найден','SOURCE_UNAVAILABLE')
        from app.services.autopilot_source_rights import require_selected_file
        await require_selected_file(session,flow,await session.get(CreativeCandidate,item.candidate_id),asset_id=asset.id)
        info,checksum,size=await validate_file(asset,1)
        if production:
            await session.commit()
            gate_event,admitted=await claim(production,'LOCAL_ANALYSIS',{'video_checks':1},key='video-gate:'+str(gate.id))
            if not admitted:
                from app.services.resource_processing import failure
                from app.services.resource_policy import ResourceControlError
                await failure(production,'VIDEO_GATE_OUTCOME_UNKNOWN','Проверка уже запускалась, но её результат не подтверждён. Новый поиск остановлен.')
                raise ResourceControlError('VIDEO_GATE_OUTCOME_UNKNOWN',status='DEPENDENCY_BLOCKED')
        if gate.import_job_id:
            from app.services.autopilot_config import is_autopilot
            if is_autopilot(flow):
                from app.services.autopilot_source_availability import provider_recovered
                # Cached/retried gates already have asset_id, so the acquisition
                # branch above did not initialize imported. Read the current
                # gate link, including a replacement retained import.
                imported=await session.get(ImportJob,gate.import_job_id)
                if imported is not None:await provider_recovered(session,flow,imported)
        phase='ANALYSIS'
        gate.status='ANALYZING';gate.result_json={'step':'SCENE_DETECTION','analyzerVersion':ANALYZER_VERSION};await session.commit()
        cached=await session.get(SceneDetectionResult,asset.id)
        from app.services.source_local_cache import cache_for
        _,facts_cache,facts_key,local_facts=await cache_for(storage.path(asset.source_path),flow.user_id)
        if production:
            await session.commit()
            local_event,local_admitted=await claim(production,'LOCAL_ANALYSIS',{'source_analyses':1},
                key='gate-source-facts:'+checksum,cache_hit=local_facts is not None)
            if not local_admitted and local_facts is None:
                from app.services.resource_policy import ResourceControlError
                raise ResourceControlError('SOURCE_FACTS_OUTCOME_UNKNOWN',status='DEPENDENCY_BLOCKED')
        scenes=cached.scenes_json if cached else local_facts['scenes'] if local_facts else await detect_scenes(asset.id)
        words=[]
        if info.has_audio:
            if not available():raise SemanticAnalysisError('Распознавание речи не подключено; проверка видео не завершена')
            gate.result_json={**gate.result_json,'step':'SPEECH_RECOGNITION'};await session.commit()
            metadata=asset.metadata_json or {}
            cached_words=metadata.get('videoGateWords')
            if local_facts:
                words=local_facts['words']
            elif metadata.get('videoGateChecksum')==checksum and isinstance(cached_words,list):
                words=cached_words
            else:
                words=await asyncio.to_thread(source_timings,storage.path(asset.source_path),language=None,allow_latin=True,strict=True)
        if local_facts is None:await facts_cache.put(facts_key,{'checksum':checksum,'scenes':scenes,'words':words})
        if production:
            from app.services.resource_ledger import settle
            await settle(local_event)
        gate.result_json={**gate.result_json,'step':'FRAME_ANALYSIS','framesChecked':0};await session.commit()
        async def progress(label,current,total):
            gate.result_json={**gate.result_json,'step':'FRAME_ANALYSIS','framesChecked':current,'framesTotal':total};await session.commit()
        from app.services.autopilot_optimization import gate_policy
        result=await VideoSuitabilityAnalyzer().analyze(storage.path(asset.source_path),SearchBrief.model_validate(gate.brief_json),
            owner=flow.user_id,flow_id=flow.id,scenes=scenes,words=words,progress=progress,policy_context=gate_policy(flow))
        result.update(checksum=checksum,file_size=size,assetId=str(asset.id),checkedAt=utcnow().isoformat(),analyzerVersion=ANALYZER_VERSION)
        # The operator can request creation or revoke it while AI runs. Do not
        # overwrite their newer JSON with the pre-analysis session snapshot.
        await session.refresh(item)
        operation=await creation_operation(session,flow,item)
        gate.status=result['decision'];gate.result_json=result;gate.finished_at=utcnow()
        if production:
            from app.services.resource_processing import progress
            if gate.status=='PASS':await progress(production,'new_video_pass',gate.id)
            from app.services.resource_ledger import settle
            await settle(gate_event)
        asset.metadata_json={**(asset.metadata_json or {}),'videoGateWords':words,'videoGateChecksum':checksum,'videoGateLanguage':result.get('language')}
        if item.stage in {'SKIPPED','REJECTED'}:
            await session.commit();return
        item.data_json={**item.data_json,'videoGate':result}
        if production:
            from app.services.resource_reserve import update_gate
            await update_gate(session,flow,item,gate)
        from app.services.autopilot_config import is_autopilot
        if is_autopilot(flow):
            from app.services.autopilot_discovery import ranking_components
            item.data_json={**item.data_json,'rankingComponents':ranking_components(item.data_json.get('semanticAnalysis') or {},
                velocity=(item.data_json.get('rankingComponents') or {}).get('growthPotential',{}).get('viewsPerHour'),gate=result)}
        item.stage='REJECTED' if gate.status=='REJECT' else ('DOWNLOADING' if operation else 'IDEAS')
        if gate.status in {'PASS','WARN'} and item.analysis_job_id:
            previous=item.data_json.get('videoCheckPreviousStage','CREATING')
            item.stage=previous if previous in {'SELECTED','CREATING'} else 'SELECTED'
        item.error_message=None
        if operation:
            if operation and operation.status!='COMPLETED':
                if gate.status=='REJECT':
                    from app.services.auto_creative_sources import fail_download
                    await fail_download(session,item,operation,'VIDEO_GATE_REJECTED','; '.join(result['reasons']),blocked=True)
                else:
                    operation.status='VALIDATING';operation.error_code=operation.error_message=None
        if item.data_json.get('feedbackRejected'):item.stage='REJECTED'
        try:await create_when_allowed(session,flow,item,gate)
        except Invalid as exc:
            item.stage='NEEDS_ATTENTION';item.error_message=exc.detail
        await session.commit()
    except Exception as exc:
        from app.services.ai_policy import AIControlError
        from app.services.resource_policy import ResourceControlError
        if production and gate_event:
            from app.services.resource_ledger import settle
            await settle(gate_event,status='FAILED',error_code=getattr(exc,'code','VIDEO_GATE_FAILED'))
        if isinstance(exc,ResourceControlError):raise
        if isinstance(exc,AIControlError):raise
        await session.refresh(item)
        operation=await creation_operation(session,flow,item)
        gate.status='FAILED';gate.error_code=getattr(exc,'code','SOURCE_FILE_INVALID' if phase=='FILE_VALIDATION' else 'AI_ANALYSIS_FAILED')
        from app.services.creative_understanding import provider_failure
        if details:=provider_failure(exc):gate.result_json={**(gate.result_json or {}),'providerFailure':details}
        if getattr(exc,'validation_failure',None):gate.result_json={**(gate.result_json or {}),'validationFailure':exc.validation_failure}
        gate.error_message=str(exc) if isinstance(exc,(Invalid,SemanticAnalysisError,ValueError)) else 'Не удалось завершить проверку видео'
        gate.finished_at=utcnow();item.stage='SKIPPED' if gate.error_code=='SOURCE_NOT_SELECTED' else 'NEEDS_ATTENTION';item.error_message=gate.error_message
        if operation:
            from app.services.auto_creative_sources import fail_download
            await fail_download(session,item,operation,gate.error_code,gate.error_message,blocked=phase=='ANALYSIS')
        await session.commit()

async def creation_operation(session,flow,item):
    """A durable creation request is authoritative, not its JSON convenience ID."""
    if item.data_json.get('usageMode')=='REFERENCE_ONLY' or item.data_json.get('feedbackRejected'):return None
    operation=await session.scalar(select(DownloadSourceJob).where(DownloadSourceJob.item_id==item.id,
        DownloadSourceJob.creative_flow_id==flow.id,DownloadSourceJob.candidate_id==item.candidate_id))
    if operation:
        item.data_json={**item.data_json,'operationId':str(operation.id)}
    return operation


async def create_when_allowed(session,flow,item,gate):
    if item.stage in {'SKIPPED','REJECTED'}:return
    from app.services.auto_creatives import config
    from app.services.autopilot_config import is_autopilot
    if is_autopilot(flow) and not item.analysis_job_id and not item.data_json.get('studioCreationRequested'):
        from app.services.autopilot_orchestrator import creation_need
        if await creation_need(session,flow)<=0:return
    if item.data_json.get('studioCreationRequested') and item.source_id and not item.analysis_job_id:
        if gate.status in {'PASS','WARN'}:
            from app.services.auto_creatives import queue_job
            item.stage='SELECTED'
            await queue_job(session,flow,'VARIANT_PLANNING',item=item,key='studio-plan:'+str(item.id)+':'+str(item.data_json.get('revision',0)))
        return
    if (config(flow).execution_mode not in {'ASSISTED','AUTO'} or gate.status not in ({'PASS','WARN'} if is_autopilot(flow) else {'PASS'}) or item.analysis_job_id
            or item.data_json.get('operationId') or item.data_json.get('usageMode')=='REFERENCE_ONLY'
            or item.data_json.get('feedbackRejected')):return
    from app.services.auto_creative_sources import rights,DIRECT_RIGHTS,request_creation
    candidate=await session.get(CreativeCandidate,item.candidate_id)
    if rights(candidate) in DIRECT_RIGHTS:
        from app.schemas.auto_creatives import CandidateCreation
        await session.commit()
        await request_creation(session,flow,item,CandidateCreation(creative_flow_id=flow.id),flow.user_id)

async def current_gate(session,flow,item):
    return await session.scalar(select(VideoSuitabilityAnalysis).where(VideoSuitabilityAnalysis.creative_flow_id==flow.id,
        VideoSuitabilityAnalysis.candidate_id==item.candidate_id,VideoSuitabilityAnalysis.brief_hash==brief_hash(brief_for(flow))))

async def require_gate(session,flow,item,*,auto=False):
    from app.services.auto_creatives import config
    if getattr(item,'stage',None)=='REJECTED' or getattr(item,'data_json',{}).get('feedbackRejected'):
        raise Invalid('Вы отклонили это видео','CANDIDATE_REJECTED')
    # Old external API payloads remain manual-only. Migrated/UI flows carry a brief.
    if config(flow).search_brief is None and not getattr(item,'data_json',{}).get('videoGateId'):return None
    gate=await current_gate(session,flow,item)
    if not gate or gate.status not in {'PASS','WARN'}:raise Invalid('Видео ещё не прошло проверку или отклонено','VIDEO_GATE_REQUIRED')
    if gate.status=='WARN' and auto:raise Invalid('Видео с предупреждениями нельзя публиковать автоматически','VIDEO_GATE_WARNINGS')
    if not gate.asset_id or not gate.result_json.get('video_analyzed') or not gate.result_json.get('sampling_complete') or not gate.result_json.get('checksum'):
        raise Invalid('Проверка видео не содержит полного подтверждения','VIDEO_GATE_INCOMPLETE')
    if getattr(item,'stage',None)=='REJECTED' or getattr(item,'data_json',{}).get('feedbackRejected'):raise Invalid('Вы отклонили это видео','CANDIDATE_REJECTED')
    parent=await session.scalar(select(FlowItem).where(FlowItem.creative_flow_id==flow.id,FlowItem.dedup_key=='reference:'+str(item.candidate_id)))
    if parent and (parent.stage=='REJECTED' or parent.data_json.get('feedbackRejected')):
        raise Invalid('Исходное видео отклонено','CANDIDATE_REJECTED')
    if item.source_id:
        source=await session.get(FlowSource,item.source_id)
        if not source or source.asset_id!=gate.asset_id:raise Invalid('Проверка относится к другому файлу','VIDEO_GATE_SOURCE_MISMATCH')
    return gate

async def scan_video_checks(session,flow):
    from app.services import auto_creatives as service
    items=list(await session.scalars(select(FlowItem).where(FlowItem.creative_flow_id==flow.id,FlowItem.kind=='IDEA',FlowItem.stage.in_(['CHECKING','DOWNLOADING']))))
    for item in items:
        if not item.data_json.get('videoGateId'):continue
        gate=await session.get(VideoSuitabilityAnalysis,uuid.UUID(item.data_json['videoGateId']))
        if not gate:continue
        imported=await session.get(ImportJob,gate.import_job_id) if gate.import_job_id else None
        if gate.status=='ACQUIRED' or gate.status=='ACQUIRING' and imported and imported.status in {ImportStatus.ready,ImportStatus.failed,ImportStatus.cancelled}:
            await service.queue_job(session,flow,'VIDEO_ANALYSIS',item=item,key='gate-analyze:'+str(gate.id)+':'+str(gate.attempt))

async def cleanup_quarantine(session):
    from sqlalchemy.orm import aliased
    from app.db.models import StudioOutput
    now=utcnow();other_gate=aliased(VideoSuitabilityAnalysis);other_asset=aliased(MediaAsset)
    # Apply eligibility before the batch limit. Already-cleared or protected
    # rows must not indefinitely hide later expired downloads.
    query=select(VideoSuitabilityAnalysis).join(MediaAsset,MediaAsset.id==VideoSuitabilityAnalysis.asset_id).where(
        VideoSuitabilityAnalysis.expires_at<now,VideoSuitabilityAnalysis.status.in_(['REJECT','FAILED']),
        MediaAsset.metadata_json['quarantine'].as_boolean().is_(True),
        MediaAsset.source_path.like('studio/quarantine/%'))
    for model,condition in (
        (FlowSource,FlowSource.asset_id==MediaAsset.id),
        (CreativeSource,CreativeSource.asset_id==MediaAsset.id),
        (StudioProjectAsset,StudioProjectAsset.asset_id==MediaAsset.id),
        (Video,(Video.source_path==MediaAsset.source_path)|(Video.processed_path==MediaAsset.source_path)),
        (StudioOutput,StudioOutput.output_path==MediaAsset.source_path),
        (other_asset,(other_asset.source_path==MediaAsset.source_path)&(other_asset.id!=MediaAsset.id)),
        (other_gate,(other_gate.asset_id==MediaAsset.id)&((other_gate.expires_at>=now)|other_gate.status.not_in(['REJECT','FAILED']))),
    ):
        query=query.where(~select(1).select_from(model).where(condition).correlate(MediaAsset).exists())
    rows=list(await session.scalars(query.order_by(VideoSuitabilityAnalysis.expires_at,VideoSuitabilityAnalysis.id)
        .limit(20).with_for_update(skip_locked=True)))
    for gate in rows:
        asset=await session.get(MediaAsset,gate.asset_id) if gate.asset_id else None
        if not asset or not (asset.metadata_json or {}).get('quarantine'):continue
        linked=await session.scalar(select(FlowSource.id).where(FlowSource.asset_id==asset.id).limit(1))
        creative=await session.scalar(select(CreativeSource.id).where(CreativeSource.asset_id==asset.id).limit(1))
        project=await session.scalar(select(StudioProjectAsset.project_id).where(StudioProjectAsset.asset_id==asset.id).limit(1))
        other=await session.scalar(select(VideoSuitabilityAnalysis.id).where(VideoSuitabilityAnalysis.asset_id==asset.id,
            VideoSuitabilityAnalysis.expires_at>=utcnow()).limit(1))
        if linked or creative or project or other:continue
        if not asset.source_path.startswith('studio/quarantine/'):continue
        if not storage.path(asset.source_path).is_relative_to(storage.path('studio/quarantine')):continue
        storage.delete(asset.source_path);asset.status=StudioAssetStatus.error
        asset.metadata_json={**asset.metadata_json,'quarantineExpired':True}
        gate.asset_id=None
    await session.commit()
