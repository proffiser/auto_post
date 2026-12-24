"""Studio-facing adapters. Existing routes still own their domain operations."""
import uuid
from types import SimpleNamespace
from fastapi import APIRouter
from sqlalchemy import select
from app.api.deps import CurrentUser, SessionDep
from app.core.errors import Invalid
from app.db.models import StudioProject, StudioMediaJob, StudioProjectAsset, MediaAsset, utcnow
from app.db.auto_creative_models import FlowItem, CreativeFlow, CreativeFlowJob
from app.schemas.studio import StudioProjectOut, StudioMediaJobOut
from app.schemas.studio import CreativePatch
from app.schemas.studio_workflow import WorkflowInput, SourceSelection, WorkflowUrl, WorkflowCandidateSelection, BulkDesign, VariantEditorInput, CaptionDraftInput, ChannelProfileConfirmation, ChannelActivation
from app.schemas.auto_creatives import BatchBannerInput, BatchSubmitInput
from app.services import studio_workflow as service
from app.services.studio_workflow_contract import read_workflow

router = APIRouter(prefix='/studio', tags=['studio-workflow'])


@router.get('/flows')
async def list_flows(user:CurrentUser,session:SessionDep):
    from app.api.routes.auto_creatives import flows
    response=await flows(user,session)
    projects=list(await session.scalars(select(StudioProject).where(StudioProject.user_id==user.id,
        StudioProject.settings_json['workflowVersion'].as_integer().is_not(None))))
    one_time={(p.settings_json or {}).get('creativeFlowId') for p in projects if not read_workflow(p).auto_repeat}
    from app.services.studio_channel_profile import current
    setups={p.settings_json.get('creativeFlowId'):current(p) for p in projects if read_workflow(p).channel_profile}
    for row in response['items']:
        state=setups.get(row['id'])
        if state:row['channelSetup']={k:state.get(k) for k in ('confirmed','active','trialOnly')}
    return {**response,'items':[flow for flow in response['items'] if flow['id'] not in one_time]}


async def data(session, project, user):
    from app.services.studio_channel_profile import state_data
    from app.api.routes.studio import _asset_ids, list_outputs
    from app.api.routes.auto_creatives import items, flow_data
    flow = await service.project_flow(session, project)
    workflow = read_workflow(project,flow)
    if service.autopilot_workspace(project,flow):
        return {'project':StudioProjectOut.of(project,await _asset_ids(session,project.id)),
            'workflow':workflow.model_dump(mode='json',by_alias=True),'projectType':'AUTO_FLOW',
            'autopilotFlowId':str(flow.id),'flow':None,'items':[],'outputs':[],'jobs':[],
            'legacy':False,'assemblyError':None,'channelProfileState':None}
    rows = await items(flow.id, user, session, include_rejected=True) if flow else []
    item_rows=list(await session.scalars(select(FlowItem).where(FlowItem.creative_flow_id==flow.id))) if flow else []
    lookup={str(item.id):item for item in item_rows}
    for row in rows:
        original=lookup[row['id']]
        row.update(engineProjectId=str(original.project_id) if original.project_id else None,
            analysisJobId=str(original.analysis_job_id) if original.analysis_job_id else None,
            planIndex=original.data_json.get('planIndex'),plan=original.data_json.get('plan'))
    jobs = list(await session.scalars(select(StudioMediaJob).where(StudioMediaJob.user_id==user.id,
        (StudioMediaJob.project_id == project.id)|StudioMediaJob.id.in_([item.analysis_job_id for item in item_rows if item.analysis_job_id]))
        .order_by(StudioMediaJob.created_at.desc()).limit(50)))
    return {'project': StudioProjectOut.of(project, await _asset_ids(session, project.id)),
        'workflow': workflow.model_dump(mode='json', by_alias=True),
        'projectType': (project.settings_json or {}).get('projectType', 'ONE_TIME'),
        'flow': await flow_data(session, flow) if flow else None,
        'items': rows, 'outputs': await list_outputs(str(project.id), user, session),
        'jobs': [StudioMediaJobOut.of(job) for job in jobs],
        'legacy': not bool((project.settings_json or {}).get('workflowVersion')),
        'assemblyError': (project.settings_json or {}).get('assemblyError'),
        'channelProfileState':await state_data(session,project,flow) if flow else None}


@router.get('/projects/{project_id}/workflow')
async def get_workflow(project_id: uuid.UUID, user: CurrentUser, session: SessionDep):
    return await data(session, await service.own_project(session, user.id, project_id), user)


@router.patch('/projects/{project_id}/workflow')
async def save_workflow(project_id: uuid.UUID, payload: WorkflowInput, user: CurrentUser, session: SessionDep):
    project = await service.own_project(session, user.id, project_id, lock=True)
    return await data(session, await service.save(session, user.id, payload, project), user)


@router.post('/projects/{project_id}/channel-profile/understand')
async def understand_channel(project_id: uuid.UUID, user: CurrentUser, session: SessionDep):
    from app.services.studio_channel_profile import understand
    return await understand(session,await service.own_project(session,user.id,project_id))


@router.post('/projects/{project_id}/channel-profile/confirm')
async def confirm_channel(project_id: uuid.UUID, payload: ChannelProfileConfirmation, user: CurrentUser, session: SessionDep):
    from app.services.studio_channel_profile import confirm
    return await confirm(session,await service.own_project(session,user.id,project_id,lock=True),payload)


@router.post('/projects/{project_id}/channel-profile/trial',status_code=202)
async def trial_channel(project_id: uuid.UUID, user: CurrentUser, session: SessionDep, retry:bool=False):
    from app.services.studio_channel_profile import trial
    return await trial(session,await service.own_project(session,user.id,project_id,lock=True),retry=retry)


@router.post('/projects/{project_id}/channel-profile/activate')
async def activate_channel(project_id: uuid.UUID, payload: ChannelActivation, user: CurrentUser, session: SessionDep):
    from app.services.studio_channel_profile import activate
    return await activate(session,await service.own_project(session,user.id,project_id,lock=True),payload)


@router.post('/projects/{project_id}/variants/{item_id}/prepare-description',status_code=202)
async def prepare_description(project_id:uuid.UUID,item_id:uuid.UUID,user:CurrentUser,session:SessionDep):
    from app.services.studio_channel_jobs import queue_caption
    project=await service.own_project(session,user.id,project_id)
    item=await editable_item(session,project,item_id);flow=await service.project_flow(session,project)
    record=await queue_caption(session,flow,item,retry=True)
    if not record:raise Invalid('Выберите аккаунт и включите автоописание в настройках потока','CHANNEL_CAPTION_NOT_CONFIGURED')
    await session.commit();return record


@router.post('/projects/{project_id}/sources/library')
async def library(project_id: uuid.UUID, payload: SourceSelection, user: CurrentUser, session: SessionDep):
    project = await service.own_project(session, user.id, project_id, lock=True)
    workflow = read_workflow(project,await service.project_flow(session,project)).model_copy(update={'source_ids': payload.asset_ids,
        'rights_confirmed': payload.rights_confirmed})
    await service.save(session, user.id, workflow, project)
    return await data(session, project, user)


@router.post('/projects/{project_id}/sources/url', status_code=202)
async def source_url(project_id: uuid.UUID, payload: WorkflowUrl, user: CurrentUser, session: SessionDep):
    project = await service.own_project(session, user.id, project_id)
    await service.require_manual_workspace(session,project)
    if not payload.rights_confirmed:
        raise Invalid('Подтвердите право использовать видео', 'RIGHTS_CONFIRMATION_REQUIRED')
    from app.api.routes.studio_imports import create_import, ImportCreate
    import hashlib
    return await create_import(ImportCreate(url=payload.url, project_id=str(project.id),
        rights_confirmed=True, idempotency_key='studio-url:'+hashlib.sha256((str(project.id)+payload.url).encode()).hexdigest()), user, session)


@router.post('/projects/{project_id}/sources/search', status_code=202)
async def search(project_id: uuid.UUID, user: CurrentUser, session: SessionDep):
    project = await service.own_project(session, user.id, project_id)
    flow = await service.require_manual_workspace(session, project)
    from app.api.routes.auto_creatives import search_flow
    return await search_flow(flow.id, user, session)


@router.get('/projects/{project_id}/source-candidates')
async def candidates(project_id: uuid.UUID, user: CurrentUser, session: SessionDep):
    project = await service.own_project(session, user.id, project_id)
    from app.api.routes.auto_creatives import items
    flow = await service.require_manual_workspace(session, project)
    return [row for row in await items(flow.id, user, session, include_rejected=True) if row['kind'] == 'IDEA']


@router.post('/projects/{project_id}/source-candidates/{candidate_id}/select', status_code=202)
async def select_candidate(project_id: uuid.UUID, candidate_id: uuid.UUID, payload: WorkflowCandidateSelection,
                           user: CurrentUser, session: SessionDep):
    project = await service.own_project(session, user.id, project_id)
    return await service.select_candidate(session, project, candidate_id, rights_confirmed=payload.rights_confirmed, retry=payload.retry)


@router.post('/projects/{project_id}/variants/generate', status_code=202)
async def generate(project_id: uuid.UUID, user: CurrentUser, session: SessionDep):
    project = await service.own_project(session, user.id, project_id, lock=True)
    result = await service.generate(session, project)
    return {'status': result.stage, 'itemId': str(result.id)} if isinstance(result, FlowItem) else result


@router.post('/projects/{project_id}/variants/bulk-style', status_code=202)
async def bulk_style(project_id: uuid.UUID, payload: BulkDesign, user: CurrentUser, session: SessionDep):
    project = await service.own_project(session, user.id, project_id)
    from app.services.auto_creative_batch import apply_banner
    flow = await service.project_flow(session, project)
    result=await apply_banner(session, user.id, flow.id, BatchBannerInput(item_ids=payload.item_ids,
        banner=payload.design.banner), design=payload.design)
    workflow=read_workflow(project,flow).model_copy(update={'design_settings':payload.design})
    project.settings_json={**project.settings_json,'workflow':workflow.model_dump(mode='json',by_alias=True)}
    await session.commit()
    return result


@router.post('/projects/{project_id}/schedule', status_code=202)
async def schedule(project_id: uuid.UUID, payload: BatchSubmitInput, user: CurrentUser, session: SessionDep):
    project = await service.own_project(session, user.id, project_id)
    flow = await service.project_flow(session, project)
    from app.services.auto_creative_batch import submit
    return await submit(session, user.id, flow.id, payload)


async def editable_item(session,project,item_id):
    flow=await service.project_flow(session,project)
    item=await session.scalar(select(FlowItem).where(FlowItem.id==item_id,FlowItem.creative_flow_id==flow.id))
    if not item or item.kind!='VARIANT':
        from app.core.errors import NotFound
        raise NotFound('Вариант не найден')
    return item


@router.post('/projects/{project_id}/variants/{item_id}/caption-draft')
async def caption_draft(project_id: uuid.UUID, item_id: uuid.UUID, payload: CaptionDraftInput, user: CurrentUser, session: SessionDep):
    project = await service.own_project(session, user.id, project_id)
    item = await editable_item(session, project, item_id)
    flow = await service.project_flow(session, project)
    from app.services.studio_caption import generate
    return await generate(session, user.id, flow, item, payload)


@router.get('/projects/{project_id}/variants/{item_id}/editor')
async def variant_editor(project_id:uuid.UUID,item_id:uuid.UUID,user:CurrentUser,session:SessionDep):
    project=await service.own_project(session,user.id,project_id)
    item=await editable_item(session,project,item_id)
    job=await session.get(StudioMediaJob,item.analysis_job_id)
    return {'plan':item.data_json['plan'],'job':StudioMediaJobOut.of(job),'engineProjectId':str(item.project_id),
        'previewUrl':f'/api/studio/outputs/{item.preview_output_id}/file' if item.preview_output_id else None}


@router.put('/projects/{project_id}/variants/{item_id}/editor')
async def save_editor_settings(project_id:uuid.UUID,item_id:uuid.UUID,payload:VariantEditorInput,user:CurrentUser,session:SessionDep):
    project=await service.own_project(session,user.id,project_id)
    item=await editable_item(session,project,item_id)
    engine_project=await session.get(StudioProject,item.project_id)
    plan=item.data_json['plan']
    settings=payload.settings
    if set(settings)-{'blocks','audio','overlays','output','publishing','importAnalysis'}:
        raise Invalid('Редактор получил неизвестные настройки','INVALID_EDITOR_SETTINGS')
    from app.services.studio_render import _validate,_sources
    _validate(settings,await _sources(session,engine_project))
    spans=[]
    source_ranges=(engine_project.settings_json or {}).get('assemblySourceRanges',{})
    for block in settings.get('blocks',[]):
        ids=block.get('sourceIds') or []
        if len(ids)!=1:
            raise Invalid('Для сцены выберите один исходник','INVALID_EDITOR_SOURCE')
        offset=0
        if ids[0]!=plan['assetId']:
            if ids[0] not in source_ranges:
                raise Invalid('Этот материал не входит в проанализированный набор. Добавьте его на шаге «Источник» и создайте варианты заново','SOURCE_REANALYSIS_REQUIRED')
            offset=source_ranges[ids[0]]['start']
        start=offset+float(block.get('trimStart',0))
        end=start+float(block['durationMax'])
        old=next((span for span in plan['segments'] if abs(span['start']-start)<.002 and abs(span['end']-end)<.002),{})
        span={**old,'start':start,'end':end,'transition':block.get('transition','cut')}
        if not old and plan.get('narrative'):
            units=[unit for unit in plan['narrative']['units'] if unit['start']>=start-.002 and unit['end']<=end+.002]
            span.update(unitIds=[unit['id'] for unit in units],sceneIds=list(dict.fromkeys(sid for unit in units for sid in unit.get('sceneIds',[]))))
        spans.append(span)
    from app.services.auto_creatives import AtomicSession
    await patch_variant_editor(project_id,item_id,CreativePatch(segments=spans),user,AtomicSession(session))
    job=await session.get(StudioMediaJob,item.analysis_job_id)
    plans=[dict(p) for p in job.result_json['plans']]
    current=next(p for p in plans if p['variantId']==str(item.variant_id))
    audio=dict(settings.get('audio',{}))
    audio['subtitleSegments']=current.get('subtitleSegments') or []
    if str(audio.get('voiceoverText') or '').strip():audio['subtitleSegments']=[]
    current['captionStyle']={'Крупные белые':'MINIMAL','Жёлтые с обводкой':'BOLD','Плашка снизу':'BOXED'}.get(audio.get('subtitlesStyle'),current.get('captionStyle','BOLD'))
    if plan.get('flowAudio') and not audio.get('voiceoverText'):
        audio.pop('voiceoverAssetId',None);audio.pop('voiceoverEnabled',None)
    current['studioEditorSettings']={'audio':audio,'overlays':settings.get('overlays',[]),'blocks':settings['blocks']}
    current['flowPrepared']=False
    current.pop('flowAudio',None)
    job.result_json={**job.result_json,'plans':plans}
    from app.db.models import CreativeVariant
    variant=await session.get(CreativeVariant,item.variant_id);variant.plan_json=current
    item.data_json={**item.data_json,'plan':current}
    await session.commit()
    return {'status':'CREATING'}


@router.patch('/projects/{project_id}/variants/{item_id}/editor')
async def patch_variant_editor(project_id:uuid.UUID,item_id:uuid.UUID,payload:CreativePatch,user:CurrentUser,session:SessionDep):
    project=await service.own_project(session,user.id,project_id)
    item=await editable_item(session,project,item_id)
    if item.stage not in {'REVIEW','NEEDS_ATTENTION','READY_TO_PUBLISH'}:
        raise Invalid('Дождитесь завершения текущего шага','ITEM_NOT_EDITABLE')
    from app.db.auto_creative_models import CreativeDistribution
    if await session.scalar(select(CreativeDistribution.id).where(CreativeDistribution.item_id==item.id)):
        raise Invalid('Уже отправленный ролик нельзя изменить','ALREADY_DISTRIBUTED')
    from app.api.routes.studio import patch_creative_plan
    await patch_creative_plan(str(item.project_id),str(item.analysis_job_id),item.data_json['planIndex'],payload,user,session)
    job=await session.get(StudioMediaJob,item.analysis_job_id)
    plan=next(p for p in job.result_json['plans'] if p['variantId']==str(item.variant_id))
    item.data_json={**{key:value for key,value in item.data_json.items() if key not in {'scheduleAfterRender','distributionSnapshot','singlePublication'}},'plan':plan}
    item.stage='CREATING';item.preview_output_id=None;item.output_id=None;item.approved_at=None;item.qa_json={};item.error_message=None
    await session.commit()
    return {'status':'CREATING'}


@router.post('/projects/{project_id}/convert-to-flow')
async def convert_to_flow(project_id: uuid.UUID, user: CurrentUser, session: SessionDep):
    project = await service.own_project(session, user.id, project_id)
    workflow = read_workflow(project,await service.project_flow(session,project)).model_copy(update={'auto_repeat': True})
    if workflow.source_mode != 'SEARCH' and not workflow.source_ids:
        raise Invalid('Выберите постоянный источник материалов', 'SOURCE_REQUIRED')
    await service.save(session, user.id, workflow, project)
    flow = await service.project_flow(session, project)
    has_work=await session.scalar(select(FlowItem.id).where(FlowItem.creative_flow_id==flow.id).limit(1))
    from datetime import timedelta
    from app.services.auto_creatives import config
    flow.next_run_at = utcnow()+timedelta(hours=config(flow).discovery_settings.scan_hours) if has_work else utcnow()
    await session.commit()
    return await data(session, project, user)


@router.post('/flows/{flow_id}/project')
async def flow_project(flow_id: uuid.UUID, user: CurrentUser, session: SessionDep):
    return {'projectId': str((await service.map_flow(session, user.id, flow_id)).id)}


@router.get('/projects/{project_id}/performance')
async def performance(project_id: uuid.UUID, user: CurrentUser, session: SessionDep):
    project = await service.own_project(session, user.id, project_id)
    flow = await service.project_flow(session, project)
    if flow:
        from app.api.routes.auto_creatives import performance as flow_performance
        return await flow_performance(flow.id, user, session)
    from app.api.routes.studio import creative_performance
    return {'legacy': await creative_performance(str(project.id), user, session)}
