"""Rolling capacity planning. This module reserves content; the shared Scheduler publishes."""
from dataclasses import dataclass
from datetime import UTC,date,datetime,time,timedelta
import hashlib,random
from zoneinfo import ZoneInfo
from sqlalchemy import select
from app.core.errors import Conflict,Invalid
from app.db.models import Account,Post,PostStatus,StudioOutput,Video,utcnow
from app.db.auto_creative_models import CreativeDistribution,FlowItem,FlowSource
from app.db.autopilot_models import AutoCreativePlacement
from app.services.autopilot_config import configuration,state

ACTIVE_PLACEMENTS={'PLANNED','SCHEDULED','PUBLISHING','PUBLISHED'}


def utc(value):
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


@dataclass(frozen=True)
class CalendarSlot:
    account_id:str
    at:datetime


def plan_slots(flow_id,publishing,account_ids,occupied,*,now):
    """Deterministic, window-bounded suggestions respecting every account's other posts."""
    if publishing.mode=='PREVIEW_ONLY':return []
    zone=ZoneInfo(publishing.timezone);local=utc(now).astimezone(zone)
    first=local.date()
    end_time=time.fromisoformat(publishing.window_end)
    if local>=datetime.combine(first,end_time,tzinfo=zone):first+=timedelta(days=1)
    gap=timedelta(minutes=publishing.minimum_interval)
    jitter=publishing.randomize_minutes*60
    opening=time.fromisoformat(publishing.window_start);closing=time.fromisoformat(publishing.window_end)
    by_account={str(i):[] for i in account_ids}
    for row in occupied:
        account=str(row['accountId'])
        if account in by_account and row.get('status') not in {'cancelled','CANCELLED','SKIPPED'}:
            by_account[account].append(utc(row['at']))
    result=[]
    for account in sorted(by_account):
        used=sorted(set(by_account[account]))
        for day_index in range(publishing.buffer_days):
            day=first+timedelta(days=day_index)
            floor=datetime.combine(day,opening,tzinfo=zone).astimezone(UTC)
            ceiling=datetime.combine(day,closing,tzinfo=zone).astimezone(UTC)
            # All publications consume capacity, not only those of this flow.
            same_day=[v for v in used if v.astimezone(zone).date()==day]
            remaining=max(0,publishing.posts_per_day-len(same_day))
            if not remaining:continue
            width=(ceiling-floor).total_seconds()
            bases=[floor+timedelta(seconds=width/2)] if publishing.posts_per_day==1 else [
                floor+timedelta(seconds=jitter+(width-2*jitter)*n/(publishing.posts_per_day-1))
                for n in range(publishing.posts_per_day)]
            rng=random.Random(int.from_bytes(hashlib.sha256(f'{flow_id}:{account}:{day.isoformat()}'.encode()).digest()[:8],'big'))
            proposals=[v+timedelta(seconds=rng.uniform(-jitter,jitter)) for v in bases]
            # Search nearby within this same window. We never move a slot to
            # another day, shrink the requested gap or exceed the daily cap.
            for base in proposals:
                if remaining<=0:break
                candidates=[base]
                for minutes in range(1,max(1,int(width//60))+1):
                    candidates.extend([base+timedelta(minutes=minutes),base-timedelta(minutes=minutes)])
                found=next((v for v in candidates if floor<=v<=ceiling and v>=utc(now)+timedelta(minutes=5)
                    and all(abs(v-other)>=gap for other in used)),None)
                if found is None:continue
                result.append(CalendarSlot(account,found));used.append(found);remaining-=1
    return sorted(result,key=lambda s:(s.at,s.account_id))


async def occupancy(session,accounts,*,now=None):
    ids=[a.id for a in accounts]
    if not ids:return []
    rows=[];linked=set()
    for p in await session.scalars(select(AutoCreativePlacement).where(AutoCreativePlacement.account_id.in_(ids),
            AutoCreativePlacement.status.in_(ACTIVE_PLACEMENTS|{'PAUSED'}))):
        if p.post_id:linked.add(p.post_id)
        rows.append({'accountId':str(p.account_id),'at':utc(p.scheduled_at),'status':p.status,'itemId':str(p.item_id),'placementId':str(p.id),
            'sourceKey':p.metadata_json.get('sourceKey')})
    posts=(await session.execute(select(Post,Video.structure_json).join(Video,Video.id==Post.video_id).where(Post.account_id.in_(ids),Post.status!=PostStatus.cancelled,
        Post.scheduled_time>=utc(now or utcnow())-timedelta(days=2)))).all()
    for p,structure in posts:
        if p.id in linked:continue
        structure=structure or {}
        rows.append({'accountId':str(p.account_id),'at':utc(p.actual_time or p.scheduled_time),'status':p.status.value,'postId':p.id,
            'sourceKey':structure.get('referenceId') or structure.get('creativeReferenceId')})
    return rows


async def reserve(session,flow,accounts,items,*,now=None):
    """Idempotent allocation with per-account locking; no upload or phone action."""
    from app.services.autopilot_config import preview_only
    if preview_only(flow):return []
    cfg=configuration(flow);now=now or utcnow()
    if not accounts or not items:return []
    for ident in sorted(a.id for a in accounts):await session.get(Account,ident,with_for_update=True)
    existing=list(await session.scalars(select(AutoCreativePlacement).where(AutoCreativePlacement.flow_id==flow.id)))
    existing_by_pair={(p.item_id,p.account_id):p for p in existing}
    allocated={p.item_id for p in existing if p.status not in {'CANCELLED','SKIPPED'}}
    occupied=await occupancy(session,accounts,now=now)
    source_history={}
    for row in occupied:
        if row.get('sourceKey'):source_history.setdefault(row['accountId'],[]).append((row['at'],row['sourceKey']))
    slots=plan_slots(flow.id,cfg.publishing,[a.id for a in accounts],occupied,now=now)
    by_id={str(a.id):a for a in accounts};created=[]
    available=[i for i in items if i.id not in allocated]
    distributed=set()
    variant_ids=list({i.variant_id for i in available if i.variant_id})
    # Account locks above serialize reservations. Read duplicate history in
    # bounded batches, rather than one query for every item in every slot.
    for offset in range(0,len(variant_ids),500):
        distributed.update((await session.execute(select(CreativeDistribution.account_id,CreativeDistribution.variant_id)
            .where(CreativeDistribution.account_id.in_([a.id for a in accounts]),
                CreativeDistribution.variant_id.in_(variant_ids[offset:offset+500])))).all())
    for slot in slots:
        account=by_id[slot.account_id]
        eligible=[]
        for i in available:
            source_key=str(i.candidate_id or i.source_id or i.parent_id or i.id)
            from app.services.autopilot_accounts import language_code
            language=i.data_json.get('plan',{}).get('language')
            expected=(account.classification_json or {}).get('language')
            if language and language not in {'auto','any'} and expected and language_code(language)!=language_code(expected):continue
            previous=[v for v in source_history.get(slot.account_id,[]) if v[0]<slot.at]
            following=[v for v in source_history.get(slot.account_id,[]) if v[0]>slot.at]
            if previous and max(previous,key=lambda v:v[0])[1]==source_key:continue
            if following and min(following,key=lambda v:v[0])[1]==source_key:continue
            if (account.id,i.variant_id) in distributed:continue
            eligible.append((source_key,i))
        if not eligible:continue
        source_key,item=min(eligible,key=lambda pair:(sum(key==pair[0] for _,key in source_history.get(slot.account_id,[])),utc(pair[1].created_at),str(pair[1].id)))
        placement=existing_by_pair.get((item.id,account.id))
        if placement is None:
            placement=AutoCreativePlacement(flow_id=flow.id,item_id=item.id,account_id=account.id,platform=account.platform.value,
                scheduled_at=slot.at,status='PLANNED',metadata_json={'sourceKey':source_key,'trialOnly':bool(state(flow).get('trialOnly',True))})
            session.add(placement)
            existing_by_pair[(item.id,account.id)]=placement
        elif placement.status in {'CANCELLED','SKIPPED'}:
            placement.scheduled_at=slot.at;placement.status='PLANNED';placement.version+=1
        else:continue
        distributed.add((account.id,item.variant_id))
        source_history.setdefault(slot.account_id,[]).append((slot.at,source_key));available.remove(item);created.append(placement)
    await session.flush();return created


async def change_placement(session,flow,payload,accounts):
    import uuid
    placement=await session.get(AutoCreativePlacement,payload.placement_id,with_for_update=True)
    if not placement or placement.flow_id!=flow.id:raise Invalid('Публикация не найдена в этом автопилоте','PLACEMENT_NOT_FOUND')
    if placement.version!=payload.version:raise Conflict('Календарь изменился. Обновите страницу','CALENDAR_STALE')
    if placement.status in {'PUBLISHING','PUBLISHED'}:raise Conflict('Публикация уже началась','PUBLICATION_STARTED')
    cfg=configuration(flow);zone=ZoneInfo(cfg.publishing.timezone)
    replacement=None
    if payload.replacement_item_id and payload.replacement_item_id!=placement.item_id:
        replacement=await session.get(FlowItem,payload.replacement_item_id,with_for_update=True)
        if (not replacement or replacement.creative_flow_id!=flow.id or replacement.stage!='READY_TO_PUBLISH'
                or not replacement.approved_at or replacement.qa_json.get('errors') or replacement.qa_json.get('status')=='FAILED'):
            raise Invalid('Выберите одобренный и готовый ролик этого автопилота','REPLACEMENT_NOT_READY')
        from app.services.auto_creatives import usable_source,check_review_identity
        output=await session.get(StudioOutput,replacement.output_id)
        if not output or output.status.value!='ready' or not output.video_id:raise Invalid('Полный файл ещё не готов','OUTPUT_NOT_READY')
        await usable_source(session,flow,replacement);await check_review_identity(session,replacement,output)
    ident=payload.account_id or placement.account_id
    account=next((a for a in accounts if a.id==ident),None)
    if not account:raise Invalid('Аккаунт недоступен для этого автопилота','ACCOUNT_NOT_READY')
    try:at=utc(datetime.fromisoformat(payload.scheduled_at.replace('Z','+00:00'))) if payload.scheduled_at else utc(placement.scheduled_at)
    except ValueError:raise Invalid('Проверьте время публикации','INVALID_PUBLISH_TIME') from None
    local=at.astimezone(zone)
    if payload.paused is not True and (at<utcnow()+timedelta(minutes=5) or not cfg.publishing.window_start<=local.strftime('%H:%M')<=cfg.publishing.window_end):
        raise Invalid('Выберите будущее время внутри окна публикаций','OUTSIDE_PUBLISH_WINDOW')
    await session.get(Account,ident,with_for_update=True)
    chosen=replacement or await session.get(FlowItem,placement.item_id)
    duplicate=await session.scalar(select(AutoCreativePlacement.id).where(AutoCreativePlacement.item_id==chosen.id,
        AutoCreativePlacement.account_id==ident,AutoCreativePlacement.id!=placement.id).limit(1))
    used=await session.scalar(select(CreativeDistribution.post_id).where(CreativeDistribution.variant_id==chosen.variant_id,
        CreativeDistribution.account_id==ident).limit(1))
    if duplicate or used is not None and used!=placement.post_id:raise Conflict('Этот ролик уже назначен выбранному аккаунту','VARIANT_ALREADY_DISTRIBUTED')
    occupied=await occupancy(session,[account])
    others=[r for r in occupied if r.get('placementId')!=str(placement.id) and r.get('postId')!=placement.post_id]
    if replacement or ident!=placement.account_id or payload.scheduled_at:
        source_key=str(chosen.candidate_id or chosen.source_id or chosen.parent_id or chosen.id)
        previous=[r for r in others if r['at']<at];following=[r for r in others if r['at']>at]
        neighbours=([max(previous,key=lambda r:r['at'])] if previous else [])+([min(following,key=lambda r:r['at'])] if following else [])
        if any(r.get('sourceKey')==source_key for r in neighbours):
            raise Conflict('Рядом уже стоит ролик из того же исходника. Выберите другой ролик или время','SOURCE_ADJACENCY_CONFLICT')
    if any(abs(at-r['at'])<timedelta(minutes=cfg.publishing.minimum_interval) for r in others):
        raise Conflict('Не соблюдается минимальный интервал между публикациями','PUBLISH_INTERVAL_COLLISION')
    if sum(r['at'].astimezone(zone).date()==local.date() for r in others)>=cfg.publishing.posts_per_day:
        raise Conflict('На этот день уже набрано заданное число публикаций','PUBLISH_DAY_FULL')
    if placement.post_id:
        from app.db.models import VmosTask
        from app.services.auto_creatives import require_flow_approval
        post=await session.get(Post,placement.post_id,with_for_update=True)
        task=await session.scalar(select(VmosTask.id).where(VmosTask.post_id==placement.post_id).limit(1))
        if (not post or post.account_id!=placement.account_id or post.external_ref or post.actual_time or task
                or post.status not in {PostStatus.scheduled,PostStatus.cancelled}):
            raise Conflict('Отправка уже могла начаться. Сначала требуется сверка публикации','PUBLICATION_REVIEW_REQUIRED')
        if ident!=placement.account_id or replacement:
            video=await session.get(Video,output.video_id if replacement else post.video_id)
            await require_flow_approval(session,video,[ident],existing_post_id=post.id)
            distribution=await session.scalar(select(CreativeDistribution).where(CreativeDistribution.post_id==post.id).with_for_update())
            if not distribution:raise Conflict('Не найдена связь публикации с роликом','PUBLICATION_REVIEW_REQUIRED')
            distribution.account_id=ident;post.account_id=ident
            if replacement:
                previous_item=await session.get(FlowItem,placement.item_id)
                distribution.item_id=replacement.id;distribution.variant_id=replacement.variant_id
                post.video_id=output.video_id
                from app.services.autopilot_actions import final_caption
                post.caption=final_caption(flow,replacement,account.platform.value)
                replacement.stage='SCHEDULED'
                await session.flush()
                other=await session.scalar(select(CreativeDistribution.id).where(CreativeDistribution.item_id==previous_item.id).limit(1))
                if not other:
                    previous_item.stage='READY_TO_PUBLISH'
                    previous_item.data_json={k:v for k,v in previous_item.data_json.items() if k!='singlePublication'}
        chosen.data_json={**chosen.data_json,'singlePublication':{'accountId':str(ident),'scheduledAt':at.isoformat(),'caption':post.caption or ''}}
        if payload.paused is True:
            post.status=PostStatus.cancelled
            placement.metadata_json={**placement.metadata_json,'pausedByAutopilot':True}
        elif post.status==PostStatus.cancelled:
            if not placement.metadata_json.get('pausedByAutopilot'):
                raise Conflict('Отменённую публикацию нельзя возобновить этим действием','PUBLICATION_CANCELLED')
            video=await session.get(Video,post.video_id)
            await require_flow_approval(session,video,[ident],existing_post_id=post.id)
            post.status=PostStatus.scheduled
        post.scheduled_time=at
    placement.account_id=ident;placement.platform=account.platform.value;placement.scheduled_at=at
    if replacement:
        placement.item_id=replacement.id
        placement.metadata_json={**placement.metadata_json,'sourceKey':str(replacement.candidate_id or replacement.source_id or replacement.parent_id or replacement.id)}
    if payload.paused is not None:placement.status='PAUSED' if payload.paused else 'SCHEDULED' if placement.post_id else 'PLANNED'
    placement.version+=1;await session.flush();return placement
