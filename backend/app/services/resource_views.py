"""Honest separated resource totals; a successful request is not a ready creative."""
from collections import defaultdict
from sqlalchemy import select
from app.db.resource_models import AutoCreativeProductionOperation as Operation,ResourceUsageEvent
from app.services.production_operations import describe
from app.services.resource_ledger import active_for_flow


async def candidate_query(session,operation):
    """Membership comes from saved operation results, never a new search."""
    from uuid import UUID
    from sqlalchemy import or_,and_
    from app.db.models import CreativeCandidate
    from app.db.auto_creative_models import CreativeSearchRun,FlowItem
    ids=set();brief_hash=None
    runs=list(await session.scalars(select(CreativeSearchRun).where(CreativeSearchRun.creative_flow_id==operation.flow_id,
        CreativeSearchRun.result_json['productionOperationId'].as_string()==str(operation.id)).order_by(CreativeSearchRun.created_at.desc())))
    for run in runs:
        for raw in (run.result_json or {}).get('candidateIds',[]):
            try:ids.add(UUID(str(raw)))
            except (ValueError,TypeError):continue
        if brief_hash is None:
            from app.schemas.creative_search import SearchBrief
            from app.services.creative_search import brief_hash as digest
            try:brief_hash=digest(SearchBrief.model_validate(run.brief_json))
            except (ValueError,TypeError):pass
    reviewed=operation.metadata_json.get('reviewRequiredItemId')
    if reviewed:
        try:item=await session.get(FlowItem,UUID(reviewed))
        except (ValueError,TypeError):item=None
        if item and item.creative_flow_id==operation.flow_id and item.candidate_id:ids.add(item.candidate_id)
    references=[v for v in operation.metadata_json.get('seenProviderIds',[]) if isinstance(v,str)][:1000]
    query=select(FlowItem,CreativeCandidate).join(CreativeCandidate,CreativeCandidate.id==FlowItem.candidate_id).where(
        FlowItem.creative_flow_id==operation.flow_id,FlowItem.kind=='IDEA',CreativeCandidate.user_id==operation.user_id,
        or_(FlowItem.data_json['productionOperationId'].as_string()==str(operation.id),CreativeCandidate.id.in_(ids),
            and_(CreativeCandidate.provider=='youtube',CreativeCandidate.provider_reference_id.in_(references))))
    return query,brief_hash


async def candidate_assets(session,operation,items,brief_hash):
    from app.db.models import MediaAsset
    from app.db.auto_creative_models import VideoSuitabilityAnalysis,FlowSource
    ids=[c.id for _,c in items]
    gates=list(await session.scalars(select(VideoSuitabilityAnalysis).where(VideoSuitabilityAnalysis.creative_flow_id==operation.flow_id,
        VideoSuitabilityAnalysis.candidate_id.in_(ids)).order_by(VideoSuitabilityAnalysis.created_at.desc()))) if ids else []
    sources=list(await session.scalars(select(FlowSource).where(FlowSource.creative_flow_id==operation.flow_id,
        FlowSource.id.in_([i.source_id for i,_ in items if i.source_id])))) if items else []
    source_assets={s.id:s.asset_id for s in sources}
    asset_ids={g.asset_id for g in gates if g.asset_id}|set(source_assets.values())
    assets={a.id:a for a in await session.scalars(select(MediaAsset).where(MediaAsset.id.in_(asset_ids),
        MediaAsset.user_id==operation.user_id))} if asset_ids else {}
    result={}
    from app.services.storage import storage
    for item,candidate in items:
        relevant=[g for g in gates if g.candidate_id==candidate.id]
        matching=next((g for g in relevant if brief_hash and g.brief_hash==brief_hash),None)
        ordered=[matching] if matching else []
        ordered.extend(g for g in relevant if g is not matching)
        options=[assets.get(g.asset_id) for g in ordered if g.asset_id]
        options.append(assets.get(source_assets.get(item.source_id)))
        asset=next((a for a in options if a and a.source_path and storage.path(a.source_path).is_file()),None)
        result[candidate.id]=(matching,asset)
    return result


async def candidates(session,operation,*,limit=20,offset=0):
    from sqlalchemy import func
    from urllib.parse import urlsplit
    query,brief_hash=await candidate_query(session,operation)
    total=await session.scalar(select(func.count()).select_from(query.subquery()))
    from app.db.auto_creative_models import FlowItem
    rows=list((await session.execute(query.order_by(FlowItem.updated_at.desc(),FlowItem.id).offset(offset).limit(limit))).all())
    files=await candidate_assets(session,operation,rows,brief_hash);result=[]
    for item,candidate in rows:
        gate,asset=files[candidate.id];current=item.data_json.get('productionOperationId')==str(operation.id)
        status='FOUND';label='Ещё не проверено';reasons=[]
        if not current:status='PREVIOUS';label='Уже есть в истории потока'
        if current:
            if item.stage in {'REJECTED','SKIPPED'}:
                status='FILTERED';label='Отсеян при отборе'
                reasons=item.data_json.get('selectionReasons') or (item.data_json.get('semanticAnalysis') or {}).get('reasons') or []
            elif item.stage=='NEEDS_ATTENTION':status='ATTENTION';label='Проверка не завершена'
            elif item.stage in {'CHECKING','DOWNLOADING'}:status='CHECKING';label='Проверяем исходник'
            elif item.stage in {'SELECTED','CREATING'}:status='PLANNING';label='Передан на подготовку'
        if gate:
            status,label={'PASS':('PASS','Исходник прошёл проверку'),'WARN':('WARN','Есть предупреждения'),
                'REJECT':('REJECT','Отклонён проверкой видео'),'FAILED':('ATTENTION','Проверка не завершена')}.get(
                    gate.status,('CHECKING','Проверяем исходник'))
            reasons=(gate.result_json or {}).get('reasons') or reasons
        if isinstance(reasons,str):reasons=[reasons]
        reasons=list(dict.fromkeys(r[:500] for r in reasons if isinstance(r,str) and r.strip()))[:4]
        source_url=candidate.url if urlsplit(candidate.url or '').scheme in {'http','https'} else None
        result.append({'id':str(candidate.id),'title':candidate.title or 'Видео без названия','channel':candidate.channel_name,
            'provider':candidate.provider,'sourceUrl':source_url,'durationSeconds':candidate.duration_seconds,'views':candidate.views,
            'status':status,'statusLabel':label,'reasons':reasons,'fromPreviousRun':not current,
            'fileAvailable':bool(asset),'sourcePreviewUrl':f'/api/auto-creatives/operations/{operation.id}/candidates/{candidate.id}/file' if asset else None,
            'previewOutputId':item.preview_output_id,'assessmentAt':gate.finished_at if gate else None})
    return {'operationId':str(operation.id),'total':total,'offset':offset,'limit':limit,'items':result}


async def candidate_file(session,operation,candidate_id):
    from app.db.models import CreativeCandidate
    from app.core.errors import NotFound
    query,brief_hash=await candidate_query(session,operation)
    row=(await session.execute(query.where(CreativeCandidate.id==candidate_id))).first()
    if row:
        _,asset=(await candidate_assets(session,operation,[row],brief_hash))[candidate_id]
        if asset:return asset
    raise NotFound('Сохранённый исходник этого кандидата недоступен')


async def flow_status(session,flow):
    operation=await active_for_flow(session,flow.id)
    if not operation:operation=await session.scalar(select(Operation).where(Operation.flow_id==flow.id).order_by(Operation.created_at.desc()).limit(1))
    public=await describe(session,operation)
    if not operation:return {'operation':None,'resources':{},'counts':{}}
    events=list(await session.scalars(select(ResourceUsageEvent).where(ResourceUsageEvent.operation_id==operation.id)))
    return {'operation':public,'resources':totals(events),'counts':operation.metadata_json.get('collection',{})}


def totals(events):
    result={}
    for row in events:
        value=result.setdefault(row.resource_type,{'requests':0,'quotaUnits':0,'cacheHits':0,'failures':0,'reserved':{},'measured':{}})
        if row.cache_hit:value['cacheHits']+=1;continue
        value['requests']+=row.request_count;value['quotaUnits']+=row.quota_units
        value['failures']+=int(row.status in {'FAILED','UNKNOWN'})
        for field,target in [('reserved_json','reserved'),('measured_json','measured')]:
            for key,amount in getattr(row,field).items():value[target][key]=value[target].get(key,0)+amount
    return result


async def usage(session,*,start,end,owner=None,flow_id=None,operation_id=None,resource_type=None,environment=None,limit=100,offset=0):
    query=select(ResourceUsageEvent).where(ResourceUsageEvent.started_at>=start,ResourceUsageEvent.started_at<end)
    for field,value in [('user_id',owner),('flow_id',flow_id),('operation_id',operation_id),('resource_type',resource_type),('environment',environment)]:
        if value is not None:query=query.where(getattr(ResourceUsageEvent,field)==value)
    rows=list(await session.scalars(query.order_by(ResourceUsageEvent.started_at.desc())))
    return {'resources':totals(rows),'total':len(rows),'items':[
        {name:getattr(row,name) for name in ('id','operation_id','flow_id','resource_type','provider','method',
         'normalized_query','request_count','quota_units','cache_hit','retry','retry_reason','result_count',
         'unique_result_count','status','error_code','started_at','finished_at','reserved_json','measured_json')}
        for row in rows[offset:offset+limit]]}
