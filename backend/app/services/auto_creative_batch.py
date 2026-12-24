"""Atomic selection changes and explicit human submission over existing jobs."""
from types import SimpleNamespace
from uuid import UUID
from datetime import UTC,timedelta
from zoneinfo import ZoneInfo,ZoneInfoNotFoundError
from sqlalchemy import select, func
from app.core.errors import Invalid, Conflict, NotFound
from app.db.models import StudioMediaJob, StudioProjectAsset, StudioOutput, CreativeVariant, Account,Post,Video, utcnow
from app.db.auto_creative_models import CreativeFlow, FlowItem, CreativeDistribution
from app.services import auto_creatives as service
from app.services.creative_banners import validate_plan_banner


async def selected_items(session, owner, flow_id, ids, stages):
    flow = await service.own_flow(session, owner, flow_id)
    await session.execute(select(CreativeFlow.id).where(CreativeFlow.id==flow.id).with_for_update())
    await session.refresh(flow)
    if flow.status!="ACTIVE":raise Invalid("Сначала запустите поток", "FLOW_NOT_ACTIVE")
    items=list(await session.scalars(select(FlowItem).where(FlowItem.creative_flow_id==flow.id,
        FlowItem.id.in_(ids)).order_by(FlowItem.id).with_for_update()))
    if len(items)!=len(ids):raise NotFound("Некоторые выбранные ролики не найдены")
    if any(i.kind!="VARIANT" or i.stage not in stages for i in items):
        raise Conflict("Дождитесь готовности выбранных роликов", "BATCH_ITEMS_BUSY")
    return flow,items


async def locked_jobs(session, owner, items):
    ids={i.analysis_job_id for i in items}
    jobs={j.id:j for j in await session.scalars(select(StudioMediaJob).where(
        StudioMediaJob.id.in_(ids)).order_by(StudioMediaJob.id).with_for_update())}
    if len(jobs)!=len(ids) or any(j.user_id!=owner or j.status!="ready" for j in jobs.values()):
        raise Invalid("Дождитесь завершения анализа", "CREATIVE_NOT_READY")
    for item in items:
        if jobs[item.analysis_job_id].project_id!=item.project_id:
            raise Invalid("План не связан с выбранным роликом", "INVALID_CREATIVE_PLAN")
    return jobs


def plan_for(job, item):
    plan=next((p for p in job.result_json.get("plans",[]) if p.get("variantId")==str(item.variant_id)),None)
    if not plan:raise Invalid("План монтажа не найден", "INVALID_CREATIVE_PLAN")
    return plan


async def apply_banner(session, owner, flow_id, payload, *, design=None):
    flow,items=await selected_items(session,owner,flow_id,payload.item_ids,
        {"REVIEW","NEEDS_ATTENTION","READY_TO_PUBLISH","CREATING"})
    if await session.scalar(select(CreativeDistribution.id).where(CreativeDistribution.item_id.in_(payload.item_ids)).limit(1)):
        raise Conflict("Один из роликов уже передан на публикацию", "ALREADY_DISTRIBUTED")
    jobs=await locked_jobs(session,owner,items)
    banner=payload.banner.model_dump(mode="json",by_alias=True,exclude_none=True) if payload.banner else None
    changes=[]
    for item in items:
        job=jobs[item.analysis_job_id];plan=plan_for(job,item)
        if not design and "bannerOverlay" in plan and plan["bannerOverlay"]==banner:continue
        if item.stage=="CREATING":raise Conflict("Дождитесь текущего превью", "BATCH_ITEMS_BUSY")
        await service.usable_source(session,flow,item)
        updated={**plan,"bannerOverlay":banner,"bannerMode":banner["mode"] if banner else "NO_BANNER",
            "bannerStart":banner["startSec"] if banner else 0,"version":int(plan.get("version",1))+1}
        if design:
            updated.update(captionStyle=design.caption_style,studioCaptionStyle=design.caption_style,
                subtitles=design.caption_style!='NONE' and design.localization.subtitles and not plan.get('sourceHasBakedCaptions',False),
                ctaText=design.cta,studioCta=design.cta,
                studioLocalization=design.localization.model_dump(mode='json',by_alias=True),flowPrepared=False)
            updated.pop('flowAudio',None)
        asset=await validate_plan_banner(session,owner,updated)
        changes.append((item,job,updated,asset))
    for item,job,plan,asset in changes:
        if asset and not await session.get(StudioProjectAsset,(item.project_id,asset.id)):
            position=await session.scalar(select(func.max(StudioProjectAsset.position)).where(StudioProjectAsset.project_id==item.project_id)) or 0
            session.add(StudioProjectAsset(project_id=item.project_id,asset_id=asset.id,position=position+1));await session.flush()
        for oid in [item.preview_output_id,item.output_id]:
            output=await session.get(StudioOutput,oid) if oid else None
            if output:output.approved=False
        job.result_json={**job.result_json,"plans":[plan if p.get("variantId")==str(item.variant_id) else p for p in job.result_json["plans"]]}
        variant=await session.get(CreativeVariant,item.variant_id)
        if not variant or variant.user_id!=owner:raise NotFound("Вариант не найден")
        variant.plan_json=plan;variant.status="planned";variant.preview_output_id=None;variant.output_id=None
        data={k:v for k,v in item.data_json.items() if k not in {"scheduleAfterRender","distributionSnapshot","singlePublication"}}
        if not data.get("bannerBasePreviewOutputId") and item.preview_output_id:
            data["bannerBasePreviewOutputId"]=item.preview_output_id
        item.data_json={**data,"plan":plan};item.stage="CREATING";item.approved_at=None
        item.preview_output_id=None;item.output_id=None;item.qa_json={};item.error_message=None
    await session.commit()
    return {"updated":len(changes),"itemIds":[str(i.id) for i in items],"status":"CREATING" if changes else "UNCHANGED"}


async def submit(session, owner, flow_id, payload):
    from app.api.routes.studio import approve_output
    flow,items=await selected_items(session,owner,flow_id,payload.item_ids,
        {"REVIEW","READY_TO_PUBLISH","FULL_RENDER","SCHEDULED"}|({'NEEDS_ATTENTION'} if payload.single_publication else set()))
    if payload.publish:
        from app.services.studio_channel_profile import require_publication_allowed
        await require_publication_allowed(session,flow)
    if not payload.content_confirmed or not service.REVIEW_CHECKS.issubset(set(payload.checks)):
        raise Invalid("Проверьте каждый выбранный ролик по списку", "CONTENT_REVIEW_REQUIRED")
    if set(payload.preview_output_ids)!={str(i.id) for i in items}:
        raise Invalid("Обновите список выбранных превью", "CREATIVE_PREVIEW_STALE")
    jobs=await locked_jobs(session,owner,items)
    single=None
    if payload.single_publication:
        if payload.publishing:raise Invalid('Выберите один способ планирования публикации','CONFLICTING_PUBLISHING_SETTINGS')
        if len(items)!=1 or not payload.publish:
            raise Invalid('Для разовой публикации выберите один ролик','SINGLE_ITEM_REQUIRED')
        single=await single_publication_request(session,owner,payload.single_publication,item_id=items[0].id)
        current=items[0].data_json.get('singlePublication')
        if items[0].stage in {'FULL_RENDER','SCHEDULED'} and any((current or {}).get(k)!=single.get(k) for k in ['accountId','scheduledAt','timezone','caption']):
            raise Conflict('Этот ролик уже отправлен. Дождитесь подготовки или измените публикацию в расписании','PUBLICATION_ALREADY_SUBMITTED')
    if payload.publishing and not single:
        cfg=service.config(flow);pub=cfg.publishing_settings.model_dump(mode="json",by_alias=True)
        pub.update(accountIds=[str(a) for a in payload.publishing.account_ids],savedViewId=str(payload.publishing.saved_view_id) if payload.publishing.saved_view_id else None)
        flow.settings_json={**flow.settings_json,"publishingSettings":pub,"accountGroupIds":payload.publishing.account_group_ids}
    accounts=await service.accounts_for(session,flow) if not single else [await session.get(Account,UUID(single['accountId']))]
    if payload.publish:
        service.validate_publishing(flow)
        if not accounts:raise Invalid("Выберите аккаунты для публикации", "NO_ACCOUNTS")
    snapshot={**service.config(flow).publishing_settings.model_dump(mode="json",by_alias=True),
        "accountIds":[str(a.id) for a in accounts],"savedViewId":None}
    if single:
        snapshot.update(accountIds=[single['accountId']],savedViewId=None,randomizeMinutes=0,distribution='copy',
            caption=single['caption'],hashtags=[],timezone=single['timezone'])
    for item in items:
        if item.preview_output_id!=payload.preview_output_ids[str(item.id)]:
            raise Conflict("Превью изменилось. Проверьте его заново", "CREATIVE_PREVIEW_STALE")
        if item.qa_json.get("errors") or item.qa_json.get("status")=="FAILED":
            raise Invalid("Один из роликов не прошёл проверку", "QA_FAILED")
        if item.qa_json.get("status") not in {"WARNINGS","PASSED"} or (item.stage=="REVIEW" and item.qa_json.get("outputId")!=item.preview_output_id):
            raise Invalid("Дождитесь проверки выбранных превью", "QA_NOT_READY")
        await service.usable_source(session,flow,item)
        plan=plan_for(jobs[item.analysis_job_id],item)
        await validate_plan_banner(session,owner,plan)
        preview=await session.get(StudioOutput,item.preview_output_id)
        if (not preview or preview.status.value!="ready" or service.render_identity(plan)!=service.render_identity((preview.metadata_json or {}).get("creative",{}))):
            raise Conflict("Проверьте новое превью перед отправкой", "CREATIVE_PREVIEW_STALE")
        if item.stage=='NEEDS_ATTENTION' and (not item.output_id or item.qa_json.get('outputId')!=item.output_id):
            raise Invalid('Дождитесь готового файла и проверки ролика','OUTPUT_NOT_READY')
        if item.stage in {"FULL_RENDER","SCHEDULED","READY_TO_PUBLISH","NEEDS_ATTENTION"}:
            await service.check_review_identity(session,item)
    await session.flush()
    atomic=service.AtomicSession(session);rendering=scheduled=0
    for item in items:
        plan=plan_for(jobs[item.analysis_job_id],item)
        if item.stage=="SCHEDULED":continue
        if item.stage=="FULL_RENDER":
            # A repeated request must not change the accounts of an accepted job.
            continue
        if single and item.stage=='NEEDS_ATTENTION':item.stage='READY_TO_PUBLISH'
        if item.stage=="REVIEW":
            await approve_output(item.preview_output_id,SimpleNamespace(id=owner),atomic)
            item.qa_json={**item.qa_json,"reviewChecks":sorted(set(payload.checks)),"reviewHash":service.render_identity(plan)}
            item.approved_at=utcnow();item.stage="FULL_RENDER";rendering+=1
        if payload.publish:
            item.data_json={**item.data_json,"scheduleAfterRender":True,"distributionSnapshot":snapshot}
            if single:item.data_json={**item.data_json,'singlePublication':single}
            else:item.data_json={k:v for k,v in item.data_json.items() if k!='singlePublication'}
            if item.stage=="READY_TO_PUBLISH":
                await session.flush()
                result=await service.publish_item(atomic,flow,item);scheduled+=result["created"]
    await session.commit()
    return {"accepted":len(items),"rendering":rendering,"scheduled":scheduled,"status":"ACCEPTED"}


async def single_publication_request(session,owner,payload,*,item_id=None):
    from app.api.routes.posts import _require_enabled_publisher
    from app.core.config import settings
    account=await session.get(Account,payload.account_id)
    if not account or account.user_id!=owner:raise NotFound('Аккаунт не найден')
    if account.status.value not in {'active','warming_up'}:
        raise Invalid('Выбранный аккаунт сейчас недоступен для публикации','ACCOUNT_NOT_READY')
    if account.platform.value not in {'tiktok','instagram'}:raise Invalid('Выберите аккаунт TikTok или Instagram','PLATFORM_NOT_SUPPORTED')
    _require_enabled_publisher([account])
    if payload.scheduled_local.tzinfo is not None:
        raise Invalid('Укажите местные дату и время без смещения','INVALID_LOCAL_TIME')
    try:zone=ZoneInfo(payload.timezone)
    except (ZoneInfoNotFoundError,ValueError):raise Invalid('Выберите корректный часовой пояс','INVALID_TIMEZONE') from None
    local=payload.scheduled_local.replace(tzinfo=zone);moment=local.astimezone(UTC)
    if moment.astimezone(zone).replace(tzinfo=None)!=payload.scheduled_local:
        raise Invalid('Такого местного времени нет из-за перевода часов. Выберите другое время','INVALID_LOCAL_TIME')
    alternate=payload.scheduled_local.replace(tzinfo=zone,fold=1)
    if alternate.utcoffset()!=local.utcoffset() and alternate.astimezone(UTC).astimezone(zone).replace(tzinfo=None)==payload.scheduled_local:
        raise Invalid('Это время повторяется при переводе часов. Выберите другое время','AMBIGUOUS_LOCAL_TIME')
    if moment<utcnow()+timedelta(minutes=2):
        raise Invalid('Выберите время хотя бы на две минуты позже текущего','PUBLICATION_TIME_PASSED')
    gap=timedelta(minutes=settings.posts_min_gap_minutes)
    own=select(CreativeDistribution.post_id).where(CreativeDistribution.item_id==item_id) if item_id else select(CreativeDistribution.post_id).where(CreativeDistribution.id.is_(None))
    collision=await session.scalar(select(Post.id).where(Post.account_id==account.id,
        Post.status.in_(['scheduled','publishing']),Post.scheduled_time>moment-gap,Post.scheduled_time<moment+gap,
        Post.id.not_in(own)).limit(1))
    if collision:raise Invalid('Рядом с этим временем уже есть публикация. Выберите другое время','PUBLICATION_TIME_CONFLICT')
    return {'accountId':str(account.id),'accountName':account.display_name or account.login,'platform':account.platform.value,
        'scheduledAt':moment.isoformat(),'timezone':payload.timezone,'caption':payload.caption}


async def publish_single(session,flow,item,output):
    """One exact slot through the existing Scheduler; never invent a new time."""
    from uuid import UUID
    from datetime import datetime
    from app.api.routes.posts import plan_schedule
    from app.schemas.posts import PlanIn
    from app.core.config import settings
    request=item.data_json['singlePublication'];account=await session.get(Account,UUID(request['accountId']))
    if not account or account.user_id!=flow.user_id:raise NotFound('Аккаунт не найден')
    if account.status.value not in {'active','warming_up'}:raise Invalid('Выбранный аккаунт сейчас недоступен для публикации','ACCOUNT_NOT_READY')
    await session.execute(select(Account.id).where(Account.id==account.id).with_for_update())
    prior=await session.scalar(select(CreativeDistribution).where(CreativeDistribution.item_id==item.id,CreativeDistribution.account_id==account.id))
    if prior:return {'created':0}
    moment=datetime.fromisoformat(request['scheduledAt'])
    if moment<=utcnow():raise Invalid('Выбранное время прошло во время подготовки файла. Выберите новое время','PUBLICATION_TIME_PASSED')
    duplicate=await session.scalar(select(Post.id).where(Post.video_id==output.video_id,Post.account_id==account.id).limit(1))
    if duplicate:raise Conflict('Этот ролик уже есть в расписании выбранного аккаунта','ALREADY_DISTRIBUTED')
    args=PlanIn(account_ids=[str(account.id)],video_ids=[output.video_id],start_at=moment,mode='interval',
        every_hours=24,randomize_minutes=0,avoid_existing=True,existing_gap_minutes=settings.posts_min_gap_minutes,
        caption=request['caption'],hashtags=[],dry_run=True)
    proposal=await plan_schedule(args,SimpleNamespace(id=flow.user_id),service.AtomicSession(session))
    if len(proposal.get('items',[]))!=1 or service.utc(datetime.fromisoformat(proposal['items'][0]['scheduledTime']))!=moment:
        raise Invalid('Выбранное время занято или недоступно по правилам аккаунта. Выберите другое время','PUBLICATION_TIME_CONFLICT')
    result=await plan_schedule(args.model_copy(update={'dry_run':False}),SimpleNamespace(id=flow.user_id),service.AtomicSession(session))
    post=await session.scalar(select(Post).where(Post.batch_id==UUID(result['batchId']),Post.account_id==account.id))
    if not post or service.utc(post.scheduled_time)!=moment:
        raise Invalid('Не удалось сохранить выбранное время публикации','PUBLICATION_TIME_CONFLICT')
    session.add(CreativeDistribution(creative_flow_id=flow.id,item_id=item.id,variant_id=item.variant_id,account_id=account.id,post_id=post.id))
    video=await session.get(Video,output.video_id)
    video.structure_json={**(video.structure_json or {}),'creativeFlowId':str(flow.id),'variantId':str(item.variant_id),
        'studioProjectId':str(item.project_id),'referenceId':str(item.candidate_id) if item.candidate_id else None}
    item.stage='SCHEDULED';item.error_message=None;await session.commit()
    return {'created':1}
