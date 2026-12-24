"""Facade acceptance: ownership, no duplicate engines, durable Gate and old IDs."""
from copy import deepcopy
from uuid import UUID
from unittest.mock import AsyncMock
import pytest
from sqlalchemy import select, func
from app.db.base import SessionMaker
from app.db.models import User, MediaAsset, StudioProject, StudioProjectAsset, StudioMediaJob
from app.db.auto_creative_models import CreativeFlow, FlowItem, CreativeFlowJob, VideoSuitabilityAnalysis
from app.core.config import settings
from app.services import studio_workflow as service
from app.services.studio_workflow_contract import flow_input
from app.schemas.studio_workflow import WorkflowInput


async def create(client, **changes):
    response=await client.post('/studio/projects',json={'name':'Unified fixture','workflow':{'name':'Unified fixture',**changes}})
    assert response.status_code==201,response.text
    return response.json()['id']


async def asset():
    async with SessionMaker() as session:
        owner=await session.scalar(select(User))
        row=MediaAsset(user_id=owner.id,type='video',status='ready',source_path='test/workflow.mp4',
            filename='workflow.mp4',mime_type='video/mp4',size_bytes=1000,duration_ms=64000,width=1080,height=1920)
        session.add(row);await session.commit();return row.id


async def test_one_project_uses_one_existing_flow_and_defaults_are_safe(auth_client):
    pid=await create(auth_client)
    result=(await auth_client.get(f'/studio/projects/{pid}/workflow')).json()
    assert result['project']['id']==pid
    assert result['workflow']['approvalMode']=='ASSISTED'
    assert not result['workflow']['autoRepeat']
    assert result['workflow']['publishMode']=='CREATE_ONLY'
    assert result['workflow']['variantSettings']['variants']==5
    assert result['flow']['generationSettings']['semanticAnalysis'] is True
    assert result['flow']['executionMode']=='MANUAL'
    assert result['items']==[]
    async with SessionMaker() as s:
        assert await s.scalar(select(func.count()).select_from(StudioProject))==1
        assert await s.scalar(select(func.count()).select_from(CreativeFlow))==1


@pytest.mark.parametrize('count',[3,5,10])
async def test_variant_counts_are_supported_by_shared_contract(auth_client,count):
    pid=await create(auth_client,variantSettings={'variants':count})
    result=(await auth_client.get(f'/studio/projects/{pid}/workflow')).json()
    assert result['flow']['generationSettings']['variants']==count


async def test_manual_source_requires_rights_and_cannot_skip_actual_gate(auth_client,monkeypatch):
    aid=await asset()
    response=await auth_client.post('/studio/projects',json={'name':'Rights','workflow':{'sourceIds':[str(aid)]}})
    assert response.status_code==422 and response.json()['code']=='RIGHTS_CONFIRMATION_REQUIRED'
    pid=await create(auth_client,sourceIds=[str(aid)],rightsConfirmed=True)
    monkeypatch.setattr(settings,'creative_text_api_key','synthetic-model-key')
    for _ in range(2):
        response=await auth_client.post(f'/studio/projects/{pid}/variants/generate')
        assert response.status_code==202,response.text
    async with SessionMaker() as s:
        assert await s.scalar(select(func.count()).select_from(VideoSuitabilityAnalysis))==1
        assert await s.scalar(select(func.count()).select_from(StudioMediaJob))==0
        assert await s.scalar(select(func.count()).select_from(CreativeFlowJob))==1
        row=await s.scalar(select(FlowItem))
        assert str(row.project_id)==pid and row.stage=='CHECKING'
        assert row.source_id is not None


async def test_rejected_gate_never_reaches_variant_planning(auth_client):
    pid=await create(auth_client)
    async with SessionMaker() as s:
        p=await s.get(StudioProject,UUID(pid));flow=await service.project_flow(s,p)
        item=FlowItem(creative_flow_id=flow.id,dedup_key='test-reject',kind='IDEA',stage='REJECTED',
            source_id=None,data_json={'studioCreationRequested':True})
        s.add(item);await s.flush()
        from app.services.auto_creative_search import create_when_allowed
        from types import SimpleNamespace
        await create_when_allowed(s,flow,item,SimpleNamespace(status='REJECT'))
        assert await s.scalar(select(func.count()).select_from(CreativeFlowJob))==0


async def test_mapping_old_flow_is_idempotent_and_preserves_settings(auth_client):
    response=await auth_client.post('/auto-creatives/flows',json={'name':'Old flow'})
    assert response.status_code==201
    fid=response.json()['id']
    async with SessionMaker() as s:
        original=deepcopy((await s.get(CreativeFlow,UUID(fid))).settings_json)
    one=await auth_client.post(f'/studio/flows/{fid}/project')
    two=await auth_client.post(f'/studio/flows/{fid}/project')
    assert one.status_code==two.status_code==200 and one.json()==two.json()
    async with SessionMaker() as s:
        assert (await s.get(CreativeFlow,UUID(fid))).settings_json==original
        assert await s.scalar(select(func.count()).select_from(StudioProject))==1


async def test_legacy_project_is_read_without_rewriting_or_discarding_files(auth_client):
    aid=await asset()
    created=await auth_client.post('/studio/projects',json={'name':'Legacy','assetIds':[str(aid)],'settingsJson':{'legacyUnknown':{'keep':True}}})
    pid=created.json()['id']
    response=await auth_client.get(f'/studio/projects/{pid}/workflow')
    assert response.status_code==200,response.text
    assert response.json()['legacy'] is True
    assert response.json()['project']['assetIds']==[str(aid)]
    assert response.json()['project']['settingsJson']=={'legacyUnknown':{'keep':True}}


async def test_auto_is_rejected_when_not_enabled(auth_client):
    response=await auth_client.post('/studio/projects',json={'name':'Unsafe','workflow':{'approvalMode':'AUTO'}})
    assert response.status_code==422 and response.json()['code']=='AUTO_NOT_ENABLED'


async def test_foreign_project_and_flow_mapping_are_inaccessible(auth_client,client):
    pid=await create(auth_client)
    fid=(await auth_client.get(f'/studio/projects/{pid}/workflow')).json()['flow']['id']
    await client.post('/auth/logout')
    await client.post('/auth/register',json={'name':'Other','email':'other-workflow@example.com','password':'Secret123!'})
    assert (await client.get(f'/studio/projects/{pid}/workflow')).status_code==404
    assert (await client.post(f'/studio/flows/{fid}/project')).status_code==404


async def test_bulk_design_updates_only_selected_invalidates_approval(auth_client,monkeypatch):
    from test_auto_creative_batch import fixture
    from app.services.auto_creative_batch import apply_banner
    from app.schemas.auto_creatives import BatchBannerInput
    from app.schemas.studio_workflow import DesignSettings
    d=await fixture(auth_client,monkeypatch)
    async with SessionMaker() as s:
        owner=await s.scalar(select(User))
        before=deepcopy((await s.get(FlowItem,d['items'][2])).data_json)
        await apply_banner(s,owner.id,d['flow'],BatchBannerInput(item_ids=d['items'][:2]),
            design=DesignSettings(caption_style='MINIMAL',cta='Смотреть дальше'))
        for identifier in d['items'][:2]:
            item=await s.get(FlowItem,identifier)
            assert item.data_json['plan']['captionStyle']=='MINIMAL'
            assert item.data_json['plan']['ctaText']=='Смотреть дальше'
            assert not item.approved_at and not item.preview_output_id
            assert item.stage=='CREATING'
        assert (await s.get(FlowItem,d['items'][2])).data_json==before


async def test_passed_manual_source_uses_same_project_existing_engine_and_mandatory_ai(auth_client,monkeypatch):
    from app.services import auto_creatives
    from app.api.routes import studio
    monkeypatch.setattr(studio,'enqueue',AsyncMock())
    from app.services.auto_creative_search import create_when_allowed
    aid=await asset();pid=await create(auth_client,sourceIds=[str(aid)],rightsConfirmed=True,variantSettings={'preset':'RESULT_FIRST'})
    monkeypatch.setattr(settings,'creative_text_api_key','synthetic-model-key')
    await auth_client.post(f'/studio/projects/{pid}/variants/generate')
    async with SessionMaker() as s:
        project=await s.get(StudioProject,UUID(pid));flow=await service.project_flow(s,project)
        item=await s.scalar(select(FlowItem).where(FlowItem.creative_flow_id==flow.id))
        gate=await s.scalar(select(VideoSuitabilityAnalysis).where(VideoSuitabilityAnalysis.creative_flow_id==flow.id))
        gate.status='PASS';gate.result_json={'decision':'PASS','video_analyzed':True,'sampling_complete':True,'checksum':'fixture-file-checksum'}
        item.data_json={**item.data_json,'videoGate':gate.result_json}
        await create_when_allowed(s,flow,item,gate);await s.commit()
        await auto_creatives.plan_item(s,flow,item)
        job=await s.get(StudioMediaJob,item.analysis_job_id)
        assert job.project_id==project.id
        assert job.payload_json['semanticAnalysis'] is True
        assert job.payload_json['sourceCandidateId']==str(item.candidate_id)
        assert not job.payload_json.get('referenceId')
        assert job.payload_json['variationMode']=='BALANCED'
        assert job.payload_json['strategies'][0]=='RESULT_FIRST'
        assert job.payload_json['count']==5
        assert await s.scalar(select(func.count()).select_from(StudioProject))==1


async def test_one_time_search_is_not_repeated_by_scanner(auth_client,monkeypatch):
    from app.services import auto_creatives
    from app.db.models import utcnow
    pid=await create(auth_client,sourceMode='SEARCH',searchBrief={'topicDescription':'Игровые реакции'})
    monkeypatch.setattr(auto_creatives,'enqueue',AsyncMock())
    async with SessionMaker() as s:
        project=await s.get(StudioProject,UUID(pid));flow=await service.project_flow(s,project)
        flow.next_run_at=utcnow();await s.commit()
    await auto_creatives.scan_flows()
    async with SessionMaker() as s:
        assert await s.scalar(select(func.count()).select_from(CreativeFlowJob).where(CreativeFlowJob.stage=='DISCOVERY'))==0


async def test_migration_preserves_ten_flows_projects_jobs_and_outputs(auth_client):
    from app.db.models import StudioOutput
    from app.services.studio_workflow_migration import migrate
    from app.services.storage import storage
    async with SessionMaker() as s:
        owner=await s.scalar(select(User));originals=[]
        for i in range(10):
            flow=CreativeFlow(user_id=owner.id,name=f'Legacy flow {i}',settings_json={})
            project=StudioProject(user_id=owner.id,name=f'Legacy project {i}',settings_json={'custom':i})
            s.add_all([flow,project]);await s.flush()
            path=f'test/migration-output-{i}.mp4';target=storage.path(path);target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(b'preserve-existing-file')
            output=StudioOutput(project_id=project.id,variant_number=1,kind='preview',status='ready',output_path=path,metadata_json={'original':i})
            job=StudioMediaJob(project_id=project.id,user_id=owner.id,kind='creative_analysis',status='ready',payload_json={},result_json={'keep':i})
            s.add_all([output,job]);await s.flush();originals.append((project.id,output.id,job.id,path))
        await s.commit()
        before=await migrate(s)
        assert before['mode']=='dry-run' and before['mapped']==10
        assert await s.scalar(select(func.count()).select_from(StudioProject))==10
        result=await migrate(s,apply=True)
        assert result['mapped']==10 and result['existingCountsPreserved']
        again=await migrate(s,apply=True)
        assert again['mapped']==0 and again['skipped']==10
        for project_id,output_id,job_id,path in originals:
            assert (await s.get(StudioProject,project_id)).settings_json=={'custom':originals.index((project_id,output_id,job_id,path))}
            assert (await s.get(StudioOutput,output_id)).output_path==path
            assert (await s.get(StudioMediaJob,job_id)).status=='ready'
            assert storage.path(path).read_bytes()==b'preserve-existing-file'


async def test_existing_editor_targets_one_variant_and_rebuilds_caption_times(auth_client,monkeypatch):
    from test_auto_creative_batch import fixture
    d=await fixture(auth_client,monkeypatch)
    async with SessionMaker() as s:
        item=await s.get(FlowItem,d['items'][0]);pid=item.project_id
        plan=item.data_json['plan']
        before=deepcopy((await s.get(FlowItem,d['items'][1])).data_json)
        aid=plan['assetId']
    payload={'settings':{'blocks':[{'type':'video','name':'Scene','sourceIds':[aid],
        'durationMin':p['end']-p['start'],'durationMax':p['end']-p['start'],'trimStart':p['start'],
        'randomFragment':False,'transition':'cut'} for p in plan['segments']],
        'audio':{'subtitlesEnabled':True,'subtitlesStyle':'Жёлтые с обводкой','subtitleSegments':[{'start':0,'end':99,'text':'Old stale captions'}]},
        'overlays':[],'output':{'count':1},'publishing':{'minDurationSec':10}}}
    r=await auth_client.put(f"/studio/projects/{pid}/variants/{d['items'][0]}/editor",json=payload)
    assert r.status_code==200,r.text
    async with SessionMaker() as s:
        current=await s.get(FlowItem,d['items'][0])
        assert current.stage=='CREATING' and current.preview_output_id is None and not current.approved_at
        saved=current.data_json['plan']
        assert saved['studioEditorSettings']['audio']['subtitleSegments']==saved.get('subtitleSegments',[])
        assert not saved['flowPrepared']
        assert (await s.get(FlowItem,d['items'][1])).data_json==before


async def test_bulk_caption_edit_does_not_duplicate_baked_captions(auth_client,monkeypatch):
    from test_auto_creative_batch import fixture
    from app.services.auto_creative_batch import apply_banner
    from app.schemas.auto_creatives import BatchBannerInput
    from app.schemas.studio_workflow import DesignSettings
    d=await fixture(auth_client,monkeypatch)
    async with SessionMaker() as s:
        item=await s.get(FlowItem,d['items'][0]);job=await s.get(StudioMediaJob,item.analysis_job_id)
        plans=deepcopy(job.result_json['plans']);plans[0]['sourceHasBakedCaptions']=True
        job.result_json={**job.result_json,'plans':plans};await s.commit()
        await apply_banner(s,d['owner'],d['flow'],BatchBannerInput(item_ids=[d['items'][0]]),design=DesignSettings())
        assert not (await s.get(FlowItem,d['items'][0])).data_json['plan']['subtitles']


async def test_editor_keeps_grounded_phrase_ids_and_silent_visual_opening(auth_client,monkeypatch):
    from test_auto_creative_batch import fixture
    from test_narrative_continuity import narrative_fixture
    from app.services.creative_diversity import build_diverse_plans,assert_narrative
    d=await fixture(auth_client,monkeypatch)
    async with SessionMaker() as s:
        item=await s.get(FlowItem,d['items'][0]);job=await s.get(StudioMediaJob,item.analysis_job_id)
        catalog,story=narrative_fixture()
        plan=build_diverse_plans(catalog,[],32,count=5,minimum=15,maximum=30,asset_id=item.data_json['plan']['assetId'],narrative=story)[0]
        plan.update(variantId=str(item.variant_id),flowPrepared=True)
        job.result_json={**job.result_json,'plans':[plan,*job.result_json['plans'][1:]]}
        item.data_json={**item.data_json,'plan':plan};pid=item.project_id;await s.commit()
    blocks=[{'type':'video','name':'Phrase','sourceIds':[plan['assetId']],'trimStart':span['start'],
        'durationMin':span['end']-span['start'],'durationMax':span['end']-span['start'],'randomFragment':False,'transition':'cut'} for span in plan['segments']]
    r=await auth_client.put(f"/studio/projects/{pid}/variants/{d['items'][0]}/editor",json={'settings':{'blocks':blocks,
        'audio':{},'overlays':[],'output':{'count':1},'publishing':{'minDurationSec':10}}})
    assert r.status_code==200,r.text
    async with SessionMaker() as s:
        updated=(await s.get(FlowItem,d['items'][0])).data_json['plan']
        assert_narrative(updated)
        assert updated['segments'][0]['originalAudioVolume']==plan['segments'][0]['originalAudioVolume']
        assert [span.get('unitIds',[]) for span in updated['segments']]==[span.get('unitIds',[]) for span in plan['segments']]


@pytest.mark.real_ffmpeg
async def test_three_sources_assemble_in_existing_renderer_and_are_not_publishable_before_gate(auth_client,monkeypatch,tmp_path):
    import subprocess
    from app.services import ffmpeg as ff,studio_render
    from app.services.storage import storage
    from app.api.routes import studio
    from app.db.models import StudioOutput,Video
    if not ff.ffmpeg_available():pytest.skip('ffmpeg unavailable')
    monkeypatch.setattr(studio,'enqueue',AsyncMock())
    monkeypatch.setattr(settings,'creative_text_api_key','synthetic-model-key')
    ids=[]
    async with SessionMaker() as s:
        owner=await s.scalar(select(User))
        for i,color in enumerate(['red','green','blue']):
            key=f'test/assemble-{i}.mp4';target=storage.path(key);target.parent.mkdir(parents=True,exist_ok=True)
            subprocess.run([ff.ffmpeg_bin(),'-v','error','-f','lavfi','-i',f'color={color}:s=160x284:r=10:d=6',
                '-f','lavfi','-i',f'sine=frequency={300+i*200}:duration=6','-c:v','libx264','-preset','ultrafast',
                '-c:a','aac','-shortest','-y',str(target)],check=True,capture_output=True,timeout=30)
            row=MediaAsset(user_id=owner.id,type='video',status='ready',source_path=key,filename=f'part-{i}.mp4',
                mime_type='video/mp4',size_bytes=target.stat().st_size,duration_ms=6000,width=160,height=284)
            s.add(row);await s.flush();ids.append(str(row.id))
        await s.commit()
    pid=await create(auth_client,sourceMode='MULTI_SOURCE',sourceIds=ids,rightsConfirmed=True)
    queued=await auth_client.post(f'/studio/projects/{pid}/variants/generate')
    assert queued.status_code==202,queued.text
    oid=queued.json()['outputId']
    again=await auth_client.post(f'/studio/projects/{pid}/variants/generate')
    assert again.status_code==202 and again.json()['outputId']==oid
    await studio_render._render_one(oid)
    async with SessionMaker() as s:
        output=await s.get(StudioOutput,oid)
        assert output.status.value=='ready',output.error_message
        assert output.kind=='source' and output.video_id is None
        assert await s.scalar(select(func.count()).select_from(Video))==0
        probe=await ff.probe(storage.path(output.output_path))
        assert probe.has_video and probe.has_audio and abs(probe.duration-18)<.2
        assert len(output.metadata_json['segments'])==3
    await service.advance_assemblies()
    async with SessionMaker() as s:
        project=await s.get(StudioProject,UUID(pid))
        derived=await s.get(MediaAsset,UUID(project.settings_json['assembledAssetId']))
        assert derived.metadata_json['studioOutputId']==oid
        assert len(project.settings_json['assemblySourceRanges'])==3
        assert await s.scalar(select(func.count()).select_from(StudioProject))==1
        assert await s.scalar(select(func.count()).select_from(Video))==0
        assert (await s.scalar(select(FlowItem))).stage=='CHECKING'


async def test_smart_clips_cannot_silently_process_the_uncut_long_source(auth_client,monkeypatch):
    aid=await asset();pid=await create(auth_client,sourceMode='SMART_CLIPS',sourceIds=[str(aid)],rightsConfirmed=True)
    monkeypatch.setattr(settings,'creative_text_api_key','synthetic-model-key')
    response=await auth_client.post(f'/studio/projects/{pid}/variants/generate')
    assert response.status_code==422 and response.json()['code']=='SMART_CLIPS_REQUIRED'


async def test_legacy_flow_metadata_and_search_interval_survive_new_ui(auth_client):
    pid=await create(auth_client,vertical='gambling',responsibleText='18+. Играйте ответственно.',
        allowedGeos=['GB'],searchIntervalHours=12)
    async with SessionMaker() as s:
        project=await s.get(StudioProject,UUID(pid));raw=dict(project.settings_json['workflow'])
        for key in ['vertical','responsibleText','allowedGeos','searchIntervalHours']:raw.pop(key,None)
        project.settings_json={**project.settings_json,'workflow':raw};await s.commit()
    result=(await auth_client.get(f'/studio/projects/{pid}/workflow')).json()
    assert result['workflow']['vertical']=='gambling'
    assert result['workflow']['responsibleText']=='18+. Играйте ответственно.'
    assert result['workflow']['allowedGeos']==['GB']
    assert result['workflow']['searchIntervalHours']==12


async def test_missing_preparation_file_does_not_block_other_media_jobs(auth_client,monkeypatch):
    from app.db.models import StudioOutput
    from app.services import studio_media
    pid=await create(auth_client)
    async with SessionMaker() as s:
        project=await s.get(StudioProject,UUID(pid))
        output=StudioOutput(project_id=project.id,variant_number=1,kind='source',status='ready',output_path='test/missing-assembly.mp4')
        s.add(output);await s.flush();project.settings_json={**project.settings_json,'assemblyOutputId':output.id}
        job=StudioMediaJob(user_id=project.user_id,project_id=project.id,kind='transcript',status='queued',payload_json={},result_json={})
        s.add(job);await s.commit();jid=job.id
    queued=AsyncMock();monkeypatch.setattr(studio_media,'enqueue',queued)
    assert await studio_media.scan_pending_media()==1
    queued.assert_awaited_once_with('studio_media',job_id=str(jid))
    async with SessionMaker() as s:
        project=await s.get(StudioProject,UUID(pid))
        assert project.settings_json['assemblyOutputId'] is None
        assert project.settings_json['assemblyError']
