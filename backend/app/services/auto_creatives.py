"""One user workflow over the existing mining, editing and scheduling engines.

Network/render operations remain durable engine jobs. Candidate downloads need
separate rights evidence. Unverified semantic QA always needs a person.
"""
import asyncio
import hashlib
import json
import math
import re
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo
from urllib.parse import urlsplit

from sqlalchemy import case, func, select
from app.core.config import settings
from app.services.ai_policy import job_context
from app.core.errors import Invalid, Conflict, NotFound
from app.db.base import SessionMaker
from app.db.models import (
    Account, AccountSavedView, AccountExperiment, AccountExperimentMember, CreativeCandidate, CreativeDNA, CreativeVariant,
    MediaAsset, ImportJob, StudioAssetType, StudioAssetStatus, Post, PostMetricSnapshot, PostStatus, StudioOutput,
    StudioProject, StudioProjectAsset, StudioMediaJob, User, Video, utcnow,
)
from app.db.auto_creative_models import CreativeFlow, FlowSource, FlowItem, CreativeFlowJob, CreativeDistribution, DownloadSourceJob
from app.schemas.auto_creatives import FlowInput
from app.services import creative_mining, ffmpeg as ff
from app.services.storage import storage
from app.services.tasks import enqueue, task, выполняется

USABLE = {"OWNED", "LICENSED", "PARTNER_CONTENT", "STOCK", "PAID_UGC", "AI_GENERATED", "USER_CONFIRMED", "CREATIVE_COMMONS_VERIFIED"}
STAGES = ["IDEAS", "SELECTED", "CREATING", "REVIEW", "SCHEDULED", "PUBLISHED", "WINNERS"]
REVIEW_CHECKS = {"hook_truthful", "payoff_present", "captions_safe", "banner_clear", "no_watermark", "claims_allowed", "language_correct"}

def render_identity(plan):
    fields=("assetId","version","segments","duration","hookText","ctaText","captionStyle","subtitles",
        "subtitleSegments","bannerMode","bannerStart","flowAudio","fitMode","cropX","autoReframe")
    values={k:plan.get(k) for k in fields}
    for key in ('audioPlan','contentType','editingStrategy','designProfile','sourceWords','autopilotVersion'):
        if key in plan:values[key]=plan[key]
    if 'studioEditorSettings' in plan:values['studioEditorSettings']=plan['studioEditorSettings']
    if "bannerOverlay" in plan:values["bannerOverlay"]=plan["bannerOverlay"]
    return hashlib.sha256(json.dumps(values,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


async def check_review_identity(session,item,output=None):
    job=await session.get(StudioMediaJob,item.analysis_job_id)
    plan=next((p for p in (job.result_json or {}).get("plans",[]) if p.get("variantId")==str(item.variant_id)),None) if job else None
    expected=item.qa_json.get("reviewHash")
    if (not plan or not expected or render_identity(plan)!=expected
            or output and render_identity((output.metadata_json or {}).get("creative",{}))!=expected):
        raise Invalid("Монтаж изменился после одобрения. Создайте новое превью и проверьте его","APPROVAL_STALE")
    from app.services.creative_banners import validate_plan_banner
    flow=await session.get(CreativeFlow,item.creative_flow_id)
    await validate_plan_banner(session,flow.user_id,plan)


def utc(value):
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def config(flow):
    # Versioned product metadata is not an alternative editing/publishing config.
    data={k:v for k,v in flow.settings_json.items() if k!='autopilot'}
    return FlowInput(name=flow.name, **data)


async def own_flow(session, owner, flow_id):
    row = await session.get(CreativeFlow, flow_id)
    if row is None or row.user_id != owner:
        raise NotFound("Автопоток не найден")
    return row


async def own_item(session, owner, item_id):
    item = await session.get(FlowItem, item_id)
    if item is None:
        raise NotFound("Карточка не найдена")
    return item, await own_flow(session, owner, item.creative_flow_id)


async def accounts_for(session, flow):
    cfg = config(flow)
    pub = cfg.publishing_settings
    owned = list(await session.scalars(select(Account).where(Account.user_id == flow.user_id)))
    explicit = set(pub.account_ids)
    if explicit - {a.id for a in owned}:
        raise Invalid("Один из выбранных аккаунтов недоступен", "ACCOUNT_NOT_FOUND")
    view = await session.get(AccountSavedView, pub.saved_view_id) if pub.saved_view_id else None
    if pub.saved_view_id and (view is None or view.user_id != flow.user_id):
        raise NotFound("Подборка аккаунтов не найдена")
    filters = view.filters_json if view else {}
    # Resolve supported saved filters on the server. Unknown filters never
    # silently broaden a saved view to all accounts.
    classification_fields={"geoCountry","theme","campaign","networkType","language","monetization","accountSource","operator"}
    supported = {"q", "platform", "status", "group", "groupTag", "deviceIds", "publishVia",
        "tags","experiment","proxy","deviceType","deviceProvider","deviceModel"} | classification_fields
    if filters and set(k for k, v in filters.items() if v and v != "all") - supported:
        raise Invalid("Эта подборка содержит дополнительные фильтры. Выберите аккаунты явно", "SAVED_VIEW_FILTER_UNSUPPORTED")
    experiment_ids=set()
    if filters.get("experiment"):
        experiment_ids=set(await session.scalars(select(AccountExperimentMember.account_id).join(AccountExperiment).where(
            AccountExperiment.user_id==flow.user_id,AccountExperiment.name==filters["experiment"])))
    device_models={}
    if filters.get("deviceModel"):
        from app.db.onboarding_models import OnboardingDevice
        device_models={d.provider_ref:d.device_model for d in await session.scalars(select(OnboardingDevice).where(OnboardingDevice.user_id==flow.user_id))}
    def match(a):
        c=a.classification_json or {}
        for key, val in filters.items():
            if not val or val == "all":
                continue
            wanted=val.casefold()
            if key == "q" and val.casefold() not in (a.login+" "+(a.display_name or "")).casefold(): return False
            if key == "platform" and a.platform.value.casefold() != wanted: return False
            if key == "status" and a.status.value.casefold() != wanted: return False
            if key in {"group", "groupTag"} and (a.group_tag or "").casefold() != wanted: return False
            if key == "publishVia" and a.publish_via.value.casefold() != wanted: return False
            if key == "deviceIds" and (a.vmos_pad_code or c.get("deviceId")) not in val.split(","): return False
            if key in classification_fields and str(c.get(key,"")).casefold()!=wanted:return False
            if key=="tags" and wanted not in [str(t).casefold() for t in c.get("tags",[])]:return False
            if key=="experiment" and a.id not in experiment_ids:return False
            if key=="deviceProvider" and ("VMOS" if a.vmos_pad_code else c.get("deviceProvider","")).casefold()!=wanted:return False
            if key=="deviceType":
                actual="Cloud" if a.vmos_pad_code else c.get("deviceType") or ("Browser" if a.publish_via.value=="browser" else "")
                if actual.casefold()!=wanted and not (a.vmos_pad_code and wanted=="vmos"):return False
            if key=="deviceModel" and (device_models.get(a.vmos_pad_code) or c.get("deviceModel","")).casefold()!=wanted:return False
            if key=="proxy":
                try:host=urlsplit(a.proxy if "://" in (a.proxy or "") else "http://"+(a.proxy or "")).hostname or ""
                except ValueError:host=""
                if host.casefold()!=wanted:return False
        return True
    selected = [a for a in owned if (
        a.id in explicit or a.group_tag in cfg.account_group_ids or view and match(a)
    ) and a.platform.value in cfg.platforms]
    if getattr(flow,'id',None):
        from app.services.studio_channel_profile import flow_project
        from app.services.studio_workflow_contract import read_workflow
        project=await flow_project(session,flow)
        if project:
            workflow=read_workflow(project,flow)
            if workflow.channel_profile:
                targets=set(workflow.publishing_settings.account_ids)
                selected=[a for a in selected if a.id in targets]
    return sorted(selected, key=lambda a: str(a.id))


async def validate_start(session, flow):
    cfg = config(flow)
    if cfg.execution_mode=='AUTO':await validate_auto_settings(session,flow)
    if cfg.execution_mode!='AUTO' and cfg.approval_mode != "ALL":
        raise Invalid("Сначала необходимо проверить поток с ручным подтверждением. Автоматическая публикация ещё не разрешена", "ASSISTED_REQUIRED")
    # Discovery and editing do not require a publication destination.
    # Keep ownership checks for any saved selections; readiness/publisher
    # checks belong to publish_item and the common scheduler.
    await accounts_for(session, flow)
    if cfg.discovery_settings.automatic and "youtube" in cfg.discovery_settings.sources:
        from app.core.config import settings
        if not settings.creative_mining_enabled or not settings.youtube_api_key:
            raise Invalid("Для поиска на YouTube нужен настроенный API-ключ", "YOUTUBE_NOT_CONFIGURED")
        if not cfg.topic_description.strip() and not any(k.strip() for k in cfg.discovery_settings.keywords):
            raise Invalid("Укажите ключевые слова поиска", "KEYWORDS_REQUIRED")


async def validate_auto_settings(session,flow):
    from app.core.config import settings
    cfg=config(flow)
    if not settings.auto_creatives_auto_enabled:
        raise Invalid('Автоматическая публикация пока выключена. Сначала проверьте поток с подтверждением','ASSISTED_REQUIRED')
    if not cfg.search_brief or not cfg.campaign_id or not cfg.account_group_ids:
        raise Invalid('Для автоматической публикации нужны описание поиска, кампания и группа аккаунтов','AUTO_SETTINGS_REQUIRED')
    proved=await session.scalar(select(CreativeDistribution.id).join(Post,Post.id==CreativeDistribution.post_id)
        .join(FlowItem,FlowItem.id==CreativeDistribution.item_id).where(CreativeDistribution.creative_flow_id==flow.id,
            Post.status==PostStatus.published,FlowItem.approved_at.is_not(None)).limit(1))
    if not proved:raise Invalid('Сначала завершите публикацию в этом потоке с ручным подтверждением','ASSISTED_REQUIRED')


def validate_generation(flow):
    """Editing requirements must not block an independent idea search."""
    cfg=config(flow)
    if cfg.search_brief and not cfg.generation_settings.semantic_analysis:
        raise Invalid('Для автопотока требуется анализ кадров и речи','SEMANTIC_ANALYSIS_REQUIRED')
    locale=cfg.localization_settings
    if locale.source_language!="auto" and locale.source_language!=locale.target_language and not locale.translate:
        raise Invalid("Для другого целевого языка включите перевод","TRANSLATION_REQUIRED")


def validate_publishing(flow):
    """Offer/distribution settings are required when scheduling, not previewing."""
    cfg=config(flow)
    if cfg.vertical.casefold() in {"gambling", "casino", "гемблинг"}:
        if not cfg.allowed_geos or not cfg.responsible_text or set(cfg.geo) - set(cfg.allowed_geos):
            raise Invalid("Укажите разрешённые GEO и текст ответственной игры", "OFFER_RULES_REQUIRED")


async def queue_job(session, flow, stage, *, item=None, key=None):
    from app.services.legacy_resource_guard import require_controlled
    require_controlled(flow,stage)
    await session.execute(select(CreativeFlow.id).where(CreativeFlow.id == flow.id).with_for_update())
    key = key or f"{stage}:{item.id if item else flow.id}:{uuid.uuid4()}"
    old = await session.scalar(select(CreativeFlowJob).where(
        CreativeFlowJob.creative_flow_id == flow.id, CreativeFlowJob.key == key))
    if old:
        return old
    running = await session.scalar(select(CreativeFlowJob).where(
        CreativeFlowJob.creative_flow_id == flow.id, CreativeFlowJob.stage == stage,
        CreativeFlowJob.entity_id == (item.id if item else None),
        CreativeFlowJob.status.in_(["QUEUED", "RUNNING"])))
    if running:
        return running
    row = CreativeFlowJob(creative_flow_id=flow.id, entity_id=item.id if item else None, key=key, stage=stage)
    from app.services.production_operations import enabled
    if enabled():
        from app.services.autopilot_config import state
        from app.services.ai_policy import identifier
        row.operation_id=identifier(state(flow).get('productionOperationId'))
    session.add(row)
    await session.flush()
    return row


async def attach_idea(session, flow, candidate):
    if candidate.user_id != flow.user_id:
        raise NotFound("Идея не найдена")
    key = "reference:"+str(candidate.id)
    item = await session.scalar(select(FlowItem).where(FlowItem.creative_flow_id == flow.id, FlowItem.dedup_key == key))
    if item is None:
        item = FlowItem(creative_flow_id=flow.id, dedup_key=key, candidate_id=candidate.id, title=candidate.title or "Идея", data_json={})
        session.add(item)
        await session.flush()
    return item


async def discover(session, flow):
    from app.services.auto_creative_search import discover as search
    return await search(session, flow)


async def reference_only_asset(session,asset):
    if (asset.metadata_json or {}).get("usageType") in {"REFERENCE_ONLY","UNKNOWN"}:return True
    provenance=list(await session.scalars(select(ImportJob).where(ImportJob.media_asset_id==asset.id)))
    return any((j.source_metadata_json or {}).get("usageType","REFERENCE_ONLY") in {"REFERENCE_ONLY","UNKNOWN"}
        for j in provenance if (j.source_metadata_json or {}).get("referenceId"))


async def usable_source(session, flow, item=None):
    gate=None
    if item and getattr(item,'candidate_id',None):
        from app.services.auto_creative_search import require_gate
        gate=await require_gate(session,flow,item)
    rows = list(await session.scalars(select(FlowSource).where(FlowSource.creative_flow_id == flow.id)))
    cfg = config(flow)
    if item and item.source_id:
        rows = [s for s in rows if s.id == item.source_id]
    if gate:rows=[s for s in rows if s.asset_id==gate.asset_id and s.candidate_id==item.candidate_id]
    available=[]
    target_words=set(re.findall(r"\w{3,}",(cfg.theme+" "+cfg.vertical+" "+(item.title if item and hasattr(item,"title") else "")).casefold()))
    for row in rows:
        if row.rights_status=='BLOCKED':continue
        from app.services.autopilot_config import is_autopilot,configuration,selected_files_only
        if is_autopilot(flow) and selected_files_only(flow) and row.asset_id not in configuration(flow).strategy.source_asset_ids:continue
        if is_autopilot(flow) and row.metadata_json.get('autopilotSelectedAsset'):
            strategy=configuration(flow).strategy
            if not strategy.source_rights_confirmed or row.asset_id not in strategy.source_asset_ids:continue
        asset = await session.get(MediaAsset, row.asset_id)
        # A downloaded reference remains a reference even if a client labels it owned.
        meta = asset.metadata_json or {} if asset else {}
        reference_only=await reference_only_asset(session,asset) if asset else True
        direct = row.origin == "DISCOVERED_VIDEO"
        verified_direct = False;verified_reuse=False
        if direct:
            from app.services.auto_creative_sources import rights, DIRECT_RIGHTS
            candidate = await session.get(CreativeCandidate, row.candidate_id) if row.candidate_id else None
            if candidate:
                from app.services.studio_channel_profile import require_source_consent
                await require_source_consent(session,candidate)
            verified_direct = bool(candidate and candidate.user_id == flow.user_id
                and (not item or not getattr(item, "candidate_id", None) or item.candidate_id == candidate.id)
                and row.usage_mode == "DIRECT_SOURCE" and row.rights_status in DIRECT_RIGHTS
                and rights(candidate) in DIRECT_RIGHTS and row.rights_confirmed_by == flow.user_id
                and row.rights_confirmed_at and row.metadata_json.get("candidateId") == str(candidate.id))
        if (reference_only and not direct and is_autopilot(flow) and row.metadata_json.get('autopilotSelectedAsset')
                and asset and asset.user_id==flow.user_id):
            # Selection validation already accepts previously permitted direct
            # imports. Retain that SAME provenance when executing the new flow;
            # a generic USER_PROVIDED row must not erase the import's rights.
            from app.services.studio_workflow import confirmed_provenance
            prior=await confirmed_provenance(session,flow.user_id,asset.id)
            if prior:
                original=await session.get(CreativeCandidate,prior.candidate_id)
                from app.services.studio_channel_profile import require_source_consent
                await require_source_consent(session,original)
                verified_reuse=bool(prior.metadata_json.get('checksum')
                    and prior.metadata_json['checksum']==meta.get('videoGateChecksum'))
                if verified_reuse:
                    credit=((original.metadata_json or {}).get('openLicenseProof') or {}).get('attribution','')
                    row.metadata_json={**row.metadata_json,'sourceAttribution':credit,'reusedProvenanceId':str(prior.id)}
        policy = set(cfg.source_policy) | {"USER_CONFIRMED", "CREATIVE_COMMONS_VERIFIED"}
        if (row.rights_confirmed and row.usage_type in USABLE & policy
                and asset and asset.user_id == flow.user_id and str(asset.type.value) == "video"
                and asset.status.value == "ready" and (asset.duration_ms or 0) >= cfg.generation_settings.min_seconds*1000
                and (verified_direct or verified_reuse or meta.get("usageType") not in {"REFERENCE_ONLY", "UNKNOWN"})):
            if verified_direct or verified_reuse or (not direct and not reference_only):
                source_words=set(re.findall(r"\w{3,}",(asset.filename+" "+" ".join(asset.tags_json or [])).casefold()))
                available.append((len(source_words & target_words),asset.duration_ms,str(row.id),row,asset))
    if available:
        chosen=max(available,key=lambda row:row[:3])
        asset=chosen[4]
        if (asset.metadata_json or {}).get('quarantine'):
            from app.services.auto_creative_sources import validate_file,promote_checked_asset
            _,checksum,_=await validate_file(asset,cfg.generation_settings.min_seconds)
            promote_checked_asset(asset,flow,gate,checksum)
            await session.flush()
        return chosen[3],chosen[4]
    raise Invalid("Загрузите или выберите свой разрешённый исходник достаточной длительности", "NO_USABLE_SOURCE")


async def plan_item(session, flow, item):
    from app.api.routes import studio
    from app.schemas.studio import StudioProjectCreate, CreativeRequest
    cfg = config(flow)
    from app.services.autopilot_config import is_autopilot
    validate_generation(flow)
    from app.services.auto_creative_search import require_gate
    await require_gate(session,flow,item)
    src, asset = await usable_source(session, flow, item)
    user = SimpleNamespace(id=flow.user_id)
    if item.analysis_job_id:
        return
    if not item.project_id:
        item.project_id=await session.scalar(select(StudioProject.id).where(StudioProject.user_id==flow.user_id,
            StudioProject.settings_json['creativeFlowId'].as_string()==str(flow.id),
            StudioProject.settings_json['workflowVersion'].as_integer().is_not(None)).limit(1))
    if not item.project_id:
        banner=cfg.banner_settings
        asset_ids=[str(asset.id)];overlays=[]
        if banner.get("assetId"):
            image=await session.get(MediaAsset,uuid.UUID(banner["assetId"]))
            if (not image or image.user_id!=flow.user_id or image.type.value not in {"image","banner","logo"}
                    or image.status.value!="ready" or banner.get("rightsConfirmed") is not True):
                raise Invalid("Выберите разрешённый баннер и подтвердите права","INVALID_BANNER")
            asset_ids.append(str(image.id))
            overlays=[{"type":"image","assetId":str(image.id),"zone":"bottom-center","sizePct":60,
                "startSec":4,"endSec":cfg.generation_settings.max_seconds,"safeZone":True}]
        project = await studio.create_project(StudioProjectCreate(
            name=f"{flow.name} · {item.title}"[:200], asset_ids=asset_ids,
            settings_json={"creativeFlowId": str(flow.id), "creativeVariationEnabled": True,
                "discoveredSourceId": str(src.id) if src.origin == "DISCOVERED_VIDEO" else None,
                "overlays":overlays,
                "sourceLanguage":cfg.localization_settings.source_language,
                "publishing": {"captionTemplate": cfg.responsible_text if cfg.vertical.casefold() in {"gambling","casino"} else "",'minDurationSec':cfg.generation_settings.min_seconds},
                "output": {"width":1080, "height":1920}}), user, session)
        item.project_id = uuid.UUID(project.id)
        item.source_id = src.id
        await session.commit()
    strategies=["REACTION_FIRST","QUESTION_HOOK","RESULT_FIRST","STORY","FAST_CUT"]
    preferred=cfg.generation_settings.preset
    if preferred in strategies:
        index=strategies.index(preferred);strategies=strategies[index:]+strategies[:index]
    workflow_project=await session.get(StudioProject,item.project_id)
    workflow=(workflow_project.settings_json or {}).get('workflow',{})
    strategies=list(workflow.get('variantSettings',{}).get('strategies',strategies))
    if preferred in strategies:
        position=strategies.index(preferred);strategies=strategies[position:]+strategies[:position]
    if not await session.get(StudioProjectAsset,(item.project_id,asset.id)):
        session.add(StudioProjectAsset(project_id=item.project_id,asset_id=asset.id,position=0))
    design_banner=workflow.get('designSettings',{}).get('banner')
    if design_banner and not await session.get(StudioProjectAsset,(item.project_id,uuid.UUID(design_banner['assetId']))):
        session.add(StudioProjectAsset(project_id=item.project_id,asset_id=uuid.UUID(design_banner['assetId']),position=100))
    await session.flush()
    variant_count=min(8,max(4,cfg.generation_settings.variants)) if item.data_json.get('mutation') else cfg.generation_settings.variants
    if is_autopilot(flow) and not item.data_json.get('mutation'):
        from app.services.autopilot_optimization import require_deficit,profile
        buffer=await require_deficit(session,flow)
        variant_count=min(variant_count,profile(flow)['variants_per_source'],buffer['missingCount'])
    job = await studio.start_creative(str(item.project_id), CreativeRequest(
        assetId=str(asset.id), reference_id=str(item.candidate_id) if item.candidate_id and src.origin != "DISCOVERED_VIDEO" and not workflow and not is_autopilot(flow) else None,
        count=variant_count, min_seconds=cfg.generation_settings.min_seconds,
        max_seconds=cfg.generation_settings.max_seconds, platform=cfg.platforms[0], language=cfg.language,
        caption_style=cfg.generation_settings.caption_style, variation_mode=workflow.get('variantSettings',{}).get('variationMode','MAX_DIVERSITY'),
        strategies=strategies,
        similarity_threshold=workflow.get('variantSettings',{}).get('similarityThreshold',75),
        planning_revision=(item.data_json or {}).get("revision",0),
        semantic_analysis=True if workflow else cfg.generation_settings.semantic_analysis
    ), user, session, idempotency_key="flow-plan:"+str(item.id)+
        (":revision:"+str(item.data_json['revision']) if item.data_json.get('revision') else ""))
    item.analysis_job_id = uuid.UUID(job.id)
    from app.services.production_operations import enabled as resource_control
    if resource_control():
        from app.services.autopilot_config import state
        analysis=await session.get(StudioMediaJob,item.analysis_job_id)
        analysis.payload_json={**analysis.payload_json,'productionOperationId':state(flow).get('productionOperationId')}
    if item.data_json.get('mutation'):
        analysis=await session.get(StudioMediaJob,item.analysis_job_id)
        analysis.payload_json={**analysis.payload_json,'aiBudgetBucket':'winner_mutation'}
    item.stage = "CREATING"
    item.error_message = None
    await session.commit()


async def qa_output(session, flow, item, output):
    from app.services.autopilot_config import is_autopilot
    if is_autopilot(flow) and not item.data_json.get('autopilotLegacy'):
        from app.services.autopilot_qa import check
        return await check(session,flow,item,output)
    errors, warnings = [], []
    try:
        await usable_source(session, flow, item)
    except Invalid as exc:
        errors.append(exc.detail)
    job = await session.get(StudioMediaJob, item.analysis_job_id)
    plans = (job.result_json or {}).get("plans",[]) if job else []
    plan = next((p for p in plans if p.get("variantId") == str(item.variant_id)), None)
    if job and (job.payload_json or {}).get("semanticAnalysis") and (not plan or (plan.get("semanticAnalysis") or {}).get("status")!="COMPLETED"):
        errors.append("Обязательный смысловой ИИ-анализ не выполнен")
    if plan is None:
        errors.append("План монтажа не найден")
    else:
        from app.services.creative_diversity import assert_renderable
        from app.services.creative_factory import validate_plan
        source = await session.get(FlowSource, item.source_id)
        asset = await session.get(MediaAsset, source.asset_id) if source else None
        try:
            assert_renderable(plan, plans, 75)
            validate_plan(plan, (asset.duration_ms or 0)/1000, config(flow).generation_settings.min_seconds)
        except (ValueError, AttributeError, TypeError):
            errors.append("Структура или разнообразие вариантов не прошли проверку")
        text = " ".join([plan.get("hookText",""), plan.get("ctaText",""), plan.get("text","")]).casefold()
        if any(claim.casefold() in text for claim in config(flow).forbidden_claims if claim.strip()):
            errors.append("Есть запрещённая формулировка")
    try:
        path = storage.path(output.output_path)
        media = await ff.probe(path)
        expected = (360,640) if output.kind == "preview" else (1080,1920)
        if not media.has_video or (media.width,media.height) != expected:
            errors.append("Неправильный формат или разрешение")
        if not media.has_audio: errors.append("В ролике нет звука")
        report = await ff.run([ff.ffmpeg_bin(),"-v","info","-xerror","-err_detect","explode","-i",str(path),
            "-vf","blackdetect=d=0.4:pix_th=0.10","-af","silencedetect=n=-50dB:d=0.5","-f","null","-"],timeout=180,what="проверка ролика")
        if re.search(r"black_duration:\s*(?:[1-9]|\d+\.\d)", report):
            errors.append("Обнаружены чёрные кадры")
        if max([0,*[float(n) for n in re.findall(r"silence_duration:\s*([\d.]+)",report)]])>=media.duration-.5:
            errors.append("Звуковая дорожка содержит только тишину")
    except Exception:
        errors.append("Файл не удалось полностью проверить")
    loc = config(flow).localization_settings
    localization=(plan or {}).get("localization") or {}
    if loc.translate and not localization.get("translated"):
        errors.append("Перевод не завершён")
    if loc.voiceover and not localization.get("voiceSynced"):
        errors.append("Озвучка не синхронизирована")
    report=None
    if config(flow).execution_mode=='AUTO' and not errors:
        try:
            from app.services.creative_output_qa import analyze_output
            report=await analyze_output(session,flow,item,output,plan,job)
            if report['decision']=='REJECT':errors.extend(report['reasons'])
            elif report['decision']!='PASS':warnings.extend(report['reasons'])
        except Exception:
            warnings.append('Проверка готового видео не завершена. Требуется подтверждение оператором')
    else:
        warnings.append("Проверьте соответствие hook, развязку, субтитры, баннер и отсутствие чужого watermark")
    return {"status":"FAILED" if errors else "WARNINGS" if warnings else "PASSED","errors":errors,"warnings":warnings,
            'videoAnalysis':report,
            "checkedAt":utcnow().isoformat(),"outputId":output.id,
            "requiredChecks":sorted(REVIEW_CHECKS)}


async def prepare_variant(session,flow,item):
    """Persist adaptation before preview so approved preview and final match."""
    from app.services.creative_localization import translate_plan,dub_plan
    cfg=config(flow);loc=cfg.localization_settings
    job=await session.get(StudioMediaJob,item.analysis_job_id)
    plans=[dict(p) for p in job.result_json["plans"]]
    plan=next(p for p in plans if p["variantId"]==str(item.variant_id))
    if plan.get("flowPrepared"):return
    if plan.get('audioRepair'):
        from app.services.autopilot_audio_repair import verify
        await verify(session,flow,item,job,plan)
    project=await session.get(StudioProject,item.project_id)
    design=(project.settings_json or {}).get('workflow',{}).get('designSettings',{}) if project else {}
    if plan.get('autopilotVersion')==2:
        design={};profile=plan.get('designProfile') or {}
        from app.schemas.auto_creatives import Localization
        loc=Localization.model_validate(profile.get('localization') or {'sourceLanguage':'auto','targetLanguage':cfg.language})
        loc=loc.model_copy(update={'subtitles':profile.get('captionStyle','NONE')!='NONE'})
        music_id=profile.get('musicAssetId')
        audio=dict(plan.get('flowAudio') or {})
        for key in ('musicAssetId','musicVolume','voiceoverEnabled','voiceoverAssetId','originalVolume'):audio.pop(key,None)
        if music_id:
            music=await session.get(MediaAsset,uuid.UUID(music_id))
            if not music or music.user_id!=flow.user_id or music.status.value!='ready' or music.type.value not in {'audio','music'} or not profile.get('musicRightsConfirmed'):
                raise Invalid('Музыка больше недоступна или её права не подтверждены','INVALID_CAMPAIGN_MUSIC')
            link=await session.get(StudioProjectAsset,(item.project_id,music.id))
            if not link:session.add(StudioProjectAsset(project_id=item.project_id,asset_id=music.id,position=300))
            audio.update(musicAssetId=music_id,musicVolume=profile.get('musicVolume',.25))
        plan['flowAudio']=audio
    if design.get('localization'):
        from app.schemas.auto_creatives import Localization
        loc=Localization.model_validate(design['localization'])
    if plan.get('studioLocalization'):
        from app.schemas.auto_creatives import Localization
        loc=Localization.model_validate(plan['studioLocalization'])
    parent=await session.get(FlowItem,item.parent_id) if item.parent_id else None
    ancestor=await session.get(FlowItem,parent.parent_id) if parent and parent.parent_id else None
    if ancestor and ancestor.kind=="VARIANT":
        from app.services.creative_diversity import pair_similarity
        similarity=pair_similarity(plan,(ancestor.data_json or {}).get("plan",{}))
        if similarity["sameOpening"] or similarity["creative_similarity"]>75:
            raise Invalid("Новый монтаж слишком похож на предыдущий. Создайте ещё одну интерпретацию","MUTATION_TOO_SIMILAR")
    plan.update(ctaText=plan.get('studioCta',plan.get('ctaText','') if plan.get('autopilotVersion')==2 else design.get('cta',cfg.generation_settings.cta)),targetGeo=cfg.geo,creativeFlowId=str(flow.id))
    if 'bannerOverlay' not in plan and design.get('banner'):
        plan.update(bannerOverlay=design['banner'],bannerMode=design['banner']['mode'],bannerStart=design['banner']['startSec'])
    if design.get('captionStyle') and not plan.get('studioCaptionStyle'):
        plan['captionStyle']=design['captionStyle'];plan['subtitles']=design['captionStyle']!='NONE' and loc.subtitles and not plan.get('sourceHasBakedCaptions',False)
    if not loc.subtitles:
        plan["subtitles"]=False
    if cfg.banner_settings.get("assetId") and plan.get('autopilotVersion')!=2:
        plan["bannerMode"]=("NO_BANNER",cfg.banner_settings.get("mode","LATE_BANNER"),"END_CARD")[plan["index"]%3]
        plan["bannerStart"]=float(cfg.banner_settings.get("startSec",4))+plan["index"]*.7
    if plan.get('autopilotVersion')==2:
        from copy import deepcopy
        original=plan.get('sourceLocalization')
        if original:
            plan['subtitleSegments']=deepcopy(original['subtitleSegments']);plan['language']=original['language']
        else:plan['sourceLocalization']={'subtitleSegments':deepcopy(plan.get('subtitleSegments') or []),'language':plan.get('language','auto')}
    if loc.translate:
        plan=await translate_plan(plan,loc.target_language,owner=flow.user_id,flow_id=flow.id)
    if loc.voiceover:
        target=await dub_plan(plan,loc,flow.user_id,item.variant_id)
        asset=MediaAsset(user_id=flow.user_id,type=StudioAssetType.voiceover,
            source_path=str(target.relative_to(storage.path(""))).replace("\\","/"),
            filename="synced-voice.mp3",mime_type="audio/mpeg",size_bytes=target.stat().st_size,
            duration_ms=round(float(plan["duration"])*1000),status=StudioAssetStatus.ready,metadata_json={"creativeFlowId":str(flow.id)})
        session.add(asset);await session.flush()
        session.add(StudioProjectAsset(project_id=item.project_id,asset_id=asset.id,position=100+plan["index"]))
        plan["flowAudio"]={**plan.get('flowAudio',{}),"voiceoverEnabled":True,"voiceoverAssetId":str(asset.id),
            "originalVolume":.15 if loc.preserve_ambience else 0}
        plan["localization"]={**plan.get("localization",{}),"voiceSynced":True}
    plan["flowPrepared"]=True
    plans=[plan if p["variantId"]==str(item.variant_id) else p for p in plans]
    job.result_json={**job.result_json,"plans":plans}
    variant=await session.get(CreativeVariant,item.variant_id)
    variant.plan_json=plan
    item.data_json={**item.data_json,"plan":plan}
    await session.commit()


async def advance_item(session, flow, item):
    from app.services.autopilot_config import preview_only
    if item.data_json.get('autopilotLegacy'):return
    if preview_only(flow) and item.kind=='VARIANT' and item.stage=='FULL_RENDER':
        raise Invalid('В режиме подбора создаются только превью.','PREVIEW_ONLY')
    from app.api.routes import studio
    from app.schemas.studio import CreativeSelection
    user = SimpleNamespace(id=flow.user_id)
    if item.kind == "IDEA" and item.stage == "DOWNLOADING":
        from app.services.auto_creative_sources import advance_download
        await advance_download(session, flow, item)
    elif item.kind == "IDEA" and item.stage == "CREATING":
        job = await session.get(StudioMediaJob, item.analysis_job_id)
        if job.status in {"failed","cancelled"}:
            raise Invalid(job.error_message or "Не удалось построить монтажи", "PLANNING_FAILED")
        if job.status != "ready": return
        capacity=None
        if preview_only(flow):
            from app.services.autopilot_config import configuration
            current=list(await session.scalars(select(FlowItem).where(FlowItem.creative_flow_id==flow.id,FlowItem.kind=='VARIANT')))
            capacity=max(0,configuration(flow).publishing.preview_count-sum(not i.data_json.get('autopilotLegacy')
                and i.stage not in {'SKIPPED','REJECTED','NEEDS_ATTENTION'} for i in current))
        for plan in (job.result_json or {}).get("plans",[]):
            key = "variant:"+plan["variantId"]
            existing = await session.scalar(select(FlowItem.id).where(FlowItem.creative_flow_id == flow.id, FlowItem.dedup_key == key))
            if existing: continue
            if capacity is not None:
                if capacity<=0:break
                capacity-=1
            child = FlowItem(creative_flow_id=flow.id,dedup_key=key,kind="VARIANT",stage="CREATING",
                title=f"Вариант {plan['index']+1}",candidate_id=item.candidate_id,source_id=item.source_id,
                project_id=item.project_id,analysis_job_id=job.id,variant_id=uuid.UUID(plan["variantId"]),
                parent_id=item.id,data_json={"planIndex":plan["index"],"plan":plan,
                    "revision":item.data_json.get("revision",0)})
            session.add(child)
        item.stage="SELECTED"
        from app.services.autopilot_config import is_autopilot
        if is_autopilot(flow):
            from app.services.autopilot_orchestrator import event
            event(flow,f'Подготовлено монтажных вариантов: {len((job.result_json or {}).get("plans",[]))}',item=item)
        await session.commit()
    elif item.kind == "VARIANT" and item.stage == "CREATING":
        if not item.preview_output_id:
            await usable_source(session,flow,item)
            await prepare_variant(session,flow,item)
            result = await studio.preview_creative_plan(str(item.project_id),str(item.analysis_job_id),
                item.data_json["planIndex"],user,session)
            item.preview_output_id=result.id
            await session.commit()
            return
        preview = await session.get(StudioOutput,item.preview_output_id)
        if preview.status.value in {"failed","cancelled"}: raise Invalid(preview.error_message or "Создание превью остановлено", "PREVIEW_FAILED")
        if preview.status.value != "ready": return
        item.qa_json=await qa_output(session,flow,item,preview)
        item.stage="NEEDS_ATTENTION" if item.qa_json["status"]=="FAILED" else "REVIEW"
        item.error_message="; ".join(item.qa_json["errors"]) or None
        from app.services.autopilot_config import is_autopilot
        if is_autopilot(flow):
            from app.services.autopilot_orchestrator import event
            from app.services.autopilot_exceptions import report
            event(flow,'Ролик требует исправления' if item.qa_json['errors'] else 'Превью готово к вашему просмотру',item=item)
            if item.qa_json['errors']:
                await report(session,flow,'PREVIEW_QA_FAILED','Не удалось подтвердить качество готового превью.',
                    item=item,category='QA',action='Пересоздать или пропустить ролик',retry=True)
            else:
                from app.services.autopilot_exceptions import resolve
                await resolve(session,flow,code='PREVIEW_QA_FAILED',item=item)
        await session.commit()
        from app.services.studio_channel_jobs import on_preview_ready
        if await on_preview_ready(session,flow,item):return
        if config(flow).execution_mode=='AUTO' and item.qa_json['status']=='PASSED':
            await validate_auto_settings(session,flow)
            from app.api.routes.auto_creatives import approve
            from app.schemas.auto_creatives import ReviewInput
            item.data_json={**item.data_json,'approvalOrigin':'AUTO_QA'}
            await approve(item.id,ReviewInput(content_confirmed=True,checks=sorted(REVIEW_CHECKS)),user,session)
    elif item.kind == "VARIANT" and item.stage == "FULL_RENDER":
        await usable_source(session,flow,item)
        await check_review_identity(session,item)
        if not item.output_id:
            result=await studio.render_creatives(str(item.project_id),
                CreativeSelection(job_id=str(item.analysis_job_id),indexes=[item.data_json["planIndex"]]),
                user,session,idempotency_key="flow-final:"+str(item.id)+":"+str(item.data_json["plan"].get("version",1)))
            item.output_id=result[0].id
            await session.commit()
            return
        output=await session.get(StudioOutput,item.output_id)
        if output.status.value in {"failed","cancelled"}: raise Invalid(output.error_message or "Рендер остановлен","RENDER_FAILED")
        if output.status.value != "ready": return
        qa=await qa_output(session,flow,item,output)
        from app.services.autopilot_config import is_autopilot
        if is_autopilot(flow) and not item.data_json.get('autopilotLegacy'):
            previous_warnings=set(item.qa_json.get('warnings',[]))
            new_warnings=set(qa.get('warnings',[]))-previous_warnings
            item.qa_json={**qa,'reviewChecks':item.qa_json.get('reviewChecks',[]),'reviewHash':item.qa_json.get('reviewHash')}
            item.stage='NEEDS_ATTENTION' if qa['errors'] else 'REVIEW' if new_warnings else 'READY_TO_PUBLISH'
            if new_warnings or qa['errors']:
                item.approved_at=None
                item.data_json={**item.data_json,'finalReviewRequired':bool(new_warnings and not qa['errors'])}
                from app.services.autopilot_config import state,update_state
                approvals=dict(state(flow).get('calibrationApprovals',{}));approvals.pop(str(item.id),None)
                update_state(flow,calibrationApprovals=approvals,calibrationCompleted=len(approvals))
            item.error_message='; '.join(qa['errors']) or None
            from app.services.autopilot_orchestrator import event
            from app.services.autopilot_exceptions import report
            event(flow,'Полный ролик прошёл проверку' if item.stage=='READY_TO_PUBLISH' else 'Результат монтажа требует просмотра',item=item)
            if qa['errors'] or new_warnings:
                await report(session,flow,'FINAL_QA_FAILED' if qa['errors'] else 'FINAL_QA_REVIEW',
                    'После полного рендера требуется проверить результат.',item=item,category='QA',
                    action='Посмотреть готовый ролик или пересоздать',retry=bool(qa['errors']))
            await session.commit()
            return
        # Approval applies to a specific preview/plan; final technical QA is repeated.
        item.qa_json={**qa,"reviewChecks":item.qa_json.get("reviewChecks",[]),"reviewHash":item.qa_json.get("reviewHash")}
        item.stage="NEEDS_ATTENTION" if qa["errors"] else "READY_TO_PUBLISH"
        item.error_message="; ".join(qa["errors"]) or None
        await session.commit()
        if (item.stage=="READY_TO_PUBLISH" and (config(flow).execution_mode=='AUTO' or config(flow).publishing_settings.auto_schedule or item.data_json.get("scheduleAfterRender"))
                and (item.data_json.get("scheduleAfterRender") or await accounts_for(session,flow))):
            await publish_item(session,flow,item)


class AtomicSession:
    """Keep existing scheduler's commits inside the flow distribution transaction."""
    def __init__(self, session): self.session=session
    def __getattr__(self,name): return getattr(self.session,name)
    async def commit(self): await self.session.flush()


async def publish_item(session,flow,item):
    from app.services.autopilot_config import preview_only
    if preview_only(flow):raise Invalid('В режиме подбора и превью публикация отключена.','PREVIEW_ONLY')
    from app.api.routes.posts import plan_schedule
    from app.schemas.posts import PlanIn
    await session.refresh(flow)
    from app.services.studio_channel_profile import require_publication_allowed
    await require_publication_allowed(session,flow)
    if flow.status != "ACTIVE":
        raise Invalid("Сначала запустите автопоток","FLOW_NOT_ACTIVE")
    if item.kind!="VARIANT" or item.stage not in {"READY_TO_PUBLISH","SCHEDULED","PUBLISHED","WINNERS"}:
        raise Invalid("Сначала одобрите превью и дождитесь полного рендера","NOT_READY_TO_PUBLISH")
    await session.execute(select(FlowItem.id).where(FlowItem.id==item.id).with_for_update())
    await session.refresh(item)
    if not item.approved_at or item.qa_json.get("status")=="FAILED" or item.qa_json.get("errors"):
        raise Invalid("Публикация заблокирована проверкой","QA_FAILED")
    if not REVIEW_CHECKS.issubset(set(item.qa_json.get("reviewChecks",[]))):
        raise Invalid("Подтвердите содержимое ролика","CONTENT_REVIEW_REQUIRED")
    validate_publishing(flow)
    from app.services.autopilot_config import is_autopilot
    v2_auto=is_autopilot(flow) and item.data_json.get('approvalOrigin')=='AUTO_QA'
    if config(flow).execution_mode=='AUTO' or v2_auto:
        if v2_auto:
            from app.services.autopilot_service import automatic_blockers
            if await automatic_blockers(session,flow):raise Invalid('Автопубликация пока недоступна','AUTOPILOT_AUTO_NOT_READY')
        else:await validate_auto_settings(session,flow)
        from app.services.auto_creative_search import require_gate
        await require_gate(session,flow,item,auto=True)
        if item.qa_json.get('status')!='PASSED' or item.qa_json.get('warnings'):
            raise Invalid('Автоматическая публикация разрешена только после всех проверок без предупреждений','AUTO_QA_REQUIRED')
    await usable_source(session,flow,item)
    output=await session.get(StudioOutput,item.output_id)
    if not output or output.status.value!="ready" or not output.video_id:
        raise Invalid("Готовый файл не найден","OUTPUT_NOT_READY")
    await check_review_identity(session,item,output)
    if item.data_json.get('singlePublication'):
        from app.services.auto_creative_batch import publish_single
        return await publish_single(session,flow,item,output)
    video=await session.get(Video,output.video_id,with_for_update=True)
    cfg=config(flow)
    snapshot=(item.data_json or {}).get("distributionSnapshot") if (item.data_json or {}).get("scheduleAfterRender") else None
    distribution_flow=SimpleNamespace(user_id=flow.user_id,name=flow.name,settings_json={**flow.settings_json,
        "publishingSettings":snapshot,"accountGroupIds":[]}) if snapshot else flow
    pub=config(distribution_flow).publishing_settings
    caption=''
    if pub.caption or pub.hashtags:
        caption='\n\n'.join(v for v in [pub.caption,' '.join('#'+t.strip().lstrip('#') for t in pub.hashtags if t.strip())] if v)
    selected=await accounts_for(session,distribution_flow)
    if not selected: raise Invalid("Нет подходящих аккаунтов","NO_ACCOUNTS")
    if pub.distribution=="spread":
        prior=await session.scalar(select(CreativeDistribution.id).where(CreativeDistribution.item_id==item.id).limit(1))
        if prior:return {"created":0}
        eligible=[a for a in selected if a.status.value in {"active","warming_up"}]
        if not eligible:raise Invalid("Нет доступных аккаунтов","NO_AVAILABLE_ACCOUNTS")
        load={a.id:await session.scalar(select(func.count()).select_from(CreativeDistribution).where(
            CreativeDistribution.creative_flow_id==flow.id,CreativeDistribution.account_id==a.id)) for a in eligible}
        selected=[min(eligible,key=lambda a:(load[a.id],str(a.id)))]
    created=[]
    for account in selected:
        if account.status.value not in {"active","warming_up"}: continue
        await session.execute(select(Account.id).where(Account.id==account.id).with_for_update())
        duplicate=await session.scalar(select(Post.id).where(Post.video_id==video.id,Post.account_id==account.id).limit(1))
        if duplicate: continue
        zone=ZoneInfo(pub.timezone)
        local=utcnow().astimezone(zone)+timedelta(minutes=2)
        start_h,start_m=map(int,pub.window_start.split(":"));end_h,end_m=map(int,pub.window_end.split(":"))
        day=local.date()
        # Daily limits include existing flow posts on this account and day.
        for _ in range(365):
            floor=datetime.combine(day,datetime.min.time(),tzinfo=zone).astimezone(UTC)
            ceil=datetime.combine(day+timedelta(days=1),datetime.min.time(),tzinfo=zone).astimezone(UTC)
            count=await session.scalar(select(func.count()).select_from(Post).where(
                Post.account_id==account.id,Post.status!=PostStatus.cancelled,
                Post.scheduled_time>=floor,Post.scheduled_time<ceil))
            opening=datetime.combine(day,datetime.min.time(),tzinfo=zone).replace(hour=start_h,minute=start_m)+timedelta(minutes=pub.randomize_minutes)
            closing=datetime.combine(day,datetime.min.time(),tzinfo=zone).replace(hour=end_h,minute=end_m)-timedelta(minutes=pub.randomize_minutes)
            start=max(local,opening)
            if (count or 0)<pub.per_account_daily and start<closing:
                # First ask the shared Scheduler without creating a Post. Its
                # collision avoidance can carry a late slot into another day.
                args=PlanIn(account_ids=[str(account.id)],video_ids=[video.id],
                    start_at=start.astimezone(UTC),mode='interval',every_hours=24,
                    randomize_minutes=pub.randomize_minutes,avoid_existing=True,dry_run=True)
                proposal=await plan_schedule(args,SimpleNamespace(id=flow.user_id),AtomicSession(session))
                proposed=proposal.get('items',[])
                moment=utc(datetime.fromisoformat(proposed[0]['scheduledTime'])).astimezone(zone) if len(proposed)==1 else None
                if moment and moment.date()==day and pub.window_start<=moment.strftime('%H:%M')<=pub.window_end:break
            day+=timedelta(days=1)
        else: raise Invalid("Нет свободного окна публикации","NO_PUBLISH_WINDOW")
        # One video per call preserves account/day bounds; the existing planner
        # owns collision avoidance and actual randomized scheduling.
        from app.services.studio_channel_jobs import publication_caption
        account_caption=await publication_caption(session,flow,item,account,pub,caption)
        result=await plan_schedule(args.model_copy(update={'dry_run':False}),
            SimpleNamespace(id=flow.user_id),AtomicSession(session))
        batch=uuid.UUID(result["batchId"])
        post=await session.scalar(select(Post).where(Post.batch_id==batch,Post.account_id==account.id))
        if not post: raise Invalid("Планировщик не создал публикацию","SCHEDULE_EMPTY")
        if account_caption or pub.caption or pub.hashtags or pub.auto_description:post.caption=account_caption
        scheduled=utc(post.scheduled_time).astimezone(zone)
        if scheduled.date()!=day or not (pub.window_start<=scheduled.strftime("%H:%M")<=pub.window_end):
            raise Invalid("В окне нет места с учётом других публикаций. Расширьте окно","PUBLISH_WINDOW_FULL")
        session.add(CreativeDistribution(creative_flow_id=flow.id,item_id=item.id,
            variant_id=item.variant_id,account_id=account.id,post_id=post.id))
        video.structure_json={**(video.structure_json or {}),"creativeFlowId":str(flow.id),
            "variantId":str(item.variant_id),"referenceId":str(item.candidate_id) if item.candidate_id else None}
        created.append(post.id)
    if created:
        item.stage="SCHEDULED"
    elif not await session.scalar(select(CreativeDistribution.id).where(CreativeDistribution.item_id==item.id).limit(1)):
        raise Invalid("Нет доступных аккаунтов или этот вариант уже использован","NO_AVAILABLE_ACCOUNTS")
    await session.commit()
    return {"created":len(created)}


async def sync_performance(session,flow):
    from app.services.autopilot_config import is_autopilot,calibrated
    items={i.id:i for i in await session.scalars(select(FlowItem).where(FlowItem.creative_flow_id==flow.id))}
    rows=(await session.execute(select(CreativeDistribution,Post).join(Post,Post.id==CreativeDistribution.post_id)
        .where(CreativeDistribution.creative_flow_id==flow.id))).all()
    posts_by_item={}
    for distribution,post in rows:
        posts_by_item.setdefault(distribution.item_id,[]).append(post)
        if is_autopilot(flow):
            from app.db.autopilot_models import AutoCreativePlacement
            placement=await session.scalar(select(AutoCreativePlacement).where(AutoCreativePlacement.post_id==post.id))
            if placement:
                placement.status={'published':'PUBLISHED','publishing':'PUBLISHING','scheduled':'SCHEDULED',
                    'failed':'NEEDS_ATTENTION','cancelled':'PAUSED' if placement.status=='PAUSED' else 'CANCELLED',
                    'pending_review':'NEEDS_ATTENTION'}.get(post.status.value,'NEEDS_ATTENTION')
    if is_autopilot(flow):
        from app.services.autopilot_publication_review import sync
        await sync(session,flow,items,rows)
    cfg=config(flow)
    rule=cfg.winner_settings
    for item_id,posts in posts_by_item.items():
        item=items.get(item_id)
        if not item: continue
        published=[p for p in posts if p.status==PostStatus.published]
        publication_issue=is_autopilot(flow) and any(p.status in {PostStatus.failed,PostStatus.pending_review} for p in posts)
        if publication_issue:
            item.stage='NEEDS_ATTENTION'
            item.error_message='Отправку ролика нужно проверить. Повторная публикация автоматически не запускается.'
        elif published:
            item.stage="WINNERS" if item.winner_at else "PUBLISHED"
            if item.error_message=='Отправку ролика нужно проверить. Повторная публикация автоматически не запускается.':
                item.error_message=None
        elif any(p.status==PostStatus.failed for p in posts):
            item.error_message="Есть ошибка публикации. Проверьте карточку аккаунта"
        if is_autopilot(flow):
            from app.services.autopilot_performance import evaluate
            await evaluate(session,flow,item,published)
            continue
        if item.winner_at: continue
        for post in published:
            stats=post.stats_json or {}
            if not stats.get("collected_at"): continue
            metric=rule.get("metric","views_6h_p75")
            value=None;threshold=None
            if metric=="views_6h_p75":
                snapshots=list(await session.scalars(select(PostMetricSnapshot).where(PostMetricSnapshot.post_id==post.id)))
                def at6(p,ss):
                    if not p.actual_time:return None
                    relevant=[s for s in ss if s.views is not None and 4.5<=(utc(s.observed_at)-utc(p.actual_time)).total_seconds()/3600<=7.5]
                    return min(relevant,key=lambda s:abs((utc(s.observed_at)-utc(p.actual_time)).total_seconds()-21600)).views if relevant else None
                value=at6(post,snapshots)
                history=list(await session.scalars(select(Post).where(Post.account_id==post.account_id,
                    Post.id!=post.id,Post.status==PostStatus.published,Post.actual_time<post.actual_time)
                    .order_by(Post.actual_time.desc()).limit(50)))
                baseline=[]
                for old in history:
                    ss=list(await session.scalars(select(PostMetricSnapshot).where(PostMetricSnapshot.post_id==old.id)))
                    observed=at6(old,ss)
                    if observed is not None:baseline.append(observed)
                if len(baseline)>=max(5,int(rule.get("minimumBaseline",5))):
                    threshold=sorted(baseline)[max(0,math.ceil(len(baseline)*.75)-1)]
            elif metric in {"completion_rate","ctr","ftd"}:
                raw=stats.get(metric)
                value=raw if isinstance(raw,(int,float)) and not isinstance(raw,bool) else None
                threshold=rule.get("threshold")
            if value is not None and isinstance(threshold,(int,float)) and value>threshold:
                item.winner_at=utcnow();item.stage="WINNERS"
                item.data_json={**item.data_json,"winnerEvidence":{"metric":metric,"value":value,"threshold":threshold,"postId":post.id}}
                break
    v2_auto=False
    if is_autopilot(flow) and calibrated(flow):
        from app.services.autopilot_service import automatic_blockers
        v2_auto=not await automatic_blockers(session,flow)
    if cfg.execution_mode=='AUTO' or v2_auto:
        for winner in items.values():
            if not winner.winner_at or winner.data_json.get('winnerMutationRequested') or winner.data_json.get('autopilotLegacy'):continue
            try:
                if not v2_auto:await validate_auto_settings(session,flow)
                from app.api.routes.auto_creatives import new_interpretation
                mutation=await new_interpretation(winner.id,SimpleNamespace(id=flow.user_id),session,winner=True)
                winner.data_json={**winner.data_json,'winnerMutationRequested':mutation['id']}
            except Invalid as exc:
                winner.data_json={**winner.data_json,'winnerMutationRequested':'NEEDS_REVIEW','winnerMutationError':exc.detail}
    await session.commit()


@task("auto_creative_job",retry_delays=())
@job_context('flow')
async def run_job(job_id):
    jid=uuid.UUID(job_id)
    async with SessionMaker() as session:
        row=await session.get(CreativeFlowJob,jid,with_for_update=True)
        if not row or row.status!="QUEUED":return
        flow=await session.get(CreativeFlow,row.creative_flow_id,with_for_update=True)
        if flow.status!="ACTIVE":return
        from app.services.autopilot_config import is_autopilot
        if is_autopilot(flow):
            from app.services.autopilot_orchestrator import job_allowed
            if not job_allowed(flow,row.stage):return
            from app.services.autopilot_optimization import admit_job
            if not await admit_job(session,flow,row):
                await session.commit();return
        another=await session.scalar(select(CreativeFlowJob.id).where(
            CreativeFlowJob.creative_flow_id==flow.id, CreativeFlowJob.id!=jid,
            CreativeFlowJob.status=="RUNNING").limit(1))
        if another:return
        row.status="RUNNING";row.attempt+=1;row.started_at=utcnow()
        await session.commit()
        try:
            from app.services.legacy_resource_guard import require_controlled
            require_controlled(flow,row.stage)
            async with asyncio.timeout(2400 if row.stage in {"DISCOVERY","VIDEO_ANALYSIS"} or config(flow).execution_mode=='AUTO' else 600):
                if row.stage=='AUTOPILOT_RECONCILE':
                    from app.services.autopilot_orchestrator import reconcile
                    await reconcile(session,flow)
                elif row.stage=="DISCOVERY":
                    await discover(session,flow)
                elif row.stage in {"VARIANT_PLANNING","WINNER_MUTATION"}:
                    item=await session.get(FlowItem,row.entity_id)
                    await plan_item(session,flow,item)
                elif row.stage in {"VIDEO_ACQUISITION","VIDEO_ANALYSIS"}:
                    from app.services.auto_creative_search import acquire_for_gate,run_video_gate
                    item=await session.get(FlowItem,row.entity_id)
                    await (acquire_for_gate(session,flow,item) if row.stage=="VIDEO_ACQUISITION" else run_video_gate(session,flow,item))
                    if is_autopilot(flow) and row.stage=='VIDEO_ANALYSIS':
                        from app.services.auto_creative_search import current_gate
                        gate=await current_gate(session,flow,item)
                        if gate and gate.status=='FAILED':
                            error=Invalid(gate.error_message or 'Проверка исходника не завершена',gate.error_code or 'SOURCE_CHECK_FAILED')
                            error.retry_after_seconds=((gate.result_json or {}).get('providerFailure') or {}).get('retryAfterSeconds')
                            raise error
                        if gate and gate.status=='REJECT':
                            from app.services.autopilot_orchestrator import event
                            item.stage='SKIPPED';event(flow,'Видео отклонено после проверки содержания',item=item)
                elif row.stage == "SOURCE_DOWNLOAD":
                    from app.services.auto_creative_sources import prepare_download
                    await prepare_download(session, flow, await session.get(FlowItem, row.entity_id))
                elif row.stage=="ADVANCE":
                    item=await session.get(FlowItem,row.entity_id)
                    await advance_item(session,flow,item)
                elif row.stage=='PUBLICATION_CAPTION':
                    from app.services.studio_channel_jobs import run_caption
                    await run_caption(session,flow,await session.get(FlowItem,row.entity_id),row)
                elif row.stage=='FINAL_CAPTION':
                    from app.services.autopilot_actions import run_final_caption
                    await run_final_caption(session,flow,await session.get(FlowItem,row.entity_id),row)
                elif row.stage=="PERFORMANCE_COLLECTION":
                    await sync_performance(session,flow)
                elif row.stage=='STUDIO_REPEAT':
                    from app.services.studio_workflow import repeat_materials
                    await repeat_materials(session,flow)
            row.status="SUCCEEDED";row.progress=100
            if is_autopilot(flow):
                from app.services.autopilot_optimization import clear_completed_ai_pause
                await clear_completed_ai_pause(session,flow)
                from app.services.autopilot_exceptions import resolve_stage_failure
                await resolve_stage_failure(session,flow,row.stage)
                if row.stage=='VARIANT_PLANNING' and row.entity_id:
                    from app.services.autopilot_exceptions import resolve
                    await resolve(session,flow,item=await session.get(FlowItem,row.entity_id))
            if is_autopilot(flow) and row.stage in {'DISCOVERY','VIDEO_ANALYSIS','FINAL_CAPTION'}:
                from app.services.autopilot_exceptions import resolve
                from app.services.autopilot_config import update_state
                await resolve(session,flow,code='AI_SERVICE_UNAVAILABLE')
                update_state(flow,aiUnavailableUntil=None)
        except Exception as exc:
            await session.rollback()
            row=await session.get(CreativeFlowJob,jid)
            flow=await session.get(CreativeFlow,row.creative_flow_id)
            from app.services.autopilot_optimization import AI_PAUSE_CODES,pause_for_ai_control
            if getattr(exc,'code',None) in AI_PAUSE_CODES:
                await pause_for_ai_control(session,flow,row,exc)
                await session.commit();return
            message=getattr(exc,"detail",None) or (str(exc) if isinstance(exc,ValueError) else "Не удалось выполнить шаг. Повторите после проверки настроек")
            if is_autopilot(flow):
                if any(code in message for code in ('SCENE_SEMANTIC_COVERAGE_FAILED','NO_COMPLETE_UTTERANCE_CANDIDATES')):
                    message='Не удалось сохранить смысл в выбранном монтаже. Nerra попробует другой подход; если материала недостаточно, потребуется другой исходник.'
            message={"SEARCH_DAILY_LIMIT_REACHED":"Достигнут внутренний дневной лимит поиска Nerra",
                     "QUOTA_EXCEEDED":"YouTube сообщил об исчерпании квоты API. Продолжите после сброса квоты",
                "RATE_LIMITED":"Источник временно ограничил запросы. Повторите позже",
                "SOURCE_ERROR":"Источник сейчас недоступен. Повторите поиск позже"}.get(message,message)
            row.status="FAILED";row.error_code=getattr(exc,"code","FLOW_STEP_FAILED");row.error_message=message
            flow.last_error=message
            if row.entity_id:
                item=await session.get(FlowItem,row.entity_id)
                item.stage="NEEDS_ATTENTION";item.error_message=message
                if row.error_code in {'CANDIDATE_REJECTED','VIDEO_GATE_REJECTED'}:item.stage='REJECTED'
                if row.stage in {'VIDEO_ACQUISITION','VIDEO_ANALYSIS'} and item.data_json.get('videoGateId'):
                    from app.db.auto_creative_models import VideoSuitabilityAnalysis
                    gate=await session.get(VideoSuitabilityAnalysis,uuid.UUID(item.data_json['videoGateId']))
                    if gate:
                        gate.status='FAILED';gate.error_code=row.error_code;gate.error_message=message;gate.finished_at=utcnow()
                if row.stage == "SOURCE_DOWNLOAD" or (item.data_json or {}).get("operationId"):
                    from app.db.auto_creative_models import DownloadSourceJob
                    operation=await session.scalar(select(DownloadSourceJob).where(DownloadSourceJob.item_id==item.id))
                    if operation and operation.status != "COMPLETED":
                        operation.status="FAILED";operation.error_code=row.error_code
                        operation.error_message=message;operation.finished_at=utcnow()
            else:
                if not is_autopilot(flow):flow.status="NEEDS_ATTENTION"
            if is_autopilot(flow):
                from app.services.autopilot_orchestrator import job_failed
                await job_failed(session,flow,row,await session.get(FlowItem,row.entity_id) if row.entity_id else None,message,
                    retry_after=getattr(exc,'retry_after_seconds',None))
        row.finished_at=utcnow()
        await session.commit()


async def scan_flows():
    async with SessionMaker() as session:
        # An interrupted job must not be replayed past an uncertain side effect.
        stale=list(await session.scalars(select(CreativeFlowJob).where(
            CreativeFlowJob.status=="RUNNING",CreativeFlowJob.started_at<utcnow()-timedelta(minutes=45))))
        for job in stale:
            job.status="FAILED";job.error_code="WORKER_INTERRUPTED"
            job.error_message="Шаг был прерван. Проверьте результат перед повтором"
            flow=await session.get(CreativeFlow,job.creative_flow_id)
            flow.last_error=job.error_message
            from app.services.autopilot_config import is_autopilot
            if is_autopilot(flow):
                from app.services.autopilot_exceptions import report
                await report(session,flow,'WORKER_INTERRUPTED','Задача была прервана. Проверьте результат перед повтором.',
                    category='PIPELINE',severity='ERROR',retry=True,action='Проверить состояние ролика и повторить безопасный шаг')
            if job.entity_id:
                item=await session.get(FlowItem,job.entity_id)
                if item:
                    item.stage='NEEDS_ATTENTION';item.error_message=job.error_message
                    if item.data_json.get('videoGateId'):
                        from app.db.auto_creative_models import VideoSuitabilityAnalysis
                        gate=await session.get(VideoSuitabilityAnalysis,uuid.UUID(item.data_json['videoGateId']))
                        if gate and gate.status not in {'PASS','WARN','REJECT'}:
                            gate.status='FAILED';gate.error_code='WORKER_INTERRUPTED';gate.error_message=job.error_message
        flows=list(await session.scalars(select(CreativeFlow).where(CreativeFlow.status=="ACTIVE")))
        mapped=list(await session.scalars(select(StudioProject).where(StudioProject.settings_json['workflowVersion'].as_string().is_not(None))))
        studio_projects={(p.user_id,(p.settings_json or {}).get('creativeFlowId')):p for p in mapped}
        from app.services.auto_creative_search import scan_video_checks,cleanup_quarantine
        await cleanup_quarantine(session)
        for flow in flows:
            from app.services.legacy_resource_guard import hold_uncontrolled
            if hold_uncontrolled(flow):continue
            await scan_video_checks(session,flow)
            from app.services.autopilot_config import is_autopilot
            if is_autopilot(flow):
                if settings.auto_creatives_v2_enabled:
                    from app.services.autopilot_orchestrator import queue_ready_advance
                    pending=await session.scalars(select(FlowItem).where(FlowItem.creative_flow_id==flow.id,
                        FlowItem.stage.in_(['DOWNLOADING','CREATING','FULL_RENDER'])))
                    for item in pending:await queue_ready_advance(session,flow,item)
                    await queue_job(session,flow,'AUTOPILOT_RECONCILE',key='autopilot-reconcile:'+str(int(utcnow().timestamp()//30)))
                    await queue_job(session,flow,'PERFORMANCE_COLLECTION',key='metrics:'+str(int(utcnow().timestamp()//300)))
                continue
            mapped_project=studio_projects.get((flow.user_id,str(flow.id)))
            workflow=(mapped_project.settings_json or {}).get('workflow',{}) if mapped_project else {}
            repeat_allowed=not mapped_project or workflow.get('autoRepeat',False)
            if mapped_project and workflow.get('channelProfile'):
                from app.services.studio_channel_profile import may_repeat
                from app.services.studio_workflow_contract import read_workflow
                repeat_allowed=repeat_allowed and await may_repeat(session,flow,mapped_project,read_workflow(mapped_project,flow))
            if repeat_allowed and (not flow.next_run_at or utc(flow.next_run_at)<=utcnow()):
                if config(flow).discovery_settings.automatic or config(flow).discovery_settings.manual_urls:
                    await queue_job(session,flow,"DISCOVERY",key="discovery:"+str(int(utcnow().timestamp()//300)))
                elif mapped_project:
                    await queue_job(session,flow,'STUDIO_REPEAT',key='repeat:'+str(int(utcnow().timestamp()//300)))
            items=list(await session.scalars(select(FlowItem).where(
                FlowItem.creative_flow_id==flow.id,FlowItem.stage.in_(["DOWNLOADING","CREATING","FULL_RENDER"])).limit(30)))
            for item in items:
                await queue_job(session,flow,"ADVANCE",item=item,key=f"advance:{item.id}:{int(utcnow().timestamp()//15)}")
            if mapped_project and workflow.get('channelProfile') and config(flow).execution_mode!='AUTO':
                from app.services.studio_channel_jobs import queue_caption
                for item in await session.scalars(select(FlowItem).where(FlowItem.creative_flow_id==flow.id,
                        FlowItem.kind=='VARIANT',FlowItem.stage=='REVIEW').limit(20)):
                    await queue_caption(session,flow,item)
            await queue_job(session,flow,"PERFORMANCE_COLLECTION",key="metrics:"+str(int(utcnow().timestamp()//300)))
        await session.commit()
        requested_items=select(FlowItem.id).join(DownloadSourceJob,
            (DownloadSourceJob.creative_flow_id==FlowItem.creative_flow_id)&
            (DownloadSourceJob.candidate_id==FlowItem.candidate_id))
        creation_priority=case((CreativeFlowJob.entity_id.in_(requested_items),0),else_=1)
        handoff_flows=select(FlowItem.creative_flow_id).where(FlowItem.kind=='VARIANT',
            FlowItem.stage=='READY_TO_PUBLISH',FlowItem.approved_at.is_not(None))
        handoff=(CreativeFlowJob.stage.in_(['FINAL_CAPTION','AUTOPILOT_RECONCILE'])
            & CreativeFlowJob.creative_flow_id.in_(handoff_flows)
            & CreativeFlow.settings_json['autopilot']['trialOnly'].as_boolean().is_(False)
            & bool(settings.auto_creatives_v2_publishing_enabled))
        v2_priority=case((handoff,-1),(CreativeFlowJob.stage.in_(['ADVANCE','FINAL_CAPTION','AUTOPILOT_RECONCILE']),0),
            (CreativeFlowJob.stage.in_(['VARIANT_PLANNING','VIDEO_ANALYSIS']),1),
            (CreativeFlowJob.stage.in_(['VIDEO_ACQUISITION','SOURCE_DOWNLOAD']),2),else_=3)
        task_priority=case((CreativeFlow.settings_json['autopilot']['version'].as_integer()==2,v2_priority),else_=2)
        ranked=select(CreativeFlowJob.id.label('job_id'),func.row_number().over(
            partition_by=CreativeFlowJob.creative_flow_id,
            order_by=(task_priority,creation_priority,CreativeFlowJob.created_at)).label('flow_rank')).join(CreativeFlow).where(
            CreativeFlowJob.status=="QUEUED",CreativeFlow.status=="ACTIVE",
            CreativeFlowJob.creative_flow_id.not_in(select(CreativeFlowJob.creative_flow_id).where(
                CreativeFlowJob.status=="RUNNING"))).subquery()
        jobs=list(await session.scalars(select(CreativeFlowJob).join(ranked,ranked.c.job_id==CreativeFlowJob.id)
            .where(ranked.c.flow_rank<=20).order_by(ranked.c.flow_rank,CreativeFlowJob.created_at).limit(100)))
        eligible=[];seen=set()
        for job in jobs:
            if job.creative_flow_id in seen:continue
            flow=await session.get(CreativeFlow,job.creative_flow_id)
            from app.services.autopilot_config import is_autopilot
            if is_autopilot(flow):
                from app.services.autopilot_orchestrator import job_allowed
                if not job_allowed(flow,job.stage):continue
                if job.stage=='ADVANCE':
                    from app.services.autopilot_orchestrator import advance_ready
                    item=await session.get(FlowItem,job.entity_id)
                    if not await advance_ready(session,flow,item):
                        if not item or item.stage not in {'CREATING','FULL_RENDER','DOWNLOADING'}:
                            job.status='CANCELLED';job.finished_at=utcnow()
                        continue
            seen.add(job.creative_flow_id);eligible.append(job)
            if len(eligible)>=3:break
        jobs=eligible
        await session.commit()
    # Jobs for one flow run sequentially, including calls into legacy routes
    # that commit their engine state. Across workers the DB claim guards them.
    for job in jobs:
        if not выполняется("auto_creative_job",job_id=str(job.id)):
            await enqueue("auto_creative_job",job_id=str(job.id))


async def require_flow_approval(session, video, account_ids=None, *, existing_post_id=None):
    """Enforced by ALL existing scheduling entry points, including old screens."""
    flow_id = (video.structure_json or {}).get("creativeFlowId")
    # Video.structure_json can be edited in the legacy editor. The immutable
    # flow -> project -> output links remain authoritative when it is replaced.
    output=await session.scalar(select(StudioOutput).where(StudioOutput.video_id==video.id).limit(1))
    linked_project=await session.scalar(select(FlowItem.id).where(
        FlowItem.project_id==output.project_id).limit(1)) if output else None
    if not flow_id and not linked_project:return
    item=await session.scalar(select(FlowItem).join(CreativeFlow).where(
        CreativeFlow.user_id==video.user_id, FlowItem.output_id==output.id)) if output else None
    if (not item or not item.approved_at or item.qa_json.get("errors")
            or item.qa_json.get("status")=="FAILED"
            or not REVIEW_CHECKS.issubset(set(item.qa_json.get("reviewChecks",[])))):
        raise Invalid("Ролик автопотока ещё не прошёл проверку","AUTO_CREATIVE_NOT_APPROVED")
    flow=await session.get(CreativeFlow,item.creative_flow_id)
    from app.services.autopilot_config import preview_only
    if preview_only(flow):raise Invalid('В режиме подбора и превью публикация отключена.','PREVIEW_ONLY')
    validate_publishing(flow)
    from app.services.studio_channel_profile import require_publication_allowed
    await require_publication_allowed(session,flow)
    from app.services.autopilot_config import is_autopilot
    v2_auto=is_autopilot(flow) and item.data_json.get('approvalOrigin')=='AUTO_QA'
    if config(flow).execution_mode=='AUTO' or v2_auto:
        if v2_auto:
            from app.services.autopilot_service import automatic_blockers
            if await automatic_blockers(session,flow):raise Invalid('Автопубликация пока недоступна','AUTOPILOT_AUTO_NOT_READY')
        else:await validate_auto_settings(session,flow)
        from app.services.auto_creative_search import require_gate
        await require_gate(session,flow,item,auto=True)
        if item.qa_json.get('status')!='PASSED' or item.qa_json.get('warnings'):
            raise Invalid('Готовый ролик не прошёл автоматическую проверку','AUTO_QA_REQUIRED')
    output=await session.get(StudioOutput,item.output_id)
    await check_review_identity(session,item,output)
    await usable_source(session,flow,item)
    if account_ids:
        query=select(Post.id).where(Post.video_id==video.id,Post.account_id.in_(account_ids))
        if existing_post_id is not None:query=query.where(Post.id!=existing_post_id)
        duplicate=await session.scalar(query.limit(1))
        if duplicate:
            raise Conflict("Этот вариант уже использован на выбранном аккаунте","VARIANT_ALREADY_DISTRIBUTED")
    if is_autopilot(flow):
        from app.services.autopilot_config import configuration
        credit=(item.data_json.get('plan') or {}).get('sourceAttribution','')
        return {'sourceAttribution':credit if configuration(flow).publishing.include_source_credit else ''}
