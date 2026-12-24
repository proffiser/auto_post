"""The discovered file itself must reach the shared analyzer and preview renderer."""
import hashlib
import shutil
import subprocess
from types import SimpleNamespace
from uuid import UUID
from unittest.mock import AsyncMock
import pytest
from sqlalchemy import select, func
from app.db.base import SessionMaker
from app.db.models import (User, CreativeCandidate, CreativeDNA, CreativeSource, CreativeVariant, ImportJob, StudioAssetType, StudioAssetStatus,
    ImportStatus, MediaAsset, StudioMediaJob, StudioOutput, Post)
from app.db.auto_creative_models import CreativeFlow, FlowItem, FlowSource, CreativeFlowJob, DownloadSourceJob, SourceScene
from app.services import auto_creatives as service, auto_creative_sources as sources
from app.services import studio_import, studio_media, studio_render, ffmpeg as ff
from app.services.storage import storage
from app.api.routes import studio


@pytest.mark.parametrize('previous_status',['failed','processing','ready'])
async def test_retry_after_source_download_uses_analysis_state(auth_client,monkeypatch,previous_status):
    from app.db.models import StudioProject
    from unittest.mock import AsyncMock
    fid,cid,iid,owner=await seed(auth_client,'OWNED')
    usable=AsyncMock(return_value=(None,None));monkeypatch.setattr(service,'usable_source',usable)
    async with SessionMaker() as s:
        project=StudioProject(user_id=owner,name='Retry montage');s.add(project);await s.flush()
        old=StudioMediaJob(user_id=owner,project_id=project.id,kind='creative_analysis',status=previous_status,
            payload_json={'count':5},result_json={},error_message='Previous planning failure' if previous_status=='failed' else None)
        s.add(old);await s.flush();old_id=old.id
        item=await s.get(FlowItem,iid);item.project_id=project.id;item.analysis_job_id=old.id
        item.stage='NEEDS_ATTENTION' if previous_status=='failed' else 'CREATING';item.error_message=old.error_message
        op=DownloadSourceJob(creative_flow_id=fid,candidate_id=cid,item_id=iid,provider='youtube',source_url='https://www.youtube.com/watch?v=abcdefghijk',status='COMPLETED',attempt=1)
        s.add(op);await s.commit();op_id=op.id
    unchanged=await start(auth_client,fid,cid)
    assert unchanged.status_code==202
    assert unchanged.json()['status']==('FAILED' if previous_status=='failed' else 'PREVIEW_RENDER' if previous_status=='ready' else 'ANALYZING')
    retry=await start(auth_client,fid,cid,retry=True)
    assert retry.status_code==202,retry.text
    assert retry.json()['operation_id']==str(op_id) and retry.json()['manual_upload_required'] is False
    again=await start(auth_client,fid,cid,retry=True)
    assert again.status_code==202
    async with SessionMaker() as s:
        item=await s.get(FlowItem,iid);op=await s.get(DownloadSourceJob,op_id);old=await s.get(StudioMediaJob,old_id)
        assert old.status==previous_status and op.status=='COMPLETED' and op.attempt==1
        assert await s.scalar(select(func.count()).select_from(ImportJob))==0
        queued=list(await s.scalars(select(CreativeFlowJob).where(CreativeFlowJob.stage=='VARIANT_PLANNING')))
        if previous_status=='failed':
            assert retry.json()['status']=='ANALYZING' and retry.json()['error_message'] is None
            assert item.analysis_job_id is None and item.stage=='SELECTED' and item.error_message is None
            assert item.data_json['analysisAttempts']==[{'jobId':str(old_id),'status':'failed','error':'Previous planning failure'}]
            assert len(queued)==1 and queued[0].entity_id==iid
            assert old.error_message=='Previous planning failure'
            usable.assert_awaited_once()
        else:
            assert item.analysis_job_id==old_id and len(queued)==0
            usable.assert_not_awaited()


async def test_operation_tracks_current_analysis_without_old_version_errors(auth_client):
    from app.db.models import StudioProject,StudioOutputStatus
    fid,cid,iid,owner=await seed(auth_client,'OWNED')
    async with SessionMaker() as s:
        project=StudioProject(user_id=owner,name='Current narrative revision');s.add(project);await s.flush()
        old=StudioMediaJob(user_id=owner,project_id=project.id,kind='creative_analysis',status='ready',payload_json={'count':5},result_json={'plans':[{}]*5})
        current=StudioMediaJob(user_id=owner,project_id=project.id,kind='creative_analysis',status='ready',payload_json={'count':5},result_json={'plans':[{}]*5})
        s.add_all([old,current]);await s.flush()
        item=await s.get(FlowItem,iid);item.analysis_job_id=current.id
        op=DownloadSourceJob(creative_flow_id=fid,candidate_id=cid,item_id=iid,provider='youtube',
            source_url='https://www.youtube.com/watch?v=abcdefghijk',status='COMPLETED')
        s.add(op)
        for index in range(5):
            output=StudioOutput(project_id=project.id,variant_number=index+1,kind='preview',status=StudioOutputStatus.ready,output_path='fixture.mp4')
            s.add(output);await s.flush()
            s.add(FlowItem(creative_flow_id=fid,kind='VARIANT',parent_id=iid,dedup_key='current:'+str(index),
                analysis_job_id=current.id,preview_output_id=output.id,stage='REVIEW',title='Current'))
            s.add(FlowItem(creative_flow_id=fid,kind='VARIANT',parent_id=iid,dedup_key='old:'+str(index),
                analysis_job_id=old.id,stage='NEEDS_ATTENTION',error_message='Historical failure',title='Old'))
        await s.commit()
        data=await sources.operation_data(s,op)
        assert data['status']=='COMPLETED' and data['previews_total']==data['previews_ready']==5
        assert data['error_message'] is None


async def seed(client, rights="UNKNOWN"):
    created=await client.post("/auto-creatives/flows",json={"name":"Download found video",
        "discoverySettings":{"automatic":False,"sources":["manual"]}, "language":"en",
        "generationSettings":{"minSeconds":15,"maxSeconds":28,"semanticAnalysis":False},
        "localizationSettings":{"targetLanguage":"en"}})
    assert created.status_code==201,created.text
    fid=UUID(created.json()["id"])
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,fid);flow.status="ACTIVE"
        candidate=CreativeCandidate(user_id=flow.user_id,provider="youtube",provider_reference_id="abcdefghijk",
            url="https://www.youtube.com/watch?v=abcdefghijk",title="The actual discovered video",
            metadata_json={"rightsStatus":rights})
        s.add(candidate);await s.flush()
        item=await service.attach_idea(s,flow,candidate);await s.commit()
        return fid,candidate.id,item.id,flow.user_id


async def start(client,fid,cid,**kwargs):
    return await client.post(f"/auto-creatives/candidates/{cid}/create-variants",
        json={"creativeFlowId":str(fid),**kwargs})


async def prepare(iid):
    async with SessionMaker() as s:
        job=await s.scalar(select(CreativeFlowJob).where(CreativeFlowJob.entity_id==iid,CreativeFlowJob.stage=="SOURCE_DOWNLOAD")
            .order_by(CreativeFlowJob.created_at.desc()))
        jid=job.id
    await service.run_job(str(jid))


async def test_rights_are_separate_and_repeated_clicks_reuse_operation(auth_client):
    fid,cid,iid,owner=await seed(auth_client)
    denied=await start(auth_client,fid,cid)
    assert denied.status_code==422 and denied.json()["code"]=="RIGHTS_CONFIRMATION_REQUIRED",denied.text
    async with SessionMaker() as s:
        assert await s.scalar(select(func.count()).select_from(ImportJob))==0
    first=await start(auth_client,fid,cid,rightsConfirmed=True)
    assert first.status_code==202 and first.json()["manual_upload_required"] is False,first.text
    second=await start(auth_client,fid,cid)
    assert second.json()["operation_id"]==first.json()["operation_id"]
    await prepare(iid)
    async with SessionMaker() as s:
        candidate=await s.get(CreativeCandidate,cid)
        assert candidate.metadata_json["rightsStatus"]=="USER_CONFIRMED"
        assert candidate.metadata_json["rightsConfirmedBy"]==str(owner)
        assert candidate.metadata_json["rightsConfirmedAt"]
        assert candidate.metadata_json["usageMode"]=="DIRECT_SOURCE"
        assert await s.scalar(select(func.count()).select_from(ImportJob))==1
        imported=await s.scalar(select(ImportJob));imported.status=ImportStatus.failed
        imported.error_code="YOUTUBE_DOWNLOAD_FAILED";imported.error_message="Источник не отдал файл"
        await s.commit();await service.advance_item(s,await s.get(CreativeFlow,fid),await s.get(FlowItem,iid))
    failed=(await auth_client.get('/auto-creatives/operations/'+first.json()["operation_id"])).json()
    assert failed["status"]=="FAILED" and failed["manual_upload_required"] is True
    again=await start(auth_client,fid,cid)
    assert again.json()["status"]=="FAILED"  # no automatic retry loop
    retry=await start(auth_client,fid,cid,retry=True)
    assert retry.json()["operation_id"]==first.json()["operation_id"]
    await prepare(iid)
    async with SessionMaker() as s:
        assert await s.scalar(select(func.count()).select_from(ImportJob))==1
        op=await s.scalar(select(DownloadSourceJob));assert op.attempt==2
        imported=await s.get(ImportJob,op.import_job_id);assert imported.status==ImportStatus.queued


async def test_known_rights_need_no_confirmation_and_blocked_rights_cannot_be_overridden(auth_client):
    fid,cid,_,_=await seed(auth_client,"LICENSED")
    assert (await start(auth_client,fid,cid)).status_code==202
    async with SessionMaker() as s:
        candidate=await s.get(CreativeCandidate,cid);candidate.metadata_json={"rightsStatus":"BLOCKED"};await s.commit()
    blocked=await start(auth_client,fid,cid,rightsConfirmed=True)
    assert blocked.status_code==422 and blocked.json()["code"]=="SOURCE_RIGHTS_BLOCKED"


async def test_gambling_preview_can_start_before_publication_settings_are_chosen(auth_client):
    fid,cid,_,_=await seed(auth_client)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,fid)
        flow.settings_json={**flow.settings_json,'vertical':'gambling','allowedGeos':[],'responsibleText':''}
        await s.commit()
    confirmed=await start(auth_client,fid,cid,rightsConfirmed=True)
    assert confirmed.status_code==202,confirmed.text
    assert confirmed.json()['status']=='QUEUED'
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,fid)
        service.validate_generation(flow)
        from app.core.errors import Invalid
        with pytest.raises(Invalid) as exc:service.validate_publishing(flow)
        assert exc.value.code=='OFFER_RULES_REQUIRED'


async def test_required_scene_ai_reports_missing_key_before_download(auth_client):
    fid,cid,_,_=await seed(auth_client)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,fid)
        flow.settings_json={**flow.settings_json,'generationSettings':{**flow.settings_json['generationSettings'],'semanticAnalysis':True}}
        await s.commit()
    response=await start(auth_client,fid,cid,rightsConfirmed=True)
    assert response.status_code==422 and response.json()['code']=='SCENE_AI_NOT_CONFIGURED',response.text
    async with SessionMaker() as s:
        assert not await s.scalar(select(func.count()).select_from(DownloadSourceJob))
        assert not await s.scalar(select(func.count()).select_from(ImportJob))


@pytest.mark.parametrize('message,code',[
    ('проверка: превышено время ожидания (240с)','SOURCE_VALIDATION_TIMEOUT'),
    ('decoder error','SOURCE_FILE_INVALID')])
async def test_validation_timeout_is_distinct_and_retry_fetches_a_new_file(auth_client,monkeypatch,message,code):
    fid,cid,iid,owner=await seed(auth_client,'OWNED')
    created=(await start(auth_client,fid,cid)).json();await prepare(iid)
    async def invalid(*args):raise ff.FfmpegError(message)
    monkeypatch.setattr(sources,'validate_file',invalid)
    async with SessionMaker() as s:
        op=await s.get(DownloadSourceJob,UUID(created['operation_id']))
        imported=await s.get(ImportJob,op.import_job_id)
        asset=MediaAsset(user_id=owner,type=StudioAssetType.video,status=StudioAssetStatus.ready,
            source_path='test/heavy.mp4',filename='heavy.mp4',mime_type='video/mp4',size_bytes=100,duration_ms=32000)
        s.add(asset);await s.flush();imported.media_asset_id=asset.id;imported.status=ImportStatus.ready
        await s.commit();await service.advance_item(s,await s.get(CreativeFlow,fid),await s.get(FlowItem,iid))
        assert op.status=='FAILED' and op.error_code==code
    retried=await start(auth_client,fid,cid,retry=True)
    assert retried.status_code==202 and retried.json()['operation_id']==created['operation_id']
    async with SessionMaker() as s:
        imported=await s.scalar(select(ImportJob))
        assert imported.status==ImportStatus.queued and imported.media_asset_id is None


async def test_thumbnail_analysis_cannot_overwrite_analysis_of_downloaded_file(auth_client,monkeypatch):
    _,cid,_,owner=await seed(auth_client)
    from app.services import creative_mining_analysis
    monkeypatch.setattr(creative_mining_analysis,'suggest_reference_dna',AsyncMock(return_value={'hook_type':'THUMBNAIL'}))
    async with SessionMaker() as s:
        dna=CreativeDNA(candidate_id=cid,evidence_type='downloaded_source_analysis',data_json={'sourceId':'verified-file'})
        job=StudioMediaJob(user_id=owner,kind='mining_analysis',status='queued',payload_json={'candidateId':str(cid)},result_json={})
        s.add_all([dna,job]);await s.commit();jid=job.id
    await studio_media.run_media_job(str(jid))
    async with SessionMaker() as s:
        assert (await s.get(StudioMediaJob,jid)).status=='ready'
        dna=await s.scalar(select(CreativeDNA).where(CreativeDNA.candidate_id==cid))
        assert dna.evidence_type=='downloaded_source_analysis' and dna.data_json['sourceId']=='verified-file'


async def test_reference_only_does_not_require_upload_and_operation_is_owner_scoped(auth_client,client):
    fid,cid,iid,_=await seed(auth_client)
    reference=await start(auth_client,fid,cid,usageMode="REFERENCE_ONLY")
    assert reference.status_code==202 and reference.json()["operation_id"] is None
    assert reference.json()["manual_upload_required"] is False
    direct=await start(auth_client,fid,cid,rightsConfirmed=True)
    oid=direct.json()["operation_id"]
    await client.post('/auth/logout')
    other=await client.post('/auth/register',json={"name":"Other","email":"other@example.com","password":"Secret123!"})
    assert other.status_code==201
    assert (await client.get('/auto-creatives/operations/'+oid)).status_code==404
    assert (await start(client,fid,cid,rightsConfirmed=True)).status_code==404


async def test_invalid_file_stops_before_analysis_and_manual_upload_is_only_fallback(auth_client,monkeypatch):
    monkeypatch.setattr(studio,"enqueue",AsyncMock())
    fid,cid,iid,owner=await seed(auth_client,"LICENSED")
    created=(await start(auth_client,fid,cid)).json();oid=created['operation_id']
    premature=await auth_client.post('/auto-creatives/operations/'+oid+'/upload',files={'file':('found.mp4',b'video','video/mp4')})
    assert premature.status_code==409
    await prepare(iid)
    async with SessionMaker() as s:
        op=await s.get(DownloadSourceJob,UUID(oid))
        imported=await s.get(ImportJob,op.import_job_id)
        asset=MediaAsset(user_id=owner,type=StudioAssetType.video,status=StudioAssetStatus.ready,source_path='test/broken.mp4',
            filename='found.mp4',mime_type='video/mp4',size_bytes=4,duration_ms=32000)
        s.add(asset);await s.flush();asset_id=asset.id
        imported.media_asset_id=asset_id;imported.status=ImportStatus.ready
        await s.commit()
        await service.advance_item(s,await s.get(CreativeFlow,fid),await s.get(FlowItem,iid))
        assert op.status=='FAILED' and op.error_code=='SOURCE_FILE_INVALID'
        assert not (await s.get(FlowItem,iid)).analysis_job_id
        assert await s.scalar(select(func.count()).select_from(CreativeSource))==0
    async def uploaded(*args,**kwargs):return SimpleNamespace(id=str(asset_id),size_bytes=4)
    monkeypatch.setattr(studio,'create_uploaded_asset',uploaded)
    async def validated(*args):return ff.MediaInfo(duration=32,width=1080,height=1920,video_codec='h264',audio_codec='aac'), 'a'*64,4
    monkeypatch.setattr(sources,'validate_file',validated)
    fallback=await auth_client.post('/auto-creatives/operations/'+oid+'/upload',files={'file':('found.mp4',b'video','video/mp4')})
    assert fallback.status_code==202,fallback.text
    async with SessionMaker() as s:
        await service.advance_item(s,await s.get(CreativeFlow,fid),await s.get(FlowItem,iid))
        item=await s.get(FlowItem,iid);assert item.analysis_job_id
        linked=await s.get(FlowSource,item.source_id)
        assert linked.candidate_id==cid and linked.asset_id==asset_id


@pytest.mark.real_ffmpeg
@pytest.mark.parametrize('checked',[False,True,'studio'])
async def test_downloaded_candidate_creates_five_real_previews_without_manual_upload(auth_client,monkeypatch,tmp_path,checked):
    monkeypatch.setattr(studio,"enqueue",AsyncMock())
    monkeypatch.setattr(studio_media,"subtitles_available",lambda:False)
    original=tmp_path/'found.mp4'
    subprocess.run([ff.ffmpeg_bin(),'-f','lavfi','-i','testsrc2=s=320x568:r=12:d=32',
        '-f','lavfi','-i','sine=frequency=440:duration=32','-c:v','libx264','-preset','ultrafast',
        '-pix_fmt','yuv420p','-c:a','aac','-shortest','-y',str(original)],check=True,capture_output=True,timeout=60)
    downloads=[]
    def download(url,target,cancelled,progress):
        downloads.append(url);shutil.copyfile(original,target);size=target.stat().st_size;progress(size,size)
        return {"filename":"youtube-abcdefghijk.mp4","family":"video","bytesDownloaded":size,
            "bytesTotal":size,"host":"www.youtube.com","contentType":"video/mp4"}
    from app.services import mining_download
    monkeypatch.setattr(mining_download,"download_youtube",download)
    fid,cid,iid,owner=await seed(auth_client,"OWNED")
    if checked:
        # Only model/STT responses are fixtures. Import, checksum, scene
        # detection, planning, diversity, FFmpeg previews and QA remain real.
        from app.core.config import settings
        from app.schemas.creative_search import SearchBrief,CandidateSemanticAnalysis
        from app.services import auto_creative_search,creative_search,creative_understanding,video_suitability,subtitles
        from app.db.auto_creative_models import VideoSuitabilityAnalysis
        monkeypatch.setattr(settings,'creative_text_api_key','synthetic-test-key')
        monkeypatch.setattr(creative_search.CandidateSemanticReranker,'analyze',AsyncMock(return_value=CandidateSemanticAnalysis(
            topic_match_score=90,format_match_score=90,emotion_match_score=90,visual_match_score=90,short_form_fit_score=90,overall_relevance_score=90,reasons=['Synthetic model fixture'])))
        monkeypatch.setattr(subtitles,'available',lambda:True)
        monkeypatch.setattr(subtitles,'source_timings',lambda *a,**kw:[])
        monkeypatch.setattr(video_suitability.VideoSuitabilityAnalyzer,'analyze',AsyncMock(return_value={
            'decision':'PASS','reasons':['Synthetic model fixture'],'video_analyzed':True,'sampling_complete':True}))
        async def understand(source,scenes,*args,**kwargs):
            for i,scene in enumerate(scenes):
                scene.update(classificationSource='ai',confidence=.98,summary='Synthetic observed event',
                    scene_type='PAYOFF' if i==len(scenes)-1 else 'REACTION' if i==2 else 'ACTION',
                    payoff_score=.99 if i==len(scenes)-1 else .01,reaction_score=.99 if i==2 else .01,
                    hook_score=.8,semanticAnalysis={'status':'COMPLETED','requestsUsed':1})
            return 'Synthetic model fixture'
        async def hooks(plans,scenes,**kwargs):
            for p in plans:
                p['hookText']='Observe this moment '+str(p['index']+1)
                p['hookSource']='scene_ai';p['semanticAnalysis']={'status':'COMPLETED','requestsUsed':2}
        monkeypatch.setattr(creative_understanding,'understand_scenes',understand)
        async def narrative(source,scenes,words,duration,*args,**kwargs):
            from app.services.creative_diversity import speech_units,NARRATIVE_VERSION
            units=speech_units(words,scenes,duration);last=units[-1]['id']
            return dict(version=NARRATIVE_VERSION,units=units,story='Complete synthetic observed event',
                setup_unit_ids=[1],action_unit_ids=[2],outcome_unit_ids=[last],essential_unit_ids=[1,2,last],
                optional_unit_ids=[u['id'] for u in units[2:-1]][:10],dependencies=[])
        monkeypatch.setattr(creative_understanding,'understand_narrative',narrative)
        monkeypatch.setattr(creative_understanding,'ground_hooks',hooks)
        async with SessionMaker() as s:
            flow=await s.get(CreativeFlow,fid)
            flow.settings_json={**flow.settings_json,'searchBrief':SearchBrief(topic_description='Reaction',freshness_hours=None).model_dump(by_alias=True),
                'executionMode':'MANUAL','generationSettings':{**flow.settings_json['generationSettings'],'semanticAnalysis':True,'minSeconds':10,'maxSeconds':20}}
            await s.commit()
    root_id=None
    if checked=='studio':
        mapped=await auth_client.post(f'/studio/flows/{fid}/project')
        assert mapped.status_code==200,mapped.text
        root_id=mapped.json()['projectId']
        created=await auth_client.post(f'/studio/projects/{root_id}/source-candidates/{cid}/select',json={'rightsConfirmed':True})
    else:created=await start(auth_client,fid,cid)
    assert created.status_code==202,created.text
    oid=created.json()["operation_id"]
    await prepare(iid)
    async with SessionMaker() as s:
        op=await s.get(DownloadSourceJob,UUID(oid))
        if checked:
            await auto_creative_search.acquire_for_gate(s,await s.get(CreativeFlow,fid),await s.get(FlowItem,iid))
            check=await s.scalar(select(VideoSuitabilityAnalysis).where(VideoSuitabilityAnalysis.candidate_id==cid))
            import_id=check.import_job_id
            assert await s.scalar(select(func.count()).select_from(CreativeSource))==0
        else:import_id=op.import_job_id
    await studio_import.run_import_job(str(import_id))
    async with SessionMaker() as s:
        imported=await s.get(ImportJob,import_id);assert imported.status==ImportStatus.ready,imported.error_message
        flow=await s.get(CreativeFlow,fid);item=await s.get(FlowItem,iid)
        if checked:
            await auto_creative_search.run_video_gate(s,flow,item)
            check=await s.scalar(select(VideoSuitabilityAnalysis).where(VideoSuitabilityAnalysis.candidate_id==cid))
            assert check.status=='PASS',check.error_message
        await service.advance_item(s,flow,item)
        assert item.stage=="CREATING",item.error_message
        source=await s.get(FlowSource,item.source_id)
        assert source.candidate_id==cid and source.origin=="DISCOVERED_VIDEO"
        assert source.usage_mode=="DIRECT_SOURCE" and source.rights_status=="OWNED"
        op=await s.get(DownloadSourceJob,UUID(oid));assert op.status=="COMPLETED"
        assert op.checksum==hashlib.sha256(original.read_bytes()).hexdigest()
        jid=item.analysis_job_id;asset_id=source.asset_id
        if root_id:assert str(item.project_id)==root_id
    await studio_media.run_media_job(str(jid))
    async with SessionMaker() as s:
        job=await s.get(StudioMediaJob,jid);assert job.status=="ready",job.error_message
        assert len(job.result_json["plans"])>=5
        record=await s.scalar(select(CreativeSource).where(CreativeSource.asset_id==asset_id))
        assert record.metadata_json["origin"]=="DISCOVERED_VIDEO"
        assert await s.scalar(select(func.count()).select_from(SourceScene).where(SourceScene.source_id==record.id))>0
        measured=await s.scalar(select(SourceScene).where(SourceScene.source_id==record.id))
        assert measured.motion_score is not None and measured.metadata_json['signalsMethod']=='sampled_ffmpeg'
        assert await s.scalar(select(func.count()).select_from(CreativeVariant).where(CreativeVariant.source_id==record.id))>=5
        plans=job.result_json["plans"]
        assert len({p['hookType'] for p in plans})>=3
        assert len({tuple((v['start'],v['end']) for v in p['segments']) for p in plans})>=3
        assert all(p['assetId']==str(asset_id) and p.get('creativeDnaId') for p in plans)
        flow=await s.get(CreativeFlow,fid);item=await s.get(FlowItem,iid)
        await service.advance_item(s,flow,item)
        children=list(await s.scalars(select(FlowItem).where(FlowItem.parent_id==iid)))
        assert len(children)>=5
        child_ids=[c.id for c in children]
    hashes,durations=[],[]
    for child_id in child_ids:
        async with SessionMaker() as s:
            child=await s.get(FlowItem,child_id);flow=await s.get(CreativeFlow,fid)
            await service.advance_item(s,flow,child);preview_id=child.preview_output_id
        await studio_render._render_one(preview_id)
        async with SessionMaker() as s:
            preview=await s.get(StudioOutput,preview_id);assert preview.status.value=='ready',preview.error_message
            path=storage.path(preview.output_path);info=await ff.probe(path);durations.append(round(info.duration,1))
            frame=subprocess.run([ff.ffmpeg_bin(),'-i',str(path),'-frames:v','1','-vf','scale=64:64',
                '-f','rawvideo','-pix_fmt','rgb24','pipe:1'],check=True,capture_output=True,timeout=30).stdout
            hashes.append(hashlib.sha256(frame).hexdigest())
            await service.advance_item(s,await s.get(CreativeFlow,fid),await s.get(FlowItem,child_id))
    result=(await auth_client.get('/auto-creatives/operations/'+oid)).json()
    assert result['status']=='COMPLETED' and result['manual_upload_required'] is False,result
    assert result['previews_ready']>=5
    assert len(set(hashes))>=4 and len(set(durations))>=3
    assert (await start(auth_client,fid,cid)).json()['operation_id']==oid
    assert len(downloads)==1
    async with SessionMaker() as s:
        assert await s.scalar(select(func.count()).select_from(Post))==0
