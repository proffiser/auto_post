"""Small orchestration facade; rendering, QA, search and publishing stay in their services."""
import uuid
from datetime import timedelta
from types import SimpleNamespace
from sqlalchemy import select
from app.core.errors import Invalid, Conflict, NotFound
from app.db.models import (StudioProject, StudioProjectAsset, StudioMediaJob, StudioOutput,
    MediaAsset, CreativeCandidate, utcnow)
from app.db.auto_creative_models import CreativeFlow, FlowItem, FlowSource, VideoSuitabilityAnalysis
from app.schemas.studio_workflow import WorkflowInput
from app.services.studio_workflow_contract import VERSION, read_workflow, flow_input, project_type, workflow_from_flow


async def own_project(session, owner, project_id, *, lock=False):
    row = await session.scalar(select(StudioProject).where(StudioProject.id == project_id,
        StudioProject.user_id == owner).with_for_update() if lock else select(StudioProject).where(
        StudioProject.id == project_id, StudioProject.user_id == owner))
    if not row:
        raise NotFound('Проект не найден')
    return row


async def project_flow(session, project):
    identifier = (project.settings_json or {}).get('creativeFlowId')
    if not identifier:
        return None
    row = await session.get(CreativeFlow, uuid.UUID(identifier))
    if not row or row.user_id != project.user_id:
        raise Invalid('Не удалось открыть связанный автопоток', 'WORKFLOW_LINK_INVALID')
    return row


def autopilot_workspace(project, flow):
    from app.services.autopilot_config import is_autopilot
    return bool(flow and is_autopilot(flow) and (project.settings_json or {}).get('workflowVersion'))


async def require_manual_workspace(session, project, flow=None):
    flow=flow or await project_flow(session,project)
    if autopilot_workspace(project,flow):
        raise Conflict('Этот проект управляется автопилотом. Откройте «Автокреативы», чтобы изменить настройки или запустить обработку.',
            'AUTOPILOT_WORKSPACE_REQUIRED')
    return flow


async def save(session, owner, payload: WorkflowInput, project=None):
    from app.services import auto_creatives as service
    if project:
        await session.execute(select(StudioProject.id).where(StudioProject.id == project.id).with_for_update())
        flow = await project_flow(session, project)
        await require_manual_workspace(session,project,flow)
        if flow:
            if (project.settings_json or {}).get('workflowVersion'):
                previous_workflow=read_workflow(project,flow)
                if payload.model_dump(exclude={'current_step'})==previous_workflow.model_dump(exclude={'current_step'}):
                    # Moving through the wizard does not change a running job's
                    # configuration and must not wait for an unrelated download.
                    project.settings_json={**project.settings_json,'workflow':payload.model_dump(mode='json',by_alias=True)}
                    await session.commit()
                    return project
            from app.db.auto_creative_models import CreativeFlowJob
            if await session.scalar(select(CreativeFlowJob.id).where(CreativeFlowJob.creative_flow_id == flow.id,
                    CreativeFlowJob.status == 'RUNNING').limit(1)):
                raise Conflict('Дождитесь завершения текущего шага перед изменением настроек', 'WORKFLOW_BUSY')
    else:
        project = StudioProject(user_id=owner, name=payload.name, description='', settings_json={})
        session.add(project)
        await session.flush()
        flow = None
    cfg = flow_input(payload)
    if payload.approval_mode == 'AUTO':
        # All existing AUTO gates remain authoritative, including the feature flag.
        from app.core.config import settings
        if not settings.auto_creatives_auto_enabled:
            raise Invalid('Автопубликация ещё не прошла приёмку. Используйте подтверждение роликов', 'AUTO_NOT_ENABLED')
    if not flow:
        flow = CreativeFlow(user_id=owner, name=payload.name, settings_json=cfg.model_dump(mode='json', by_alias=True,exclude={'name'}),
                            status='ACTIVE', next_run_at=utcnow() + timedelta(days=3650))
        session.add(flow)
        await session.flush()
    else:
        flow.name = payload.name
        updated=cfg.model_dump(mode='json',by_alias=True,exclude={'name'})
        owned={'topicDescription','searchBrief','contentTypes','negativeDescription','language','platforms','geo',
            'vertical','allowedGeos','responsibleText','forbiddenClaims','ageRestriction',
            'campaignId','accountGroupIds','executionMode','approvalMode','generationSettings','localizationSettings','publishingSettings'}
        flow.settings_json={**flow.settings_json,**{key:value for key,value in updated.items() if key in owned},
            'discoverySettings':{**(flow.settings_json or {}).get('discoverySettings',{}),
                'scanHours':payload.search_interval_hours,
                'automatic':payload.source_mode=='SEARCH','sources':['youtube'] if payload.source_mode=='SEARCH' else ['manual']}}
    await service.accounts_for(session, flow)  # Validates ownership/groups/views before saving.
    if payload.design_settings.banner:
        from app.services.creative_banners import validate_plan_banner
        banner=payload.design_settings.banner
        await validate_plan_banner(session,owner,{'bannerOverlay':banner.model_dump(mode='json',by_alias=True),
            'duration':payload.variant_settings.min_seconds})
    previous = project.settings_json or {}
    previous_sources=(previous.get('workflow') or {}).get('sourceIds',[])
    if previous_sources!=[str(value) for value in payload.source_ids]:
        previous={**previous,'assemblyOutputId':None,'assembledAssetId':None,'assemblySourceRanges':{},'assemblyError':None}
    project.name = payload.name
    project.settings_json = {**previous, 'workflowVersion': VERSION,
        'workflow': payload.model_dump(mode='json', by_alias=True), 'projectType': project_type(payload),
        'creativeFlowId': str(flow.id), 'creativeVariationEnabled': True,
        'sourceLanguage': payload.design_settings.localization.source_language,
        'publishing': {**previous.get('publishing', {}), 'minDurationSec': payload.variant_settings.min_seconds,
                       'captionTemplate': payload.publishing_settings.caption}}
    project.updated_at = utcnow()
    if payload.source_ids:
        await attach_assets(session, project, payload.source_ids, payload.rights_confirmed)
    await session.commit()
    return project


async def attach_assets(session, project, ids, rights_confirmed):
    if not rights_confirmed:
        raise Invalid('Подтвердите право использовать выбранные материалы', 'RIGHTS_CONFIRMATION_REQUIRED')
    from app.services.auto_creatives import reference_only_asset
    for position, identifier in enumerate(ids):
        asset = await session.get(MediaAsset, identifier)
        if not asset or asset.user_id != project.user_id or asset.type.value != 'video' or asset.status.value != 'ready':
            raise Invalid('Выберите готовые видео из своей медиатеки', 'INVALID_SOURCE')
        if await reference_only_asset(session, asset) and not await confirmed_provenance(session,project.user_id,asset.id):
            raise Invalid('Этот файл сохранён только как пример. Подтвердите права на найденное видео', 'REFERENCE_ONLY')
        if not await session.get(StudioProjectAsset, (project.id, asset.id)):
            session.add(StudioProjectAsset(project_id=project.id, asset_id=asset.id, position=position))
    await session.flush()


async def confirmed_provenance(session,owner,asset_id):
    from app.services.auto_creative_sources import rights,DIRECT_RIGHTS
    rows=list(await session.scalars(select(FlowSource).join(CreativeFlow,CreativeFlow.id==FlowSource.creative_flow_id).where(
        CreativeFlow.user_id==owner,FlowSource.asset_id==asset_id,FlowSource.origin=='DISCOVERED_VIDEO',
        FlowSource.usage_mode=='DIRECT_SOURCE',FlowSource.rights_confirmed.is_(True))))
    for source in rows:
        candidate=await session.get(CreativeCandidate,source.candidate_id)
        if (candidate and candidate.user_id==owner and rights(candidate) in DIRECT_RIGHTS
            and source.rights_status in DIRECT_RIGHTS and source.rights_confirmed_by==owner
            and source.rights_confirmed_at and source.metadata_json.get('candidateId')==str(candidate.id)):
            return source
    return None


async def map_flow(session, owner, flow_id):
    from app.services.auto_creatives import own_flow
    flow = await own_flow(session, owner, flow_id)
    # Serialize lazy migration so two browser tabs cannot create duplicate mappings.
    await session.execute(select(CreativeFlow.id).where(CreativeFlow.id == flow.id).with_for_update())
    projects = list(await session.scalars(select(StudioProject).where(StudioProject.user_id == owner)))
    for project in projects:
        if (project.settings_json or {}).get('creativeFlowId') == str(flow.id) and (project.settings_json or {}).get('workflowVersion'):
            return project
    workflow = workflow_from_flow(flow)
    project = StudioProject(user_id=owner, name=flow.name, description='', settings_json={
        'workflowVersion': VERSION, 'workflow': workflow.model_dump(mode='json', by_alias=True),
        'projectType': 'AUTO_FLOW', 'creativeFlowId': str(flow.id), 'legacyFlowMapping': True,
        'creativeVariationEnabled':True,'sourceLanguage':workflow.design_settings.localization.source_language,
        'publishing':{'minDurationSec':workflow.variant_settings.min_seconds,'captionTemplate':workflow.publishing_settings.caption}})
    session.add(project)
    await session.flush()
    # Child engine projects retain all outputs and settings. The mapping is additive.
    for old in projects:
        if (old.settings_json or {}).get('creativeFlowId') == str(flow.id):
            old.settings_json = {**old.settings_json, 'studioParentProjectId': str(project.id)}
            if not project.settings_json.get('overlays') and old.settings_json.get('overlays'):
                project.settings_json={**project.settings_json,'overlays':old.settings_json['overlays']}
            links=list(await session.scalars(select(StudioProjectAsset).join(MediaAsset,MediaAsset.id==StudioProjectAsset.asset_id)
                .where(StudioProjectAsset.project_id==old.id,MediaAsset.type!='video')))
            for link in links:
                if not await session.get(StudioProjectAsset,(project.id,link.asset_id)):
                    session.add(StudioProjectAsset(project_id=project.id,asset_id=link.asset_id,position=100))
                    await session.flush()
    await session.commit()
    return project


async def select_candidate(session, project, candidate_id, *, rights_confirmed=False, retry=False):
    from app.services import auto_creatives as service
    from app.services.auto_creative_sources import request_creation
    from app.schemas.auto_creatives import CandidateCreation
    flow = await require_manual_workspace(session, project)
    candidate = await session.get(CreativeCandidate, candidate_id)
    if not candidate or candidate.user_id != project.user_id:
        raise NotFound('Видео не найдено')
    item = await service.attach_idea(session, flow, candidate)
    if not item.project_id:
        item.project_id = project.id
    await session.commit()
    return await request_creation(session, flow, item, CandidateCreation(creative_flow_id=flow.id,
        rights_confirmed=rights_confirmed, retry=retry), project.user_id)


async def analyze_asset(session, project, asset):
    """Manual source bypasses search ranking, never the actual video suitability check."""
    from app.services import auto_creatives as service
    from app.services.creative_search import brief_for, brief_hash
    flow = await project_flow(session, project)
    await session.execute(select(CreativeFlow.id).where(CreativeFlow.id == flow.id).with_for_update())
    provenance=await confirmed_provenance(session,project.user_id,asset.id)
    candidate=await session.get(CreativeCandidate,provenance.candidate_id) if provenance else None
    candidate = candidate or await session.scalar(select(CreativeCandidate).where(CreativeCandidate.user_id == project.user_id,
        CreativeCandidate.provider == 'internal', CreativeCandidate.provider_reference_id == str(asset.id)))
    if not candidate:
        candidate = CreativeCandidate(user_id=project.user_id, provider='internal',
            provider_reference_id=str(asset.id), url=f'/api/studio/assets/{asset.id}/file', title=asset.filename,
            duration_seconds=round((asset.duration_ms or 0)/1000), usage_type='OWNED',
            metadata_json={'rightsStatus': 'USER_CONFIRMED', 'rightsConfirmedBy': str(project.user_id),
                           'rightsConfirmedAt': utcnow().isoformat()})
        session.add(candidate)
        await session.flush()
    item = await service.attach_idea(session, flow, candidate)
    if item.analysis_job_id:
        previous_job=await session.get(StudioMediaJob,item.analysis_job_id)
        if previous_job and previous_job.status=='failed':
            item.analysis_job_id=None
            item.data_json={**item.data_json,'revision':int(item.data_json.get('revision',0))+1}
        else:return item
    if item.stage in {'CHECKING', 'CREATING'}:
        return item
    source = await session.scalar(select(FlowSource).where(FlowSource.creative_flow_id == flow.id, FlowSource.asset_id == asset.id))
    if not source:
        source = FlowSource(creative_flow_id=flow.id, asset_id=asset.id, candidate_id=candidate.id,
            usage_type='OWNED', rights_confirmed=True, usage_mode='DIRECT_SOURCE', rights_status='USER_CONFIRMED',
            rights_confirmed_at=utcnow(), rights_confirmed_by=project.user_id, origin='USER_UPLOAD',
            metadata_json={'studioProjectId': str(project.id)})
        session.add(source)
        await session.flush()
        if provenance:
            source.usage_type=provenance.usage_type;source.origin='DISCOVERED_VIDEO';source.rights_status=provenance.rights_status
            source.rights_confirmed_at=provenance.rights_confirmed_at;source.rights_confirmed_by=provenance.rights_confirmed_by
            source.metadata_json={**source.metadata_json,'candidateId':str(candidate.id),'reusedSourceId':str(provenance.id)}
    elif source.candidate_id is None and source.origin!='DISCOVERED_VIDEO':
        source.candidate_id=candidate.id
    brief = brief_for(flow)
    gate = await session.scalar(select(VideoSuitabilityAnalysis).where(VideoSuitabilityAnalysis.creative_flow_id == flow.id,
        VideoSuitabilityAnalysis.candidate_id == candidate.id, VideoSuitabilityAnalysis.brief_hash == brief_hash(brief)))
    if not gate:
        gate = VideoSuitabilityAnalysis(creative_flow_id=flow.id, candidate_id=candidate.id,
            brief_hash=brief_hash(brief), brief_json=brief.model_dump(mode='json'), asset_id=asset.id,
            status='QUEUED', expires_at=utcnow()+timedelta(hours=24))
        session.add(gate)
        await session.flush()
    item.source_id, item.project_id = source.id, project.id
    item.stage = 'CHECKING'
    item.data_json = {**item.data_json, 'videoGateId': str(gate.id), 'studioCreationRequested': True}
    if gate.status in {'PASS','WARN'}:
        from app.services.auto_creative_search import create_when_allowed
        await create_when_allowed(session,flow,item,gate)
    elif gate.status=='REJECT':
        item.stage='REJECTED';item.error_message='Видео отклонено проверкой. Выберите другой материал.'
    else:
        if gate.status=='FAILED':
            gate.status='QUEUED';gate.attempt=(gate.attempt or 0)+1
        await service.queue_job(session, flow, 'VIDEO_ANALYSIS', item=item, key='studio-gate:'+str(gate.id)+':'+str(gate.attempt or 0))
    await session.commit()
    return item


async def generate(session, project):
    """Use the existing composition renderer when several files form the primary source."""
    from app.api.routes import studio
    from app.schemas.studio import OutputSelection
    workflow = read_workflow(project)
    flow = await require_manual_workspace(session, project)
    from app.services.auto_creatives import validate_generation
    validate_generation(flow)
    if workflow.candidate_ids:
        return await select_candidate(session,project,workflow.candidate_ids[0],rights_confirmed=workflow.rights_confirmed)
    if not workflow.source_ids:
        raise Invalid('Выберите хотя бы одно видео', 'SOURCE_REQUIRED')
    await attach_assets(session, project, workflow.source_ids, workflow.rights_confirmed)
    assets = [await session.get(MediaAsset, identifier) for identifier in workflow.source_ids]
    if workflow.source_mode=='SMART_CLIPS':
        for a in assets:
            oid=(a.metadata_json or {}).get('studioOutputId')
            clip=await session.get(StudioOutput,oid) if oid else None
            if (not clip or clip.id not in workflow.clip_output_ids or clip.project_id!=project.id
                or clip.status.value!='ready' or not (clip.metadata_json or {}).get('smartCut')):
                raise Invalid('Сначала найдите и подготовьте короткие эпизоды на шаге «Источник»','SMART_CLIPS_REQUIRED')
    if len(assets) == 1:
        return await analyze_asset(session, project, assets[0])
    state = project.settings_json or {}
    if state.get('assembledAssetId'):
        return await analyze_asset(session,project,await session.get(MediaAsset,uuid.UUID(state['assembledAssetId'])))
    if state.get('assemblyOutputId'):
        existing=await session.get(StudioOutput,state['assemblyOutputId'])
        if existing and existing.status.value in {'queued','processing','ready'}:
            return {'status': 'ASSEMBLING', 'outputId': state['assemblyOutputId']}
        state={**state,'assemblyOutputId':None,'assemblyError':None}
    blocks = [{'type': 'video', 'name': a.filename, 'sourceIds': [str(a.id)],
        'durationMin': (a.duration_ms or 0)/1000, 'durationMax': (a.duration_ms or 0)/1000,
        'sceneDetection': False, 'randomFragment': False, 'transition': 'cut', 'trimStart': 0} for a in assets]
    offset=0;ranges={}
    for a in assets:
        ranges[str(a.id)]={'start':offset,'duration':(a.duration_ms or 0)/1000};offset+=(a.duration_ms or 0)/1000
    project.settings_json = {**state, 'sourcePreparation':True,'assemblySourceRanges':ranges, 'blocks': blocks, 'output': {'count': 1, 'fitMode': 'contain'}}
    await session.flush()  # The shared queue refreshes its project before claiming outputs.
    from app.services.auto_creatives import AtomicSession
    outputs = await studio._queue_outputs(project, 1, 'source', AtomicSession(session))
    project.settings_json = {**project.settings_json, 'assemblyOutputId': outputs[0].id}
    await session.commit()
    return {'status': 'ASSEMBLING', 'outputId': outputs[0].id}


async def advance_assemblies():
    """Resume durable preparation through the existing media-job scan, not a second queue."""
    from app.db.base import SessionMaker
    async with SessionMaker() as session:
        ids=list(await session.scalars(select(StudioProject.id).where(
            StudioProject.settings_json['assemblyOutputId'].as_string().is_not(None)).limit(20)))
    for identifier in ids:
        try:
          async with SessionMaker() as session:
            project=await session.get(StudioProject,identifier)
            if not project or type(project.settings_json.get('assemblyOutputId')) is not int:continue
            from app.api.routes import studio
            from app.schemas.studio import OutputSelection
            output = await session.get(StudioOutput, project.settings_json['assemblyOutputId'])
            if not output:
                project.settings_json={**project.settings_json,'assemblyOutputId':None,'assemblyError':'Подготовленный файл удалён. Повторите создание.'}
                await session.commit()
                continue
            if output.status.value in {'queued', 'processing'}:
                continue
            state = dict(project.settings_json)
            if output.status.value != 'ready':
                project.settings_json = {**state, 'assemblyError': output.error_message or 'Не удалось собрать материалы'}
                await session.commit()
                continue
            mapped = await studio.outputs_to_media(OutputSelection(output_ids=[output.id]), SimpleNamespace(id=project.user_id), session)
            asset = await session.get(MediaAsset, uuid.UUID(mapped[0].id))
            project.settings_json = {**state, 'assemblyOutputId': None, 'assembledAssetId': str(asset.id)}
            if not await session.get(StudioProjectAsset, (project.id, asset.id)):
                session.add(StudioProjectAsset(project_id=project.id, asset_id=asset.id, position=1000))
            await session.flush()
            await analyze_asset(session, project, asset)
            await session.commit()
        except Exception:
            async with SessionMaker() as session:
                project=await session.get(StudioProject,identifier)
                if project:
                    project.settings_json={**project.settings_json,'assemblyOutputId':None,
                        'assemblyError':'Не удалось подготовить материалы. Повторите создание или выберите другие файлы.'}
                    await session.commit()


async def repeat_materials(session,flow):
    from app.services.auto_creatives import queue_job,config
    project=await session.scalar(select(StudioProject).where(StudioProject.user_id==flow.user_id,
        StudioProject.settings_json['creativeFlowId'].as_string()==str(flow.id),
        StudioProject.settings_json['workflowVersion'].as_integer().is_not(None)))
    if not project or not read_workflow(project).auto_repeat:
        return
    source=await session.scalar(select(FlowItem).where(FlowItem.creative_flow_id==flow.id,
        FlowItem.kind=='IDEA',FlowItem.stage=='SELECTED',FlowItem.source_id.is_not(None)).order_by(FlowItem.created_at.desc()).limit(1))
    if source:
        revision=int(source.data_json.get('revision',0))+1
        item=FlowItem(creative_flow_id=flow.id,dedup_key='studio-repeat:'+str(source.id)+':'+str(revision),
            kind='IDEA',stage='SELECTED',candidate_id=source.candidate_id,source_id=source.source_id,
            project_id=project.id,title=source.title,parent_id=source.id,
            data_json={**source.data_json,'revision':revision})
        session.add(item);await session.flush()
        await queue_job(session,flow,'VARIANT_PLANNING',item=item,key='studio-repeat-plan:'+str(item.id))
    flow.next_run_at=utcnow()+timedelta(hours=config(flow).discovery_settings.scan_hours)
    await session.commit()


class StudioWorkflowOrchestrator:
    save = staticmethod(save)
    generate = staticmethod(generate)
    select_candidate = staticmethod(select_candidate)
    map_flow = staticmethod(map_flow)
