"""Bounded discovery: reserve first, two query families, one metadata batch, then an explicit stop."""
import re,uuid
from datetime import timedelta
from sqlalchemy import select
from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import CreativeCandidate,MiningSearchRun,utcnow
from app.db.auto_creative_models import CreativeSearchRun,FlowItem
from app.db.resource_models import AutoCreativeProductionOperation as Operation,OperationResourceBudget as Budget,OperationQuery
from app.services.resource_policy import ResourceControlError,enforce_search_budget,normalize_query,filter_yield
from app.services.resource_ledger import reserve,settle,lock
from app.services.production_operations import admit_discovery,stop_and_report
from app.services.autopilot_config import configuration,state,update_state
from app.services.ai_policy import scoped_context,digest


def search_negatives(brief,operation,context,*,plan=None,candidates=()):
    """Keep the constraints of the current strategy across repair and reserve."""
    groups=[brief.negative_keywords,getattr(plan,'negative_keywords',[])]
    for data in [operation.metadata_json or {},*(item.data_json or {} for item,_ in candidates)]:
        saved=data.get('searchConstraints') or {}
        if saved.get('contextFingerprint')==context:groups.append(saved.get('negativeKeywords',[]))
    words=[];seen=set()
    for group in groups:
        for value in group:
            if not isinstance(value,str):continue
            word=' '.join(value.replace('"','').split())
            if word and word.casefold() not in seen:seen.add(word.casefold());words.append(word)
    return words


def search_constraints(brief,context,negative_keywords):
    channels=list(dict.fromkeys(brief.seed_channels))
    if any(not isinstance(channel,str) or not re.fullmatch(r'UC[A-Za-z0-9_-]{22}',channel) for channel in channels):
        raise ResourceControlError('INVALID_SOURCE_CHANNEL','Выберите действительные YouTube-каналы источников.',status='NEEDS_ATTENTION')
    return {'version':1,'contextFingerprint':context,'channelIds':channels,'negativeKeywords':negative_keywords}


def search_request(base_query,channel_id,constraints):
    base=normalize_query(base_query);query=base
    # Keep whole exclusion clauses within YouTube's query limit. Every term,
    # including those that do not fit, is still enforced on local metadata.
    for word in constraints['negativeKeywords']:
        clause=' -"'+normalize_query(word)+'"'
        if len(query)+len(clause)<=500:query+=clause
    request={'version':1,'baseQuery':base,'query':query,'channelId':channel_id,
        'contextFingerprint':constraints['contextFingerprint'],'negativeKeywords':constraints['negativeKeywords']}
    return {**request,'queryHash':digest(request)}


def planned_requests(queries,constraints):
    channels=constraints['channelIds']
    return [search_request(query.query,channels[index%len(channels)] if channels else None,constraints)
        for index,query in enumerate(queries)]


def resume_requests(rows,constraints):
    requests=[]
    for row in rows:
        saved=(row.metadata_json or {}).get('request') or {}
        channel=saved.get('channelId')
        allowed=channel in constraints['channelIds'] if constraints['channelIds'] else channel is None
        previous_negatives=saved.get('negativeKeywords')
        compatible=isinstance(previous_negatives,list) and all(isinstance(word,str) for word in previous_negatives)
        compatible=compatible and set(word.casefold() for word in previous_negatives)<=set(word.casefold() for word in constraints['negativeKeywords'])
        expected=search_request(row.normalized_query,channel,{**constraints,'negativeKeywords':previous_negatives}) if compatible else {}
        if not allowed or not compatible or saved!=expected or row.query_hash!=expected['queryHash']:
            raise ResourceControlError('SEARCH_CONTEXT_CHANGED',
                'Сохранённые запросы не подтверждают текущие ограничения. Создайте новую попытку.',status='DEPENDENCY_BLOCKED')
        requests.append(expected)
    return requests


async def discover(session,flow):
    operation=await admit_discovery(session,flow)
    if not operation:await session.commit();return
    ident=operation.id
    await session.commit()  # Persist operation and its three ceilings BEFORE I/O.
    with scoped_context(user_id=flow.user_id,flow_id=flow.id,operation_id=ident,execution_mode='REALTIME',urgent=True):
        try:await execute(session,flow,operation)
        except ResourceControlError as error:
            await session.rollback();operation=await session.get(Operation,ident)
            await stop_and_report(session,flow,operation,error.operation_status,error.code,error.detail)
            await session.commit()
        except Exception as error:
            await session.rollback();operation=await session.get(Operation,ident)
            from app.services.resource_policy import RUNNING
            if operation.status in RUNNING:
                await stop_and_report(session,flow,operation,'DEPENDENCY_BLOCKED',getattr(error,'code','DISCOVERY_STEP_FAILED'),
                    'Этап поиска не завершён. Результаты сохранены; новый цикл автоматически не запускается.')
                await session.commit()
            raise


async def execute(session,flow,operation):
    from app.services.creative_search import brief_for
    from app.services.resource_reserve import available
    from app.services.resource_search_context import search_context_fingerprint
    brief=brief_for(flow);cfg=configuration(flow)
    context=search_context_fingerprint(flow)
    rows=await available(session,flow)
    if rows:
        candidates=[(item,candidate) for item,candidate,_ in rows]
        for _,_,row in rows:row.status='RESERVED';row.reserved_at=utcnow();row.operation_id=operation.id
        await session.commit()
        return await process_candidates(session,flow,operation,candidates,brief,from_reserve=True)
    budget=await session.get(Budget,operation.youtube_budget_id)
    run=CreativeSearchRun(creative_flow_id=flow.id,brief_json=brief.model_dump(mode='json'),status='RUNNING',
        result_json={'productionOperationId':str(operation.id)})
    session.add(run);await session.flush()
    operation.status='SEARCHING';operation.current_stage='SEARCHING'
    await session.commit()
    repairing=bool(operation.metadata_json.get('repairAuthorized'))
    resuming=bool(operation.metadata_json.get('resumeExistingSearch'))
    event,_=await reserve(operation.id,'YOUTUBE_API','YOUTUBE',{} if resuming else {'search_cycles':1},dedup_key='search-cycle:'+str(run.id),method='DISCOVERY_CYCLE')
    from app.services.resource_search_cache import query_plan
    if resuming:
        saved=operation.metadata_json.get('searchConstraints') or {}
        constraints=search_constraints(brief,context,search_negatives(brief,operation,context))
        if saved!=constraints:
            raise ResourceControlError('SEARCH_CONTEXT_CHANGED',
                'Ограничения поиска изменились. Создайте новую попытку.',status='DEPENDENCY_BLOCKED')
        prior_queries=list(await session.scalars(select(OperationQuery).where(OperationQuery.operation_id==operation.id,OperationQuery.status=='COMPLETED')))
        requests=resume_requests(prior_queries,constraints)
        plan_json=operation.metadata_json.get('searchPlan') or {}
        cache_hit=True
        operation.metadata_json={**operation.metadata_json,'resumeExistingSearch':False}
    elif repairing:
        if operation.metadata_json.get('repairedSearchContextFingerprint')!=context:
            raise ResourceControlError('SEARCH_CONTEXT_CHANGED',
                'Контекст исправленного плана изменился. Создайте новую попытку.',status='DEPENDENCY_BLOCKED')
        from app.schemas.creative_search import SearchQueryPlan
        plan=SearchQueryPlan.model_validate(operation.metadata_json['repairedPlan']);cache_hit=True
        plan=plan.model_copy(update={'queries':[q for q in plan.queries if q.query in operation.metadata_json['repairedQueries']]})
        operation.metadata_json={**operation.metadata_json,'repairAuthorized':False}
    else:plan,cache_hit=await query_plan(session,flow,brief)
    if not resuming:
        await session.refresh(budget)
        families=operation.metadata_json.get('repairFamilyLimit',settings.autocreative_query_families) if repairing else settings.autocreative_query_families
        selected=enforce_search_budget(plan.queries,{**budget.limits_json,**budget.used_json})[:families]
        constraints=search_constraints(brief,context,search_negatives(brief,operation,context,plan=plan))
        requests=planned_requests(selected,constraints)
        plan_json=plan.model_dump()
        operation.metadata_json={**operation.metadata_json,'searchConstraints':constraints,'searchPlan':plan_json}
    run.plan_json={**plan_json,'executedQueries':[request['query'] for request in requests],
        'executedSearches':requests,'discardedQueries':max(0,len(plan_json.get('queries',[]))-len(requests)),'planCacheHit':cache_hit}
    await session.commit()
    if not requests:
        return await stop_search(session,flow,operation,run,'NO_PROGRESS','STOP_NO_NEW_QUERIES')
    from app.services.creative_mining_provider import YouTubeProvider,MiningProviderError
    from app.services.resource_search_cache import query_cache_key,result_get,result_put
    provider=YouTubeProvider(settings.youtube_api_key,operation_id=operation.id)
    ids=[];origins={};histories=[];errors=[]
    for request in requests:
        normalized=request['query'];channel=request['channelId'];query_hash=request['queryHash']
        await lock(session,'resource-query:'+str(operation.id))
        prior=await session.scalar(select(OperationQuery).where(OperationQuery.operation_id==operation.id,OperationQuery.query_hash==query_hash))
        if prior:
            if prior.status!='COMPLETED':
                return await stop_search(session,flow,operation,run,'DEPENDENCY_BLOCKED','QUERY_OUTCOME_UNKNOWN')
            found=prior.metadata_json.get('ids',[])
            for reference in found:origins.setdefault(reference,[]).append(normalized)
            ids.extend(found);await session.commit();continue
        row=OperationQuery(operation_id=operation.id,query_hash=query_hash,normalized_query=request['baseQuery'],metadata_json={'request':request})
        session.add(row);await session.commit()
        query_event,_=await reserve(operation.id,'YOUTUBE_API','YOUTUBE',{'search_queries':1},dedup_key='query:'+query_hash,method='QUERY',query=normalized)
        region=(flow.settings_json or {}).get('geo',['US'])[0]
        policy='creativeCommon' if cfg.strategy.source_policy=='OPEN_LICENSES' else None
        key,ttl=query_cache_key(normalized,language=brief.language,region=region,freshness_hours=brief.freshness_hours,license_policy=policy,channel_id=channel)
        cached=await result_get(session,key)
        if cached is not None:
            found=cached.get('ids',[])
            await reserve(operation.id,'YOUTUBE_API','YOUTUBE',{},dedup_key='search-cache:'+query_hash,provider='youtube',method='search.list',query=normalized,cache_hit=True)
        else:
            history=MiningSearchRun(user_id=flow.user_id,provider='youtube',query=normalized[:150],
                filters_json={'productionOperationId':str(operation.id),'fullQuery':normalized,'channelId':channel,'baseQuery':request['baseQuery']},status='processing')
            session.add(history);await session.commit();histories.append(history)
            try:
                found=await provider.search_ids(normalized,limit=settings.autocreative_results_per_family,
                    language=brief.language,region=region,video_license=policy,channel_id=channel,
                    published_after=utcnow()-timedelta(hours=brief.freshness_hours) if brief.freshness_hours else None)
            except MiningProviderError as exc:
                history.status='failed';history.error_code=exc.code;history.finished_at=utcnow();errors.append(exc.code)
                await session.commit();break
            history.status='ready';history.results_found=len(found);history.finished_at=utcnow()
            await result_put(session,key,{'ids':found},ttl);await session.commit()
        row.status='COMPLETED';row.metadata_json={'ids':found,'cacheHit':cached is not None,'request':request}
        for reference in found:origins.setdefault(reference,[]).append(normalized)
        ids.extend(found);await session.commit()
        await settle(query_event,result_count=len(found),unique_result_count=len(set(found)))
    if errors and not ids:
        from app.services.autopilot_discovery import provider_retry_at
        until=provider_retry_at(errors,utcnow())
        if until:update_state(flow,providerUnavailableUntil=until.isoformat())
        run.result_json={**run.result_json,'errors':errors,'found':0}
        return await stop_search(session,flow,operation,run,'DEPENDENCY_BLOCKED',errors[0])
    unique=list(dict.fromkeys(ids))[:50]
    if not unique:return await stop_search(session,flow,operation,run,'NO_PROGRESS','STOP_NO_NEW_CANDIDATES')
    metadata_key=digest({'provider':'youtube','method':'videos.list','ids':sorted(unique)})
    cached_metadata=await result_get(session,metadata_key)
    from app.services.creative_mining_provider import ReferenceMetadata
    from datetime import datetime
    if cached_metadata is not None:
        details=[]
        for value in cached_metadata['rows']:
            value=dict(value)
            if value.get('published_at'):value['published_at']=datetime.fromisoformat(value['published_at'])
            details.append(ReferenceMetadata(**value))
        await reserve(operation.id,'YOUTUBE_API','YOUTUBE',{},dedup_key='metadata-cache:'+metadata_key,cache_hit=True,provider='youtube',method='videos.list')
    else:
        details=await provider.get_many(unique,include_channel_metrics=False)
        from dataclasses import asdict
        serialized=[]
        for value in details:
            data=asdict(value)
            if data.get('published_at'):data['published_at']=data['published_at'].isoformat()
            serialized.append(data)
        await result_put(session,metadata_key,{'rows':serialized},86400)
    await session.commit()
    seen=set(operation.metadata_json.get('seenProviderIds',[]));new_ids=set(unique)-seen;seen.update(unique)
    await reserve(operation.id,'YOUTUBE_API','YOUTUBE',{'raw_results':len(ids),'unique_candidates':len(new_ids)},
        dedup_key='collection:'+str(run.id),method='COLLECTION')
    from app.services.creative_mining import upsert_candidate
    from app.services.auto_creatives import attach_idea
    from app.services.resource_reserve import remember
    from app.db.models import Post,Account
    from app.services.creative_mining_provider import youtube_id_from_url
    published=set()
    for url in await session.scalars(select(Post.post_url).join(Account,Account.id==Post.account_id).where(
            Account.user_id==flow.user_id,Post.post_url.is_not(None))):
        try:published.add(youtube_id_from_url(url))
        except MiningProviderError:pass
    candidates=[];duplicate=0;rejected=0;known=set();own=0
    for data in details:
        if data.reference_id in published:own+=1;continue
        candidate=await upsert_candidate(session,flow.user_id,data)
        previous=await session.scalar(select(FlowItem).where(FlowItem.creative_flow_id==flow.id,FlowItem.candidate_id==candidate.id,FlowItem.kind=='IDEA'))
        if previous:
            duplicate+=1
            if previous.stage in {'REJECTED','SKIPPED','PUBLISHED','SELECTED'} or previous.data_json.get('feedbackRejected'):
                rejected+=1;continue
            known.add(str(candidate.id))
        item=previous or await attach_idea(session,flow,candidate)
        item.data_json={**item.data_json,'productionOperationId':str(operation.id),'foundByQueries':origins.get(candidate.provider_reference_id,[]),
            'searchConstraints':constraints}
        await remember(session,flow,candidate,operation_id=operation.id)
        candidates.append((item,candidate))
    prior=operation.metadata_json.get('collection',{})
    collection={'raw':prior.get('raw',0)+len(ids),'unique':len(seen),'duplicateThisRun':len(ids)-len(unique),
        'duplicateExisting':prior.get('duplicateExisting',0)+duplicate,'previouslyRejected':prior.get('previouslyRejected',0)+rejected,
        'newForFlow':prior.get('newForFlow',0)+len(candidates)-len(known),'ownPublications':prior.get('ownPublications',0)+own}
    operation.metadata_json={**operation.metadata_json,'collection':collection,'seenProviderIds':sorted(seen)}
    operation.progress_json={**operation.progress_json,'new_unique_candidates':collection['newForFlow']}
    await session.commit();await settle(event)
    return await process_candidates(session,flow,operation,candidates,brief,run=run,from_reserve=False)


async def stop_search(session,flow,operation,run,status,reason):
    if run:run.status='PARTIAL';run.finished_at=utcnow()
    await stop_and_report(session,flow,operation,status,reason)
    await session.commit()


async def process_candidates(session,flow,operation,candidates,brief,*,run=None,from_reserve=False):
    from app.services.discovery_local_filter import filter_and_rank
    from app.services.resource_reserve import remember
    from app.services.resource_search_context import saved_search_feedback,search_context_fingerprint
    from collections import Counter
    context=search_context_fingerprint(flow)
    constraints=search_constraints(brief,context,search_negatives(brief,operation,context,candidates=candidates))
    brief=brief.model_copy(update={'negative_keywords':constraints['negativeKeywords']})
    operation.metadata_json={**operation.metadata_json,'searchConstraints':constraints}
    for item,_ in candidates:item.data_json={**item.data_json,'searchConstraints':constraints}
    eligible,rejections=filter_and_rank(candidates,brief);reasons=Counter()
    by_item={item.id:candidate for item,candidate in candidates}
    for item,reason in rejections:
        reasons[reason]+=1;item.stage='REJECTED';item.data_json={**item.data_json,'selectionReasons':[reason]}
        await remember(session,flow,by_item[item.id],operation_id=operation.id,status='BLOCKED',reason=reason)
    outcome=filter_yield(len(eligible),len(candidates))
    operation.status='FILTERING';operation.current_stage='FILTERING'
    operation.metadata_json={**operation.metadata_json,'filterYield':{**outcome,'rejectionReasons':dict(reasons)},'usingReserve':from_reserve}
    operation.progress_json={**operation.progress_json,'new_metadata_pass':len(eligible)}
    if run:run.result_json={**run.result_json,'found':len(candidates),'metadataRejected':sum(reasons.values()),
        'newUnique':operation.progress_json.get('new_unique_candidates',0),'candidateIds':[str(c.id) for _,c in candidates]}
    await session.commit()
    if not candidates:return await stop_search(session,flow,operation,run,'NO_PROGRESS','STOP_NO_NEW_CANDIDATES')
    if outcome['status']=='FILTER_COLLAPSE' or not eligible:
        return await stop_search(session,flow,operation,run,'FILTER_COLLAPSE','STOP_FILTER_COLLAPSE')
    # Actual-file PASS evidence outranks metadata. Consume it before buying
    # another semantic request, with rights and file checks still in creation.
    from app.services.auto_creative_search import current_gate,create_when_allowed
    from app.services.storage import storage
    from app.db.models import MediaAsset
    reused=0
    for item,candidate in eligible:
        gate=await current_gate(session,flow,item)
        if not gate or gate.status!='PASS' or not gate.asset_id:continue
        asset=await session.get(MediaAsset,gate.asset_id)
        if not asset or asset.user_id!=flow.user_id or asset.status!='ready' or not asset.source_path or not storage.path(asset.source_path).is_file():continue
        item.data_json={**item.data_json,'productionOperationId':str(operation.id)}
        await create_when_allowed(session,flow,item,gate)
        reused+=1
        if reused>=operation.goal_pass_sources:break
    if reused:
        operation.status='PLANNING';operation.current_stage='PLANNING'
        operation.metadata_json={**operation.metadata_json,'reusedPassSources':reused}
        if run:run.status='COMPLETED';run.finished_at=utcnow()
        await session.commit();return
    # Use one existing batch reranker, capped by the whole operation AI budget.
    # No per-candidate AI requests and no automatic second batch.
    from app.services.autopilot_discovery import rank_batch,semantic_passes
    processing=await session.get(Budget,operation.processing_budget_id)
    top=eligible[:min(5,int(processing.limits_json['max_semantic_checks']))]
    from app.schemas.creative_search import CandidateSemanticAnalysis
    from app.services.creative_search import brief_hash
    results={};pending=[]
    for item,candidate in top:
        saved=item.data_json.get('semanticAnalysis') or {}
        try:
            if (saved.get('status')!='COMPLETED' or saved.get('briefHash')!=brief_hash(brief)
                    or saved.get('contextFingerprint')!=context):raise ValueError('Stale semantic evidence')
            results[str(candidate.id)]=CandidateSemanticAnalysis.model_validate({key:saved[key] for key in CandidateSemanticAnalysis.model_fields})
        except (ValueError,KeyError,TypeError):pending.append((item,candidate))
    if pending:results.update(await rank_batch(flow,brief,pending,saved_search_feedback(flow)))
    ranked=[]
    for item,candidate in top:
        result=results[str(candidate.id)]
        item.data_json={**item.data_json,'semanticAnalysis':{**result.model_dump(),'status':'COMPLETED','briefHash':brief_hash(brief),'contextFingerprint':context},
            'productionOperationId':str(operation.id)}
        if semantic_passes(result,brief.relevance_threshold):ranked.append((item,candidate,result));item.stage='CHECKING'
        else:
            item.stage='REJECTED';await remember(session,flow,candidate,operation_id=operation.id,status='BLOCKED',reason='SEMANTIC_REJECTED')
    operation.progress_json={**operation.progress_json,'new_semantic_pass':len(ranked)}
    if not ranked:return await stop_search(session,flow,operation,run,'NO_PROGRESS','STOP_NO_SEMANTIC_PASS')
    from app.services.adaptive_discovery import start_cycle
    if run is None:
        run=CreativeSearchRun(creative_flow_id=flow.id,brief_json=brief.model_dump(mode='json'),status='RUNNING',
            result_json={'productionOperationId':str(operation.id),'reserveOnly':True})
        session.add(run);await session.flush()
    budget={'topK':min(5,len(ranked)),'video':processing.limits_json['max_video_checks'],
        'targetPassSources':operation.goal_pass_sources}
    operation.status='ANALYZING';operation.current_stage='ANALYZING'
    await session.commit()
    requested=await start_cycle(session,flow,run,ranked,budget)
    run.status='COMPLETED';run.finished_at=utcnow()
    run.result_json={**run.result_json,'semanticChecked':len(top),'semanticPassed':len(ranked),'videoRequested':requested}
    await session.commit()