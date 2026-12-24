"""Usage reporting never includes prompts, model output, audio or credentials."""
from collections import defaultdict
from decimal import Decimal
from sqlalchemy import select
from app.core.config import settings
from app.db.ai_models import AIUsageEvent
from app.services.ai_budget import CHARGED


def metrics(rows):
    calls=[r for r in rows if r.status in CHARGED and not r.cache_hit]
    known=[r.estimated_cost_usd for r in calls if r.estimated_cost_usd is not None]
    unknown=sum(r.estimated_cost_usd is None for r in calls)
    return {'requests':len(calls),'cacheHits':sum(bool(r.cache_hit) for r in rows),
        'cacheHitRate':sum(bool(r.cache_hit) for r in rows)/max(1,len(calls)+sum(bool(r.cache_hit) for r in rows)),
        'retryRate':sum(r.attempt_number>1 for r in calls)/max(1,len(calls)),
        'inputTokens':None if any(r.input_tokens is None for r in calls) else sum(r.input_tokens for r in calls),
        'cachedInputTokens':None if any(r.cached_input_tokens is None for r in calls) else sum(r.cached_input_tokens for r in calls),
        'outputTokens':None if any(r.output_tokens is None for r in calls) else sum(r.output_tokens for r in calls),
        'imageCount':sum(r.image_count for r in calls),
        'audioCalls':sum(r.operation_type=='AUDIO_ANALYSIS' for r in calls),
        'unknownUsageRequests':sum(r.input_tokens is None or r.output_tokens is None for r in calls),
        'estimatedCostUsd':float(sum(known,Decimal(0))) if not unknown else None,
        'knownEstimatedCostUsd':float(sum(known,Decimal(0))),
        'unknownCostRequests':unknown,'reservedUsd':float(sum((r.reserved_cost_usd for r in calls if r.estimated_cost_usd is None),Decimal(0))),
        'blockedRequests':sum(r.status=='BLOCKED' for r in rows)}


async def usage_report(session,*,start,end,owner=None,flow_id=None,environment=None,campaign_id=None,
        operation_type=None,model=None,cache_hit=None,retry=None,limit=100,offset=0):
    query=select(AIUsageEvent).where(AIUsageEvent.started_at>=start,AIUsageEvent.started_at<end)
    for field,value in {'user_id':owner,'flow_id':flow_id,'environment':environment,'campaign_id':campaign_id,
            'operation_type':operation_type,'model':model,'cache_hit':cache_hit}.items():
        if value is not None:query=query.where(getattr(AIUsageEvent,field)==value)
    if retry is not None:query=query.where(AIUsageEvent.attempt_number>1 if retry else AIUsageEvent.attempt_number==1)
    rows=list(await session.scalars(query.order_by(AIUsageEvent.started_at.desc())))
    groups=defaultdict(list)
    for row in rows:groups[(row.environment,row.operation_type,row.model)].append(row)
    items=[]
    for row in rows[offset:offset+limit]:
        items.append({k:getattr(row,k) for k in ('id','request_id','previous_request_id','provider_request_id','environment',
            'openai_project_id','api_key_id_masked','flow_id','operation_id','campaign_id','source_id','variant_id','user_id',
            'operation_type','model','execution_mode','budget_bucket','input_tokens','cached_input_tokens','output_tokens',
            'audio_input_tokens','audio_output_tokens','image_count','image_detail','frame_count','estimated_cost_usd',
            'cache_hit','retry_reason','attempt_number','started_at','finished_at','status','error_code')})
    summary=metrics(rows)
    # Outcomes are counted in their own period, never inferred from successful
    # HTTP responses. The empty ledger needs no application outcome queries.
    pass_sources=ready_videos=published_videos=0
    flow_ids={r.flow_id for r in rows if r.flow_id}
    if flow_ids and (environment is None or environment==settings.ai_environment):
        from app.db.auto_creative_models import VideoSuitabilityAnalysis,FlowItem,CreativeDistribution
        from app.db.models import Post,PostStatus
        gates=list(await session.scalars(select(VideoSuitabilityAnalysis).where(
            VideoSuitabilityAnalysis.creative_flow_id.in_(flow_ids),VideoSuitabilityAnalysis.status=='PASS',
            VideoSuitabilityAnalysis.finished_at>=start,VideoSuitabilityAnalysis.finished_at<end)))
        pass_sources=len({(g.creative_flow_id,(g.result_json or {}).get('checksum') or str(g.candidate_id)) for g in gates})
        variants=list(await session.scalars(select(FlowItem).where(FlowItem.creative_flow_id.in_(flow_ids),
            FlowItem.kind=='VARIANT',FlowItem.updated_at>=start,FlowItem.updated_at<end)))
        ready_videos=sum(bool(i.output_id and (i.qa_json or {}).get('status')=='PASSED') for i in variants)
        posts=list(await session.scalars(select(Post.id).join(CreativeDistribution,CreativeDistribution.post_id==Post.id).where(
            CreativeDistribution.creative_flow_id.in_(flow_ids),Post.status==PostStatus.published,Post.actual_time>=start,Post.actual_time<end)))
        published_videos=len(set(posts))
    cost=summary['estimatedCostUsd']
    summary.update(passSources=pass_sources,readyVideos=ready_videos,publishedVideos=published_videos,
        costPerPassSourceUsd=cost/pass_sources if cost is not None and pass_sources else None,
        costPerReadyVideoUsd=cost/ready_videos if cost is not None and ready_videos else None,
        costPerPublishedVideoUsd=cost/published_videos if cost is not None and published_videos else None)
    return {'summary':summary,'byOperation':[{'environment':key[0],'operationType':key[1],'model':key[2],**metrics(value)}
        for key,value in sorted(groups.items())],'items':items,'total':len(rows),'limit':limit,'offset':offset,
        'costLabel':'Расчётная стоимость','period':{'start':start,'end':end}}
