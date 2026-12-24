"""User-facing projections. Counters describe actual media/publications, not queued intentions."""
from datetime import timedelta
from zoneinfo import ZoneInfo
from sqlalchemy import select
from app.db.models import Post,PostStatus,StudioOutput,CreativeCandidate,utcnow
from app.db.auto_creative_models import CreativeDistribution,CreativeFlowJob,FlowItem,VideoSuitabilityAnalysis
from app.db.autopilot_models import AutoCreativePlacement
from app.services.autopilot_config import configuration,state,calibrated
from app.services.autopilot_accounts import account_pool
from app.services.autopilot_exceptions import list_open,exception_data,user_message
from app.services.autopilot_service import config_data

USER_STATUS={'IDEAS':'Ищем видео','CHECKING':'Проверяем','SELECTED':'Получаем исходник','DOWNLOADING':'Получаем исходник',
    'CREATING':'Создаём ролик','FULL_RENDER':'Проверяем результат','REVIEW':'Ожидает подтверждения',
    'READY_TO_PUBLISH':'Готово','SCHEDULED':'Запланировано','PUBLISHED':'Опубликовано','WINNERS':'Опубликовано',
    'NEEDS_ATTENTION':'Требует внимания','REJECTED':'Пропущено','SKIPPED':'Пропущено',
    'RECOVERING_FROM_CACHE':'Создаём preview из сохранённого исходника','RECOVERY_PREVIEW_READY':'Preview готов'}
TYPE_LABELS={'NARRATIVE':'История','REACTION_GAMEPLAY':'Реакция / игра','LIFESTYLE_AESTHETIC':'Лайфстайл',
    'SPORTS_ACTION':'Спортивный эпизод',
    'MUSIC_PERFORMANCE':'Музыка','SATISFYING_LOOP':'Satisfying','COMPILATION':'Подборка','TALKING_HEAD':'Разговорное видео',
    'PODCAST':'Подкаст','UGC':'UGC','UNKNOWN':'Требуется определение'}


async def source_preview(session,flow,item):
    """An owned original can be watched even if montage produced no output."""
    if item.kind!='IDEA':return None,None
    from app.db.models import MediaAsset,StudioMediaJob
    from app.db.auto_creative_models import FlowSource
    from app.services.storage import storage
    asset_id=None
    if item.source_id:
        source=await session.get(FlowSource,item.source_id)
        if not source or source.creative_flow_id!=flow.id:return None,None
        asset_id=source.asset_id
    elif item.analysis_job_id:
        job=await session.get(StudioMediaJob,item.analysis_job_id)
        if not job or job.user_id!=flow.user_id:return None,None
        asset_id=job.asset_id
    asset=await session.get(MediaAsset,asset_id) if asset_id else None
    if not asset or asset.user_id!=flow.user_id or asset.status!='ready' or not asset.source_path:return None,None
    if not storage.path(asset.source_path).is_file():return None,None
    return f'/api/studio/assets/{asset.id}/file',asset.duration_ms/1000 if asset.duration_ms else None


async def flow_items(session,flow):
    return list(await session.scalars(select(FlowItem).where(FlowItem.creative_flow_id==flow.id).order_by(FlowItem.created_at.desc())))


def current_items(items):
    return [i for i in items if not i.data_json.get('autopilotLegacy') and not i.data_json.get('configurationSuperseded')]


async def buffer_state(session,flow,accounts=None,items=None,*,now=None):
    cfg=configuration(flow);now=now or utcnow()
    from app.services.autopilot_config import preview_only
    if preview_only(flow):
        from app.services.autopilot_preview import buffer
        return await buffer(session,flow,items if items is not None else await flow_items(session,flow),now)
    if accounts is None:accounts=(await account_pool(session,flow))[0]
    if items is None:items=await flow_items(session,flow)
    current=current_items(items);variants=[i for i in current if i.kind=='VARIANT']
    required=len(accounts)*cfg.publishing.posts_per_day*cfg.publishing.buffer_days
    from datetime import datetime,time
    local=_utc(now).astimezone(ZoneInfo(cfg.publishing.timezone))
    closing=time.fromisoformat(cfg.publishing.window_end)
    first=local.date()+timedelta(days=int(local.time()>=closing))
    horizon=datetime.combine(first+timedelta(days=cfg.publishing.buffer_days-1),closing,tzinfo=ZoneInfo(cfg.publishing.timezone))
    placements=list(await session.scalars(select(AutoCreativePlacement).where(AutoCreativePlacement.flow_id==flow.id,
        AutoCreativePlacement.scheduled_at>=now,AutoCreativePlacement.scheduled_at<=horizon,
        AutoCreativePlacement.status.in_(['PLANNED','SCHEDULED','PUBLISHING']))))
    placed={p.item_id for p in placements};scheduled={p.item_id for p in placements if p.post_id and p.status in {'SCHEDULED','PUBLISHING'}}
    output_ids={ident for item in variants for ident in (item.output_id,item.preview_output_id) if ident}
    outputs={o.id:o for o in await session.scalars(select(StudioOutput).where(StudioOutput.id.in_(output_ids)))} if output_ids else {}
    from app.services.storage import storage
    def available_output(ident):
        output=outputs.get(ident)
        return bool(output and output.status.value=='ready' and output.output_path and storage.path(output.output_path).is_file())
    ready={i.id for i in variants if i.stage=='READY_TO_PUBLISH' and available_output(i.output_id) and i.approved_at
        and i.qa_json.get('status') in {'PASSED','WARNINGS'} and not i.qa_json.get('errors')}
    review={i.id for i in variants if i.stage=='REVIEW' and available_output(i.preview_output_id)
        and i.qa_json.get('status') in {'PASSED','WARNINGS'} and not i.qa_json.get('errors')}
    pass_review={i.id for i in variants if i.id in review and i.qa_json.get('status')=='PASSED' and not i.qa_json.get('warnings')}
    creating={i.id for i in variants if i.stage in {'CREATING','FULL_RENDER'}}
    finished_ids={i.parent_id for i in variants}
    planning=set(await session.scalars(select(CreativeFlowJob.entity_id).where(CreativeFlowJob.creative_flow_id==flow.id,
        CreativeFlowJob.stage=='VARIANT_PLANNING',CreativeFlowJob.status.in_(['QUEUED','RUNNING']))))
    source_jobs=[i for i in current if i.kind=='IDEA' and (i.stage in {'DOWNLOADING','CREATING'}
        or i.stage=='SELECTED' and (i.analysis_job_id or i.id in planning)
        or i.stage=='CHECKING' and i.data_json.get('videoGateId') and not i.data_json.get('videoCheckDeferred'))
        and not i.error_message and i.id not in finished_ids]
    available=ready-scheduled
    scheduled_count=sum(bool(p.post_id and p.status in {'SCHEDULED','PUBLISHING'}) for p in placements)
    covered=len(available)+scheduled_count
    per_day=len(accounts)*cfg.publishing.posts_per_day
    # Do not count unverified source promises as finished publications. Only
    # actual creating variants and PASS previews reserve publication capacity.
    in_progress=(creating|pass_review)-ready-scheduled
    from app.services.content_buffer import ContentBufferPlanner
    optimization=cfg.optimization
    mode=optimization.quality_mode if optimization else cfg.strategy.quality_mode
    terminal=[i for i in variants if i.source_id and i.qa_json.get('status') in {'PASSED','WARNINGS','FAILED'}]
    history={'completed_sources':len({i.source_id for i in terminal}),
        'qa_passed_variants':sum(i.qa_json.get('status')=='PASSED' for i in terminal)}
    planned=ContentBufferPlanner().plan(account_count=len(accounts),posts_per_day=cfg.publishing.posts_per_day,
        buffer_days=cfg.publishing.buffer_days,ready_publications=len(available),scheduled_publications=scheduled_count,
        in_progress_publications=len(in_progress),quality_mode=mode,
        source_reserve_factor=optimization.source_reserve_factor if optimization else 1.25,history=history)
    discovery=planned
    from app.services.production_operations import enabled as controlled
    if controlled() and planned.missing_publications:
        from app.services.resource_reserve import coverage
        capacity=await coverage(session,flow,current,counted_ids=ready|scheduled|in_progress,
            expected_yield=planned.expected_pass_variants_per_source)
        discovery=ContentBufferPlanner().plan(account_count=len(accounts),posts_per_day=cfg.publishing.posts_per_day,
            buffer_days=cfg.publishing.buffer_days,ready_publications=len(available),scheduled_publications=scheduled_count,
            in_progress_publications=len(in_progress),quality_mode=mode,history=history,
            source_reserve_factor=optimization.source_reserve_factor if optimization else 1.25,**capacity)
    return {'requiredCount':required,'readyCount':len(available),'scheduledCount':scheduled_count,
        'plannedCount':len(placed-scheduled),'awaitingApprovalCount':len(review),'awaitingPassCount':len(pass_review),
        'creatingCount':len(creating),'preparingSourceCount':len(source_jobs),
        'committedSourceCount':sum(i.stage!='CHECKING' for i in source_jobs),
        'missingCount':planned.missing_publications,'discoveryNeeded':discovery.missing_publications,
        'inProgressCount':len(in_progress),'optimization':discovery.as_dict(),'bufferStatus':planned.status,
        'bufferDaysActual':round(covered/per_day,2) if per_day else 0,'configuredDays':cfg.publishing.buffer_days,
        'accountCount':len(accounts),'updatedAt':now}


async def overview(session,flow):
    from app.services.autopilot_config import strategy_hash
    cfg=configuration(flow);s=state(flow);items=await flow_items(session,flow)
    from app.services.autopilot_config import preview_only
    preview=preview_only(flow)
    accounts,ready,details=await account_pool(session,flow)
    buffer=await buffer_state(session,flow,accounts,items)
    exceptions=await list_open(session,flow)
    public_exceptions=[];rights=[];by_id={i.id:i for i in items}
    for exc in exceptions:
        value=exception_data(exc)
        if exc.item_id and by_id.get(exc.item_id):value['title']=by_id[exc.item_id].title
        if exc.error_code=='SOURCE_RIGHTS_UNCONFIRMED' and exc.item_id:
            item=by_id.get(exc.item_id)
            candidate=await session.get(CreativeCandidate,item.candidate_id) if item and item.candidate_id else None
            rights.append({**value,'title':item.title if item else 'Найденное видео','sourceUrl':candidate.url if candidate else None})
        else:public_exceptions.append(value)
    if rights:
        public_exceptions.append({**rights[0],'id':'source-rights-group','itemId':None,'groupCount':len(rights),'items':rights,
            'message':f'Права на найденные материалы требуют подтверждения: {len(rights)}.',
            'recommendedAction':'Подтвердите выбранные материалы или добавьте разрешённые каналы в настройки источников'})
    current=current_items(items)
    running=list(await session.scalars(select(CreativeFlowJob).where(CreativeFlowJob.creative_flow_id==flow.id,
        CreativeFlowJob.status.in_(['RUNNING','QUEUED']),CreativeFlowJob.stage!='PERFORMANCE_COLLECTION')))
    unavailable=len(accounts)-len(ready)
    blocked=any(e.severity in {'BLOCKING','ERROR'} for e in exceptions) or (not preview and (unavailable>0 or not accounts))
    stale=any(j.status=='RUNNING' and j.started_at and _utc(j.started_at)<utcnow()-timedelta(minutes=45) for j in running)
    health='ERROR' if stale else 'BLOCKED' if blocked else 'ATTENTION' if exceptions else 'CONTENT_SHORTAGE' if buffer['missingCount'] else 'HEALTHY'
    if flow.status=='ARCHIVED':status='ARCHIVED'
    elif flow.status=='PAUSED':status='PAUSED'
    elif flow.status=='DRAFT' or s.get('confirmedStrategyHash')!=strategy_hash(cfg):status='CONFIGURING'
    elif stale or any(e.severity=='ERROR' for e in exceptions):status='ERROR'
    elif blocked:status='NEEDS_ATTENTION'
    elif preview:status='PREVIEWS_READY' if buffer['readyCount']>=buffer['requiredCount'] else 'ACTIVE'
    elif not calibrated(flow):status='CALIBRATION'
    elif buffer['missingCount'] and not running:status='CONTENT_SHORTAGE'
    else:status='ACTIVE'
    zone=ZoneInfo(cfg.publishing.timezone);today=utcnow().astimezone(zone).date()
    posts=list((await session.execute(select(CreativeDistribution,Post).join(Post,Post.id==CreativeDistribution.post_id)
        .where(CreativeDistribution.creative_flow_id==flow.id))).all())
    published_today=sum(bool(p.status==PostStatus.published and p.actual_time and _utc(p.actual_time).astimezone(zone).date()==today) for _,p in posts)
    from app.services.creative_search import brief_for,brief_hash
    gates=list(await session.scalars(select(VideoSuitabilityAnalysis).where(VideoSuitabilityAnalysis.creative_flow_id==flow.id,
        VideoSuitabilityAnalysis.status.in_(['PASS','WARN']),VideoSuitabilityAnalysis.brief_hash==brief_hash(brief_for(flow)))))
    valid_candidates={i.candidate_id for i in current if i.kind=='IDEA' and i.stage not in {'SKIPPED','REJECTED'}
        and not i.data_json.get('feedbackRejected')}
    accepted=len({g.candidate_id for g in gates if g.candidate_id in valid_candidates and g.asset_id
        and g.result_json.get('video_analyzed') and g.result_json.get('sampling_complete') and g.result_json.get('checksum')})
    message=('Автопилот на паузе' if flow.status=='PAUSED' else 'Настройте и запустите автопилот' if flow.status=='DRAFT' else
        'Работа остановилась: задача не завершилась в ожидаемый срок' if stale else
        f'{len(public_exceptions)} требуют внимания' if exceptions else
        f'Готово превью: {buffer["readyCount"]} из {buffer["requiredCount"]}. Публикация отключена.' if preview else
        f'Не готовы к публикации: {unavailable} аккаунтов' if unavailable else 'Выберите аккаунты для календаря' if not accounts else
        f'Не хватает {buffer["missingCount"]} роликов. Поиск продолжается' if buffer['missingCount'] else 'Календарь заполнен')
    resource_status=None
    from app.services.production_operations import enabled as resource_control
    if resource_control():
        from app.services.resource_views import flow_status
        resource_status=await flow_status(session,flow)
        operation=resource_status.get('operation')
        if operation and operation['status'] in {'PAUSED','NO_PROGRESS','FILTER_COLLAPSE','BUDGET_EXHAUSTED','INFRASTRUCTURE_BLOCKED','DEPENDENCY_BLOCKED','NEEDS_ATTENTION','FAILED'}:
            status=operation['status'];health='NEEDS_ATTENTION';message=operation['message']
    return {**config_data(flow),'status':status,'healthStatus':health,'runtimeActive':flow.status=='ACTIVE',
        'resourceStatus':resource_status,
        'healthMessage':message,
        'buffer':buffer,'metrics':{'suitable':accepted,'creating':buffer['creatingCount'],'ready':buffer['readyCount'],
            'scheduled':buffer['scheduledCount'],'publishedToday':int(published_today),'attention':len(public_exceptions)},
        'accounts':details,'activity':s.get('events',[])[-20:][::-1],
        'exceptions':public_exceptions,
        'lastRunAt':flow.last_run_at,'nextRunAt':flow.next_run_at,
        'legacyPreviewCount':sum(bool(i.kind=='VARIANT' and i.preview_output_id and i.data_json.get('autopilotLegacy')) for i in items),
        'notice':'Подбор и превью. Аккаунты не нужны, публикации не отправляются.' if preview else 'Тестовый стенд: реальные публикации не отправляются' if s.get('trialOnly',True) else None}


def _utc(value):
    from app.services.auto_creatives import utc
    return utc(value)


async def content(session,flow,filter='default',include_legacy=False):
    items=await flow_items(session,flow);cfg=configuration(flow)
    from app.services.autopilot_config import preview_only
    preview=preview_only(flow)
    buckets={'default':{'REVIEW','READY_TO_PUBLISH','NEEDS_ATTENTION','RECOVERING_FROM_CACHE'},'ready':{'READY_TO_PUBLISH'},'review':{'REVIEW','NEEDS_ATTENTION','RECOVERING_FROM_CACHE'},
        'creating':{'CREATING','FULL_RENDER','RECOVERING_FROM_CACHE'},'scheduled':{'SCHEDULED'},'published':{'PUBLISHED','WINNERS'},'rejected':{'REJECTED','SKIPPED'}}
    if preview:buckets['ready']={'REVIEW','READY_TO_PUBLISH'}
    rows=[]
    candidate_ids={i.candidate_id for i in items if i.candidate_id}
    candidates={c.id:c for c in await session.scalars(select(CreativeCandidate).where(CreativeCandidate.id.in_(candidate_ids)))} if candidate_ids else {}
    for item in items:
        recoverable=bool(item.source_id and item.analysis_job_id and (item.data_json.get('primaryPlannerFailed') or item.data_json.get('autopilotMontageRejection')))
        if item.kind!='VARIANT' and not recoverable:continue
        if item.kind!='VARIANT' and item.stage=='RECOVERY_PREVIEW_READY':continue
        legacy=bool(item.data_json.get('autopilotLegacy'))
        if legacy and not include_legacy:continue
        effective_stage='NEEDS_ATTENTION' if recoverable and item.kind=='IDEA' and item.stage=='SKIPPED' else item.stage
        if filter!='legacy' and effective_stage not in buckets.get(filter,set(USER_STATUS)):continue
        if filter=='legacy' and not legacy:continue
        output=await session.get(StudioOutput,item.preview_output_id) if item.preview_output_id else None
        plan=item.data_json.get('plan',{})
        placements=list(await session.scalars(select(AutoCreativePlacement).where(AutoCreativePlacement.item_id==item.id,
            AutoCreativePlacement.status.not_in(['CANCELLED','SKIPPED']))))
        qa=item.qa_json or {};content_type=plan.get('contentType','UNKNOWN')
        source_preview_url,source_duration=await source_preview(session,flow,item)
        recovery=None
        recovery_id=item.data_json.get('recoveryOperationId') or plan.get('recoveryOperationId')
        if recovery_id:
            from app.db.models import StudioMediaJob
            from app.services.ai_policy import identifier
            from app.services.cache_recovery import operation_data
            operation=await session.get(StudioMediaJob,identifier(recovery_id))
            if operation and operation.user_id==flow.user_id:
                public=operation_data(operation)
                recovery={'status':public['status'],'userStatus':public['user_status'],'progress':public['progress']}
        candidate=candidates.get(item.candidate_id)
        source_label={'youtube':'YouTube','own_storage':'Своё видео','internal':'Медиатека','manual':'Видео по ссылке'}.get(
            candidate.provider if candidate else '', 'Найденное видео' if candidate else 'Медиатека')
        rows.append({'id':str(item.id),'title':item.title,'status':effective_stage,'userStatus':'Готово к просмотру' if preview and effective_stage=='REVIEW' else USER_STATUS.get(effective_stage,'Требует внимания'),
            'kind':item.kind,'sourcePreviewUrl':source_preview_url,
            'canRecoverFromCache':bool(recoverable and (not item.data_json.get('recoveryOperationId')
                or recovery and recovery['status'] in {'NEEDS_ATTENTION','ALL_PLANNERS_FAILED'})),
            'recoveryOperationId':item.data_json.get('recoveryOperationId'),
            'recovery':recovery,
            'contentType':content_type,'contentLabel':TYPE_LABELS.get(content_type,'Требуется определение'),
            'editingStrategy':plan.get('editingStrategy') or plan.get('strategy'),'duration':plan.get('duration') or source_duration,
            'platforms':cfg.publishing.platforms,'previewOutputId':item.preview_output_id,
            'reviewUrl':f'/api/studio/outputs/{item.output_id}/file' if item.data_json.get('finalReviewRequired') and item.output_id else None,
            'previewUrl':f'/api/studio/outputs/{output.id}/file' if output and output.status.value=='ready' and output.output_path else None,
            'qa':{'status':'NOT_RUN' if item.kind=='IDEA' and item.error_message else {'PASSED':'PASS','WARNINGS':'WARN','FAILED':'FAIL'}.get(qa.get('status'),'PENDING'),
                'warnings':qa.get('warnings',[]),'errors':qa.get('errors',[])},
            'source':source_label,'error':user_message(item.error_message),
            'legacy':legacy,'caption':item.data_json.get('publicationCaption'),
            'winner':bool(item.winner_at),'performanceClass':item.data_json.get('performanceClass'),
            'performanceStatus':item.data_json.get('performanceStatus','DATA_PENDING'),
            'performancePendingReasons':item.data_json.get('performancePendingReasons',[]),
            'placements':[{'id':str(p.id),'accountId':str(p.account_id),'platform':p.platform,'scheduledAt':p.scheduled_at,'status':p.status} for p in placements]})
    return {'items':rows}


async def calendar(session,flow):
    from app.db.models import Account
    cfg=configuration(flow)
    rows=(await session.execute(select(AutoCreativePlacement,FlowItem,Account).join(FlowItem,FlowItem.id==AutoCreativePlacement.item_id)
        .join(Account,Account.id==AutoCreativePlacement.account_id).where(AutoCreativePlacement.flow_id==flow.id,
            AutoCreativePlacement.status.not_in(['CANCELLED','SKIPPED'])).order_by(AutoCreativePlacement.scheduled_at))).all()
    result=[]
    for p,item,a in rows:
        post=await session.get(Post,p.post_id) if p.post_id else None
        if post and post.status==PostStatus.published:label='Опубликовано'
        elif post and post.status==PostStatus.publishing:label='Публикуется'
        elif post and post.status in {PostStatus.failed,PostStatus.cancelled,PostStatus.pending_review}:label='Требует внимания'
        elif p.status=='PAUSED':label='На паузе'
        elif post:label='Запланировано'
        else:label='План · отправка отключена' if state(flow).get('trialOnly',True) else 'Готовим отправку'
        result.append({'id':str(p.id),'itemId':str(item.id),'title':item.title,'accountId':str(a.id),'account':a.display_name or a.login,
            'platform':p.platform,'scheduledAt':p.scheduled_at,'status':p.status,'userStatus':label,'version':p.version,
            'postId':p.post_id,'previewUrl':f'/api/studio/outputs/{item.preview_output_id}/file' if item.preview_output_id else None,
            'error':user_message(post.error_message) if post else None})
    return {'items':result,'buffer':await buffer_state(session,flow),'timezone':cfg.publishing.timezone,'trialOnly':bool(state(flow).get('trialOnly',True))}
