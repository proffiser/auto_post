"""Search/gate contracts. Model answers are explicit fixtures, never live AI."""
from copy import deepcopy
from datetime import UTC,datetime,timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID,uuid4
import asyncio,io,json,subprocess
import pytest
from PIL import Image
from sqlalchemy import select,func
from app.core.config import settings
from app.core.errors import Invalid
from app.db.base import SessionMaker
from app.db.models import CreativeSource,CreativeCandidate,ImportJob,ImportStatus,MediaAsset,StudioMediaJob,User,MiningAuditEvent
from app.db.auto_creative_models import CreativeFlow,FlowItem,VideoSuitabilityAnalysis,CreativeSearchRun,DownloadSourceJob,CreativeFlowJob
from app.schemas.creative_search import SearchBrief,VideoSuitabilityResult,OverlayDetection,CandidateSemanticAnalysis
from app.services import creative_search as search,video_suitability as gate,auto_creative_search as flow_search
from app.services import auto_creatives as service,auto_creative_sources as sources,ffmpeg as ff
from app.services.storage import storage
from test_auto_creative_sources import seed,start,prepare


def result(**changes):
    return VideoSuitabilityResult.model_validate(dict(decision='PASS',topic_match_score=90,format_match_score=90,
        quality_score=90,croppability_score=90,content_type='REACTION',language='en',summary='Observed reaction',
        has_hook=True,has_payoff=True,has_foreign_watermark=False,has_ad_banner=False,has_baked_captions=False,
        has_platform_ui=False,has_black_bars=False,overlays=[],reasons=['Подходит по содержанию'],recommended_action='NONE',**changes))


def overlay(kind='FOREIGN_WATERMARK',**changes):
    data=dict(type=kind,text='@foreign_channel',bounding_box=[.8,.1,.1,.1],position='top_right',
        first_seen_at=0,last_seen_at=9,duration_ratio=.9,frame_presence_ratio=.9,area_ratio=.01,confidence=.96)
    return OverlayDetection.model_validate({**data,**changes})


@pytest.mark.parametrize('kind,expected',[(None,'PASS'),('FOREIGN_WATERMARK','REJECT'),('PLATFORM_WATERMARK','REJECT'),
    ('AD_BANNER','REJECT'),('PLATFORM_UI','REJECT'),('SCREEN_RECORDING_UI','REJECT'),('BAKED_CAPTIONS','WARN')])
def test_measured_overlays_cannot_be_overridden_by_model_pass(kind,expected):
    overlays=[overlay(kind,area_ratio=.12 if kind=='AD_BANNER' else .01)] if kind else []
    checked=gate.apply_video_rules(result(),SearchBrief(),overlays=overlays,measurements=[],has_audio=True)
    assert checked.decision==expected


def test_allowlist_is_scoped_and_cannot_whitelist_platform_ui_or_everything():
    brief=SearchBrief(overlay_allowlist=[{'allowedTextPatterns':['@foreign_channel'],'allowedPositions':['top_right']}])
    checked=gate.apply_video_rules(result(),brief,overlays=[overlay()],measurements=[],has_audio=True)
    assert checked.decision=='PASS' and checked.overlays[0].type=='APPROVED_LOGO'
    for entry in [{'allowedTextPatterns':['*']},{'overlayType':'AD_BANNER','allowedTextPatterns':['@foreign_channel']}]:
        brief=SearchBrief(overlay_allowlist=[entry])
        assert not gate.approved(overlay(),brief)
    assert not gate.approved(overlay('PLATFORM_UI'),SearchBrief(overlay_allowlist=[{'allowedTextPatterns':['@foreign_channel']}]))


def test_low_relevance_quality_incomplete_or_unlocalized_detection_never_passes():
    for data,expected in [({'topic_match_score':69},'REJECT'),({'quality_score':59},'REJECT'),
                          ({'has_foreign_watermark':True},'WARN'),({'has_hook':False},'WARN')]:
        base=result().model_dump();base.update(data)
        checked=gate.apply_video_rules(VideoSuitabilityResult.model_validate(base),SearchBrief(),overlays=[],measurements=[],has_audio=True)
        assert checked.decision==expected
    assert gate.apply_video_rules(result(),SearchBrief(),overlays=[],measurements=[],has_audio=True,complete=False).decision=='WARN'


@pytest.mark.parametrize('width,height,rotation,crop',[
    (1080,1920,0,False),(718,1280,0,False),(1920,1080,90,False),
    (1920,1080,0,True),(1080,1080,0,True),(0,0,0,True),
])
def test_framing_uses_display_geometry(width,height,rotation,crop):
    assert gate.output_framing(width,height,rotation)['crop_required'] is crop


def test_portrait_preserves_action_and_allowed_bars_but_does_not_bypass_other_rules():
    base=result().model_copy(update={'croppability_score':40,'has_black_bars':True})
    args=dict(overlays=[],measurements=[{'black_bars_ratio':.16}],has_audio=True,
        framing=gate.output_framing(720,1280))
    checked=gate.apply_video_rules(base,SearchBrief(),**args)
    assert checked.decision=='WARN'
    assert 'Вертикальная обрезка повредит основное действие' not in checked.reasons
    assert gate.apply_video_rules(base,SearchBrief(allow_black_bars=False),**args).decision=='REJECT'
    assert gate.apply_video_rules(base,SearchBrief(),**{**args,'framing':gate.output_framing(1280,720)}).decision=='REJECT'
    for changes in [{'topic_match_score':20},{'quality_score':40},{'decision':'REJECT','reasons':['Observed content mismatch']}]:
        assert gate.apply_video_rules(base.model_copy(update=changes),SearchBrief(),**args).decision=='REJECT'
    for detected in [overlay(),overlay('PLATFORM_UI'),overlay('AD_BANNER',area_ratio=.12)]:
        assert gate.apply_video_rules(base,SearchBrief(),**{**args,'overlays':[detected]}).decision=='REJECT'


def test_small_narrative_captions_and_short_cta_are_warnings_not_permanent_watermarks():
    args=dict(overlays=[overlay('BAKED_CAPTIONS',text='Action narration',area_ratio=.05),
        overlay('PROMO_TEXT',text='Subscribe',frame_presence_ratio=.04,duration_ratio=.04)],measurements=[],has_audio=True,
        framing=gate.output_framing(720,1280))
    assert gate.apply_video_rules(result(),SearchBrief(),**args).decision=='WARN'
    assert gate.apply_video_rules(result(),SearchBrief(caption_policy='BLOCK'),**args).decision=='REJECT'


def test_frames_cover_late_overlay_and_presence_is_measured():
    times=gate.frame_times(20,[{'start':0,'end':8},{'start':8,'end':20}])
    assert {0,.5,1,1.5,2,2.5,3}<=set(times)
    assert times[-1]>19.9 and max(b-a for a,b in zip(times,times[1:]))<=2
    observations=[gate.FrameObservation(frame_id=i,summary='frame',main_subject_box=[.1,.1,.8,.8],overlays=[
        gate.FrameOverlay(type='FOREIGN_WATERMARK',text='@later',bounding_box=[.8,.1,.1,.1],confidence=.95)] if t>=12 else []) for i,t in enumerate(times)]
    found=gate.aggregate_overlays(observations,times,{i:[] for i in range(len(times))},20)
    assert len(found)==1 and found[0].first_seen_at>=12 and .2<found[0].frame_presence_ratio<.6


def test_game_hud_is_scene_content_and_real_channel_watermark_stays_detected():
    box=[.02,.02,.15,.04]
    observation=gate.FrameObservation(frame_id=0,summary='Game mission marker',main_subject_box=[0,0,1,1],media_kind='GAMEPLAY',overlays=[],
        scene_elements=[gate.SceneElement(kind='GAME_HUD',text='18 km',bounding_box=box,confidence=.98)])
    lines={0:[{'text':'@18km','bounding_box':box},{'text':'@publisher','bounding_box':[.7,.03,.2,.04]}]}
    detected=gate.aggregate_overlays([observation],[0],lines,10)
    assert [item.text for item in detected]==['@publisher']
    # A numeric handle outside confirmed HUD cannot silently be approved.
    observation.scene_elements=[]
    assert len(gate.aggregate_overlays([observation],[0],lines,10))==2
    assert observation.media_kind=='GAMEPLAY'


@pytest.mark.parametrize('caption,ocr,expected',[
    ('освободить','о',False),('признанием','знанием',False),('GTA 6','GTA',True),
    ('НАГРАДА!','награда',True),('@channel.name','@channel.name',True),('mission','iss',False),
])
def test_ocr_geometry_does_not_match_unrelated_partial_tokens(caption,ocr,expected):
    assert gate.same_ocr_text(caption,ocr) is expected


@pytest.mark.parametrize('retry,old_version,expected',[(False,'older','REJECT'),(True,gate.ANALYZER_VERSION,'REJECT'),(True,'older','QUEUED')])
async def test_rejected_gate_requires_explicit_retry_and_changed_analyzer(auth_client,monkeypatch,retry,old_version,expected):
    fid,cid,iid,owner=await strict_flow(auth_client,monkeypatch)
    monkeypatch.setattr(search.CandidateSemanticReranker,'analyze',AsyncMock(return_value=CandidateSemanticAnalysis(
        topic_match_score=90,format_match_score=90,emotion_match_score=90,visual_match_score=90,short_form_fit_score=90,overall_relevance_score=90,reasons=['Fixture'])))
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,fid);brief=search.brief_for(flow);item=await s.get(FlowItem,iid)
        check=VideoSuitabilityAnalysis(creative_flow_id=fid,candidate_id=cid,brief_hash=search.brief_hash(brief),brief_json=brief.model_dump(),
            status='REJECT',result_json={'analyzerVersion':old_version,'reasons':['Previous decision']})
        s.add(check);await s.commit()
        if expected=='REJECT':
            with pytest.raises(Invalid):await flow_search.request_video_check(s,flow,item,retry=retry)
            assert check.status=='REJECT'
        else:
            updated=await flow_search.request_video_check(s,flow,item,retry=retry)
            assert updated.id==check.id and updated.status=='QUEUED'
            assert updated.result_json['analyzerVersion']==gate.ANALYZER_VERSION
            assert await s.scalar(select(func.count()).select_from(CreativeSource))==0


def test_metadata_filter_respects_brief_and_does_not_ban_wanted_tutorials():
    candidate=SimpleNamespace(channel_id='allowed',channel_name='Channel',duration_seconds=28,views=80000,
        views_velocity=20000,published_at=datetime.now(UTC)-timedelta(hours=4),metadata_json={'language':'en'},title='Tutorial reaction')
    brief=SearchBrief(topic_description='Tutorial reactions',language='en')
    assert search.metadata_rejection(candidate,brief) is None
    assert search.metadata_rejection(candidate,brief.model_copy(update={'excluded_channels':['allowed']}))
    assert search.metadata_rejection(candidate,brief.model_copy(update={'negative_keywords':['tutorial']}))
    assert search.metadata_rejection(candidate,brief.model_copy(update={'language':'ru'}))


async def test_planner_diversifies_legacy_keywords_and_json_repair_is_bounded(monkeypatch):
    monkeypatch.setattr(settings,'creative_text_api_key','')
    plan=await search.SearchQueryPlanner().plan(SearchBrief(keywords=['reaction']),owner=uuid4(),flow_id=uuid4())
    assert 5<=len(plan.queries)<=15 and len({q.kind for q in plan.queries})>=3
    monkeypatch.setattr(settings,'creative_text_api_key','test-only')
    budget=AsyncMock();model=AsyncMock(return_value={'decision':'made up'})
    monkeypatch.setattr(search,'claim_ai_call',budget);monkeypatch.setattr(search,'_response',model)
    with pytest.raises(search.SemanticAnalysisError,match='дважды'):
        await search.ask_model(VideoSuitabilityResult,'test',[],'',owner=uuid4(),flow_id=uuid4())
    assert model.await_count==2 and budget.await_count==2


async def strict_flow(client,monkeypatch):
    fid,cid,iid,owner=await seed(client,'OWNED')
    monkeypatch.setattr(settings,'creative_text_api_key','test-only')
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,fid)
        flow.settings_json={**flow.settings_json,'searchBrief':SearchBrief(topic_description='Reaction',freshness_hours=None,max_duration_seconds=600).model_dump(by_alias=True),
            'generationSettings':{**flow.settings_json['generationSettings'],'semanticAnalysis':True},'executionMode':'MANUAL'}
        await s.commit()
    return fid,cid,iid,owner


@pytest.mark.parametrize('existing_operation',[False,True])
async def test_create_retries_old_ocr_result_once_without_redownload(auth_client,monkeypatch,existing_operation):
    fid,cid,iid,owner=await strict_flow(auth_client,monkeypatch)
    rerank=AsyncMock(return_value=CandidateSemanticAnalysis(topic_match_score=90,format_match_score=90,
        emotion_match_score=90,visual_match_score=90,short_form_fit_score=90,overall_relevance_score=90,reasons=['Fixture']))
    monkeypatch.setattr(search.CandidateSemanticReranker,'analyze',rerank)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,fid);item=await s.get(FlowItem,iid);brief=search.brief_for(flow)
        asset=MediaAsset(user_id=owner,type='video',status='ready',source_path='studio/quarantine/old-ocr.mp4',
            filename='old-ocr.mp4',size_bytes=123,duration_ms=43000,mime_type='video/mp4')
        s.add(asset);await s.flush();aid=asset.id
        check=VideoSuitabilityAnalysis(creative_flow_id=fid,candidate_id=cid,asset_id=aid,
            brief_hash=search.brief_hash(brief),brief_json=brief.model_dump(),status='FAILED',attempt=1,
            error_code='AI_ANALYSIS_FAILED',error_message='OCR не смог проверить кадр',result_json={'step':'SCENE_DETECTION'})
        s.add(check);await s.flush();gid=check.id
        item.stage='NEEDS_ATTENTION';item.error_message=check.error_message;item.data_json={'videoGateId':str(gid)}
        oid=None
        if existing_operation:
            op=DownloadSourceJob(creative_flow_id=fid,candidate_id=cid,item_id=iid,provider='youtube',
                source_url='https://www.youtube.com/watch?v=abcdefghijk',status='BLOCKED',
                error_code=check.error_code,error_message=check.error_message)
            s.add(op);await s.flush();oid=str(op.id);item.data_json={**item.data_json,'operationId':oid}
        await s.commit()
    first=await start(auth_client,fid,cid)
    assert first.status_code==202,first.text
    body=first.json()
    assert body['status']=='VIDEO_CHECK' and body['video_check']['status']=='QUEUED'
    assert body['error_message'] is None and body['error_code'] is None
    assert body['manual_upload_required'] is False and body['video_check']['source_downloaded'] is True
    if oid:assert body['operation_id']==oid
    second=(await start(auth_client,fid,cid)).json()
    assert second['operation_id']==body['operation_id']
    async with SessionMaker() as s:
        check=await s.get(VideoSuitabilityAnalysis,gid)
        assert check.attempt==2 and check.asset_id==aid
        assert check.result_json['analyzerVersion']==gate.ANALYZER_VERSION
        assert await s.scalar(select(func.count()).select_from(ImportJob))==0
        assert await s.scalar(select(func.count()).select_from(DownloadSourceJob))==1
        check.status='FAILED';check.error_code='AI_ANALYSIS_FAILED';check.error_message='OCR не смог проверить кадр'
        op=await s.get(DownloadSourceJob,UUID(body['operation_id']));op.status='BLOCKED';await s.commit()
    # A real failure in the corrected version is shown, not automatically looped.
    again=(await start(auth_client,fid,cid)).json()
    assert again['status']=='BLOCKED'
    async with SessionMaker() as s:assert (await s.get(VideoSuitabilityAnalysis,gid)).attempt==2
    rerank.assert_awaited_once()


async def test_already_queued_download_recovers_legacy_ocr_cache(auth_client,monkeypatch):
    fid,cid,iid,owner=await strict_flow(auth_client,monkeypatch)
    monkeypatch.setattr(search.CandidateSemanticReranker,'analyze',AsyncMock(return_value=CandidateSemanticAnalysis(
        topic_match_score=90,format_match_score=90,emotion_match_score=90,visual_match_score=90,short_form_fit_score=90,overall_relevance_score=90,reasons=['Fixture'])))
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,fid);item=await s.get(FlowItem,iid);brief=search.brief_for(flow)
        check=VideoSuitabilityAnalysis(creative_flow_id=fid,candidate_id=cid,brief_hash=search.brief_hash(brief),
            brief_json=brief.model_dump(),status='FAILED',attempt=1,error_code='AI_ANALYSIS_FAILED',error_message='OCR не смог проверить кадр')
        op=DownloadSourceJob(creative_flow_id=fid,candidate_id=cid,item_id=iid,provider='youtube',
            source_url='https://www.youtube.com/watch?v=abcdefghijk',status='QUEUED')
        s.add_all([check,op]);await s.flush()
        item.stage='DOWNLOADING';item.data_json={'operationId':str(op.id),'videoGateId':str(check.id)};await s.commit()
        await sources.prepare_download(s,flow,item)
        assert op.status=='VALIDATING' and check.status=='QUEUED' and check.attempt==2
        await sources.prepare_download(s,flow,item)
        assert check.attempt==2


@pytest.mark.parametrize('status,code,message,version,expected',[
    ('FAILED','AI_ANALYSIS_FAILED','OCR не смог проверить кадр',None,True),
    ('FAILED','AI_ANALYSIS_FAILED','OCR не смог проверить кадр',gate.ANALYZER_VERSION,False),
    ('REJECT','AI_ANALYSIS_FAILED','OCR не смог проверить кадр',None,False),
    ('FAILED','SOURCE_ERROR','Provider unavailable',None,False),
])
def test_only_known_old_ocr_failure_is_automatically_retried(status,code,message,version,expected):
    check=SimpleNamespace(status=status,error_code=code,error_message=message,result_json={'analyzerVersion':version})
    assert flow_search.stale_ocr_failure(check) is expected


def test_temporary_daily_ai_limit_expires_without_worker_restart(monkeypatch):
    deadline=datetime(2026,11,25,21,tzinfo=UTC)
    monkeypatch.setattr(settings,'mining_ai_analysis_limit_daily',100)
    monkeypatch.setattr(settings,'mining_ai_analysis_limit_temporary',300)
    monkeypatch.setattr(settings,'mining_ai_analysis_limit_temporary_until',deadline)
    assert settings.effective_mining_ai_limit(deadline-timedelta(seconds=1))==300
    assert settings.effective_mining_ai_limit(deadline)==100
    assert settings.effective_mining_ai_limit(deadline+timedelta(hours=1))==100


async def test_current_metadata_rejection_overrides_historical_ocr_error(auth_client,monkeypatch):
    fid,cid,iid,owner=await strict_flow(auth_client,monkeypatch)
    from app.db.models import CreativeCandidate
    rerank=AsyncMock();monkeypatch.setattr(search.CandidateSemanticReranker,'analyze',rerank)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,fid);item=await s.get(FlowItem,iid);brief=search.brief_for(flow)
        c=await s.get(CreativeCandidate,cid);c.duration_seconds=1000
        check=VideoSuitabilityAnalysis(creative_flow_id=fid,candidate_id=cid,brief_hash=search.brief_hash(brief),
            brief_json=brief.model_dump(),status='FAILED',attempt=1,error_code='AI_ANALYSIS_FAILED',error_message='OCR не смог проверить кадр')
        s.add(check);await s.flush();gid=check.id
        item.stage='NEEDS_ATTENTION';item.data_json={'videoGateId':str(gid)};await s.commit()
    response=await start(auth_client,fid,cid)
    assert response.status_code==202,response.text
    body=response.json();assert body['status']=='BLOCKED' and body['error_code']=='CANDIDATE_REJECTED'
    assert 'длительность' in body['error_message'] and 'OCR' not in body['error_message']
    assert not body['manual_upload_required']
    again=(await auth_client.get('/auto-creatives/operations/'+body['operation_id'])).json()
    assert again['error_message']==body['error_message']
    async with SessionMaker() as s:
        assert (await s.get(FlowItem,iid)).stage=='REJECTED'
        assert (await s.get(VideoSuitabilityAnalysis,gid)).attempt==1
    rerank.assert_not_awaited()


async def test_retry_does_not_age_out_video_that_qualified_when_found(auth_client,monkeypatch):
    fid,cid,iid,owner=await strict_flow(auth_client,monkeypatch)
    from app.db.models import CreativeCandidate
    monkeypatch.setattr(search.CandidateSemanticReranker,'analyze',AsyncMock(return_value=CandidateSemanticAnalysis(
        topic_match_score=90,format_match_score=90,emotion_match_score=90,visual_match_score=90,short_form_fit_score=90,overall_relevance_score=90,reasons=['Fixture'])))
    now=datetime.now(UTC)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,fid);brief=search.brief_for(flow).model_copy(update={'freshness_hours':168})
        flow.settings_json={**flow.settings_json,'searchBrief':brief.model_dump(by_alias=True)}
        c=await s.get(CreativeCandidate,cid);c.published_at=now-timedelta(days=7,minutes=30)
        assert search.metadata_rejection(c,brief,now)=='Слишком старое видео'
        check=VideoSuitabilityAnalysis(creative_flow_id=fid,candidate_id=cid,brief_hash=search.brief_hash(brief),
            brief_json=brief.model_dump(),status='FAILED',attempt=1,created_at=now-timedelta(hours=2),
            error_code='AI_ANALYSIS_FAILED',error_message='OCR не смог проверить кадр')
        s.add(check);await s.flush();gid=check.id
        item=await s.get(FlowItem,iid);item.stage='NEEDS_ATTENTION';item.data_json={'videoGateId':str(gid)};await s.commit()
    response=await start(auth_client,fid,cid)
    assert response.status_code==202,response.text
    assert response.json()['status']=='VIDEO_CHECK',response.text
    async with SessionMaker() as s:
        assert (await s.get(VideoSuitabilityAnalysis,gid)).attempt==2
        assert search.brief_for(await s.get(CreativeFlow,fid)).freshness_hours==168


async def test_busy_flow_queue_head_does_not_starve_another_flow(auth_client,monkeypatch):
    fid,_,_,owner=await strict_flow(auth_client,monkeypatch)
    now=datetime.now(UTC)
    async with SessionMaker() as s:
        first=await s.get(CreativeFlow,fid)
        second=CreativeFlow(user_id=owner,name='Other flow',status='ACTIVE',settings_json=deepcopy(first.settings_json))
        s.add(second);await s.flush();other=second.id
        for flow_id in [fid,other]:(await s.get(CreativeFlow,flow_id)).next_run_at=now+timedelta(hours=1)
        running=CreativeFlowJob(creative_flow_id=fid,stage='VIDEO_ANALYSIS',status='RUNNING',key='running',started_at=now)
        s.add(running)
        for i in range(4):s.add(CreativeFlowJob(creative_flow_id=fid,stage='VIDEO_ANALYSIS',status='QUEUED',key='older'+str(i),created_at=now-timedelta(minutes=5)))
        ready=CreativeFlowJob(creative_flow_id=other,stage='VIDEO_ACQUISITION',status='QUEUED',key='ready',created_at=now-timedelta(minutes=1))
        s.add(ready);await s.commit();ready_id=str(ready.id)
    monkeypatch.setattr(flow_search,'cleanup_quarantine',AsyncMock())
    monkeypatch.setattr(flow_search,'scan_video_checks',AsyncMock())
    monkeypatch.setattr(service,'выполняется',lambda *args,**kwargs:False)
    dispatched=AsyncMock();monkeypatch.setattr(service,'enqueue',dispatched)
    await service.scan_flows()
    assert any(call.kwargs.get('job_id')==ready_id for call in dispatched.await_args_list)
    async with SessionMaker() as s:
        blocked={str(j.id) for j in await s.scalars(select(CreativeFlowJob).where(CreativeFlowJob.creative_flow_id==fid))}
    assert not any(call.kwargs.get('job_id') in blocked for call in dispatched.await_args_list)


async def test_requested_creation_and_its_variants_precede_background_checks(auth_client,monkeypatch):
    fid,cid,iid,owner=await strict_flow(auth_client,monkeypatch)
    from app.db.models import CreativeCandidate
    now=datetime.now(UTC)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,fid);flow.next_run_at=now+timedelta(hours=1)
        background=CreativeCandidate(user_id=owner,provider='youtube',provider_reference_id='background1',url='https://youtube.com/watch?v=background1',title='Background')
        s.add(background);await s.flush()
        bg=await service.attach_idea(s,flow,background)
        child=FlowItem(creative_flow_id=fid,candidate_id=cid,parent_id=iid,kind='VARIANT',stage='CREATING',dedup_key='test-child',title='Selected child')
        s.add(child);await s.flush()
        op=DownloadSourceJob(creative_flow_id=fid,candidate_id=cid,item_id=iid,provider='youtube',source_url='https://youtube.com/watch?v=abcdefghijk',status='QUEUED')
        s.add(op)
        for n in range(4):s.add(CreativeFlowJob(creative_flow_id=fid,entity_id=bg.id,stage='VIDEO_ANALYSIS',status='QUEUED',key='bg'+str(n),created_at=now-timedelta(minutes=2)))
        direct=CreativeFlowJob(creative_flow_id=fid,entity_id=iid,stage='VIDEO_ANALYSIS',status='QUEUED',key='selected',created_at=now)
        downstream=CreativeFlowJob(creative_flow_id=fid,entity_id=child.id,stage='ADVANCE',status='QUEUED',key='child',created_at=now+timedelta(seconds=1))
        s.add_all([direct,downstream]);await s.commit();expected=[str(direct.id),str(downstream.id)]
    monkeypatch.setattr(flow_search,'cleanup_quarantine',AsyncMock());monkeypatch.setattr(flow_search,'scan_video_checks',AsyncMock())
    monkeypatch.setattr(service,'выполняется',lambda *args,**kwargs:False)
    dispatched=AsyncMock();monkeypatch.setattr(service,'enqueue',dispatched)
    await service.scan_flows()
    # One claim per flow: enqueueing both at once lets the second worker lose
    # the existing flow lock. After the selected check finishes, its variant
    # must still precede every older background check on the next scan.
    assert [call.kwargs['job_id'] for call in dispatched.await_args_list]==expected[:1]
    async with SessionMaker() as s:
        (await s.get(CreativeFlowJob,UUID(expected[0]))).status='SUCCEEDED'
        await s.commit()
    await service.scan_flows()
    assert [call.kwargs['job_id'] for call in dispatched.await_args_list][:2]==expected


async def test_rejected_semantics_never_acquires_file_and_is_hidden(auth_client,monkeypatch):
    fid,cid,iid,owner=await strict_flow(auth_client,monkeypatch)
    mocked=AsyncMock(return_value=CandidateSemanticAnalysis(topic_match_score=10,format_match_score=50,emotion_match_score=20,
        visual_match_score=20,short_form_fit_score=50,overall_relevance_score=20,reasons=['Не та тема']))
    monkeypatch.setattr(search.CandidateSemanticReranker,'analyze',mocked)
    response=await start(auth_client,fid,cid)
    assert response.status_code==202,response.text
    await prepare(iid)
    async with SessionMaker() as s:
        assert (await s.get(FlowItem,iid)).stage=='REJECTED'
        assert await s.scalar(select(func.count()).select_from(ImportJob))==0
        assert await s.scalar(select(func.count()).select_from(CreativeSource))==0
    assert (await auth_client.get(f'/auto-creatives/flows/{fid}/items')).json()==[]
    assert len((await auth_client.get(f'/auto-creatives/flows/{fid}/items?include_rejected=true')).json())==1


async def test_rejected_gate_and_wrong_file_cannot_be_used_even_with_rights(auth_client,monkeypatch):
    fid,cid,iid,owner=await strict_flow(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,fid);item=await s.get(FlowItem,iid)
        brief=search.brief_for(flow)
        check=VideoSuitabilityAnalysis(creative_flow_id=fid,candidate_id=cid,brief_hash=search.brief_hash(brief),brief_json=brief.model_dump(),status='REJECT',result_json=result().model_dump())
        s.add(check);await s.commit()
        with pytest.raises(Invalid,match='проверку|отклонено'):await service.usable_source(s,flow,item)
        check.status='WARN';await s.commit()
        with pytest.raises(Invalid) as exc:await flow_search.require_gate(s,flow,item,auto=True)
        assert exc.value.code=='VIDEO_GATE_WARNINGS'
    response=await auth_client.post(f'/candidates/{cid}/feedback',json={})
    assert response.status_code==404


async def test_feedback_rejects_future_creation_and_does_not_touch_other_owner(auth_client,monkeypatch):
    fid,cid,iid,owner=await strict_flow(auth_client,monkeypatch)
    recorded=await auth_client.post(f'/auto-creatives/candidates/{cid}/feedback',json={'creativeFlowId':str(fid),'feedbackType':'WATERMARK'})
    assert recorded.status_code==200,recorded.text
    assert (await start(auth_client,fid,cid)).json()['code']=='CANDIDATE_REJECTED'
    unknown=await auth_client.post(f'/auto-creatives/candidates/{uuid4()}/feedback',json={'creativeFlowId':str(fid),'feedbackType':'SUITABLE'})
    assert unknown.status_code==404


async def test_acquisition_failure_exposes_fallback_and_does_not_retry_itself(auth_client,monkeypatch):
    fid,cid,iid,owner=await strict_flow(auth_client,monkeypatch)
    monkeypatch.setattr(search.CandidateSemanticReranker,'analyze',AsyncMock(return_value=CandidateSemanticAnalysis(
        topic_match_score=90,format_match_score=90,emotion_match_score=90,visual_match_score=90,short_form_fit_score=90,overall_relevance_score=90,reasons=['Test fixture'])))
    operation=(await start(auth_client,fid,cid)).json();await prepare(iid)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,fid);item=await s.get(FlowItem,iid)
        await flow_search.acquire_for_gate(s,flow,item)
        imported=await s.scalar(select(ImportJob));imported.status=ImportStatus.failed
        imported.error_code='SOURCE_UNAVAILABLE';imported.error_message='Provider did not return a file'
        await s.commit();await flow_search.run_video_gate(s,flow,item)
    failed=(await auth_client.get('/auto-creatives/operations/'+operation['operation_id'])).json()
    assert failed['manual_upload_required'] and failed['video_check']['status']=='FAILED'
    again=(await start(auth_client,fid,cid)).json()
    assert again['operation_id']==operation['operation_id']
    async with SessionMaker() as s:
        assert await s.scalar(select(func.count()).select_from(ImportJob))==1
        assert await s.scalar(select(func.count()).select_from(CreativeSource))==0


async def test_daily_ai_budget_reservation_is_atomic(auth_client,monkeypatch):
    monkeypatch.setattr(settings,'mining_ai_analysis_limit_daily',2)
    async with SessionMaker() as s:owner=await s.scalar(select(User.id))
    attempts=await asyncio.gather(*(search.claim_ai_call(owner,uuid4(),'test') for _ in range(3)),return_exceptions=True)
    assert sum(v is None for v in attempts)==2
    assert sum(isinstance(v,search.SemanticAnalysisError) for v in attempts)==1


async def test_zero_ai_limit_accepts_requests_after_100_and_keeps_audit(auth_client,monkeypatch):
    monkeypatch.setattr(settings,'mining_ai_analysis_limit_daily',0)
    monkeypatch.setattr(settings,'mining_ai_analysis_limit_temporary_until',None)
    async with SessionMaker() as s:
        owner=await s.scalar(select(User.id))
        s.add_all([MiningAuditEvent(user_id=owner,event_type='creative_ai_call',details_json={}) for _ in range(100)])
        await s.commit()
    await search.claim_ai_call(owner,uuid4(),'after-cap-disabled')
    async with SessionMaker() as s:
        assert await s.scalar(select(func.count()).select_from(MiningAuditEvent).where(MiningAuditEvent.event_type=='creative_ai_call'))==101


def test_ai_limit_configuration_accepts_unlimited_but_rejects_negative():
    from app.core.config import Settings
    from pydantic import ValidationError
    assert Settings(AI_ANALYSIS_LIMIT_DAILY=0).effective_mining_ai_limit()==0
    with pytest.raises(ValidationError):Settings(AI_ANALYSIS_LIMIT_DAILY=-1)


async def test_zero_ai_limit_also_allows_legacy_reference_analysis(auth_client,monkeypatch):
    from app.services.creative_mining import queue_reference_analysis
    fid,cid,iid,owner=await seed(auth_client,'OWNED')
    monkeypatch.setattr(settings,'mining_ai_analysis_limit_daily',0)
    monkeypatch.setattr(settings,'mining_ai_analysis_limit_temporary_until',None)
    monkeypatch.setattr(settings,'creative_mining_enabled',True)
    monkeypatch.setattr(settings,'creative_text_api_key','fixture-no-network')
    async with SessionMaker() as s:
        candidate=await s.get(CreativeCandidate,cid)
        s.add_all([StudioMediaJob(user_id=owner,kind='mining_analysis',status='failed',payload_json={}) for _ in range(100)])
        await s.flush()
        job=await queue_reference_analysis(s,candidate)
        assert job is not None and job.status=='queued'


async def test_assisted_respects_reference_only_and_reuses_known_rights(auth_client,monkeypatch):
    fid,cid,iid,owner=await strict_flow(auth_client,monkeypatch)
    create=AsyncMock();monkeypatch.setattr(sources,'request_creation',create)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,fid);item=await s.get(FlowItem,iid)
        flow.settings_json={**flow.settings_json,'executionMode':'ASSISTED'}
        item.data_json={'usageMode':'REFERENCE_ONLY'};await s.commit()
        await flow_search.create_when_allowed(s,flow,item,SimpleNamespace(status='PASS'))
        create.assert_not_awaited()
        item.data_json={};await s.commit()
        await flow_search.create_when_allowed(s,flow,item,SimpleNamespace(status='WARN'))
        create.assert_not_awaited()
        await flow_search.create_when_allowed(s,flow,item,SimpleNamespace(status='PASS'))
        create.assert_awaited_once()


async def test_existing_selected_source_can_be_rechecked_after_migration(auth_client,monkeypatch):
    fid,cid,iid,owner=await strict_flow(auth_client,monkeypatch)
    monkeypatch.setattr(search.CandidateSemanticReranker,'analyze',AsyncMock(return_value=CandidateSemanticAnalysis(
        topic_match_score=90,format_match_score=90,emotion_match_score=90,visual_match_score=90,short_form_fit_score=90,overall_relevance_score=90,reasons=['Test fixture'])))
    async with SessionMaker() as s:
        old=StudioMediaJob(user_id=owner,kind='creative_analysis',status='ready',payload_json={},result_json={})
        s.add(old);await s.flush()
        item=await s.get(FlowItem,iid);item.stage='SELECTED';item.analysis_job_id=old.id;item.error_message='Old OCR error'
        await s.commit()
    response=await auth_client.post(f'/auto-creatives/candidates/{cid}/analyze',json={'creativeFlowId':str(fid)})
    assert response.status_code==202,response.text
    async with SessionMaker() as s:
        item=await s.get(FlowItem,iid)
        assert item.stage=='CHECKING' and item.data_json['videoCheckPreviousStage']=='SELECTED'
        assert item.error_message is None


@pytest.mark.parametrize('cached_checksum',[None,'test-checksum','changed-checksum'])
@pytest.mark.parametrize('linked',[True,False])
async def test_video_retry_reports_actual_phase_without_old_ocr_error(auth_client,monkeypatch,cached_checksum,linked):
    fid,cid,iid,owner=await strict_flow(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,fid);brief=search.brief_for(flow)
        asset=MediaAsset(user_id=owner,type='video',status='ready',source_path='studio/quarantine/progress.mp4',
            filename='progress.mp4',size_bytes=123,duration_ms=43000,mime_type='video/mp4')
        cached_words=[{'word':'Test','start':.2,'end':.5}]
        if cached_checksum:asset.metadata_json={'videoGateWords':cached_words,'videoGateChecksum':cached_checksum}
        s.add(asset);await s.flush()
        check=VideoSuitabilityAnalysis(creative_flow_id=fid,candidate_id=cid,asset_id=asset.id,
            brief_hash=search.brief_hash(brief),brief_json=brief.model_dump(),status='ACQUIRED')
        op=DownloadSourceJob(creative_flow_id=fid,candidate_id=cid,item_id=iid,provider='youtube',
            source_url='https://www.youtube.com/watch?v=abcdefghijk',status='BLOCKED',progress=20,
            error_code='AI_ANALYSIS_FAILED',error_message='Old OCR error')
        s.add_all([check,op]);await s.flush()
        item=await s.get(FlowItem,iid);item.stage='CHECKING'
        item.data_json={**item.data_json,'videoGateId':str(check.id),**({'operationId':str(op.id)} if linked else {})}
        await s.commit()
        monkeypatch.setattr(sources,'validate_file',AsyncMock(return_value=(SimpleNamespace(has_audio=True),'test-checksum',123)))
        monkeypatch.setattr('app.services.studio_render.detect_scenes',AsyncMock(return_value=[{'start':0,'end':43}]))
        monkeypatch.setattr('app.services.subtitles.available',lambda:True)
        transcribed=[]
        def transcribe(*args,**kwargs):
            transcribed.append(True)
            assert check.result_json['step']=='SPEECH_RECOGNITION'
            return []
        monkeypatch.setattr('app.services.subtitles.source_timings',transcribe)
        async def analyze(*args,progress,**kwargs):
            assert check.result_json['step']=='FRAME_ANALYSIS'
            assert kwargs['words']==(cached_words if cached_checksum=='test-checksum' else [])
            for current in [8,16,24,32,40,41]:
                await progress('Frame analysis',current,41)
                payload=await sources.operation_data(s,op)
                assert payload['status']=='VIDEO_CHECK'
                assert payload['error_code'] is None and payload['error_message'] is None
                assert payload['manual_upload_required'] is False
                assert payload['video_check']['source_downloaded'] and payload['video_check']['file_validated']
                assert payload['video_check']['framesChecked']==current
            # A real concurrent operator update must survive the long AI call.
            async with SessionMaker() as operator_session:
                updated=await operator_session.get(FlowItem,iid)
                updated.data_json={**updated.data_json,'operatorSelection':'keep-current-selection'}
                await operator_session.commit()
            return {**result().model_dump(),'video_analyzed':True,'sampling_complete':True,'frame_count':41}
        monkeypatch.setattr(gate.VideoSuitabilityAnalyzer,'analyze',analyze)
        await flow_search.run_video_gate(s,flow,item)
        assert len(transcribed)==(0 if cached_checksum=='test-checksum' else 1)
        assert check.status=='PASS',check.error_message
        assert item.stage=='DOWNLOADING' and op.status=='VALIDATING'
        assert item.data_json['operationId']==str(op.id)
        assert item.data_json['operatorSelection']=='keep-current-selection'
        payload=await sources.operation_data(s,op)
        assert payload['video_check']['status']=='PASS' and payload['variants_planned']==0
        check.status='REJECT';check.result_json={**check.result_json,'decision':'REJECT','reasons':['Foreign watermark']}
        await s.commit()
        payload=await sources.operation_data(s,op)
        assert payload['status']=='BLOCKED' and payload['error_message']=='Foreign watermark'
        assert payload['manual_upload_required'] is False


@pytest.mark.parametrize('revoked',[False,True])
async def test_passed_recheck_can_resume_the_same_explicit_creation_request(auth_client,monkeypatch,revoked):
    fid,cid,iid,owner=await strict_flow(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,fid);brief=search.brief_for(flow)
        check=VideoSuitabilityAnalysis(creative_flow_id=fid,candidate_id=cid,brief_hash=search.brief_hash(brief),
            brief_json=brief.model_dump(),status='WARN',result_json={'decision':'WARN'})
        op=DownloadSourceJob(creative_flow_id=fid,candidate_id=cid,item_id=iid,provider='youtube',
            source_url='https://www.youtube.com/watch?v=abcdefghijk',status='BLOCKED',error_code='VIDEO_GATE_REJECTED')
        s.add_all([check,op]);await s.flush()
        item=await s.get(FlowItem,iid);item.stage='IDEAS'
        item.data_json={'videoGateId':str(check.id),**({'usageMode':'REFERENCE_ONLY'} if revoked else {})}
        await s.commit()
        resolved=await flow_search.creation_operation(s,flow,item)
        assert (resolved is None)==revoked
        if revoked:
            assert 'operationId' not in item.data_json
            assert op.status=='BLOCKED'
            return
        response=await start(auth_client,fid,cid)
        assert response.status_code==202,response.text
        body=response.json()
        assert body['operation_id']==str(op.id) and body['status']=='QUEUED'
        assert body['error_message'] is None and body['manual_upload_required'] is False
        assert await s.scalar(select(func.count()).select_from(DownloadSourceJob))==1


async def test_scene_understanding_uses_same_daily_budget(monkeypatch):
    from app.services import creative_understanding as understanding
    reserve=AsyncMock(side_effect=search.SemanticAnalysisError('Quota exhausted'))
    monkeypatch.setattr(search,'claim_ai_call',reserve)
    token=understanding.flow_ai_scope.set((uuid4(),uuid4()))
    try:
        with pytest.raises(search.SemanticAnalysisError,match='Quota'):
            await understanding._response('scene-test',{},[],'')
    finally:understanding.flow_ai_scope.reset(token)
    reserve.assert_awaited_once()


async def test_auto_is_off_by_default_and_requires_proven_assisted_run(auth_client,monkeypatch):
    fid,cid,iid,owner=await strict_flow(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,fid)
        flow.settings_json={**flow.settings_json,'executionMode':'AUTO','campaignId':'test','accountGroupIds':['test']}
        await s.commit()
        monkeypatch.setattr(settings,'auto_creatives_auto_enabled',False)
        with pytest.raises(Invalid) as exc:await service.validate_start(s,flow)
        assert exc.value.code=='ASSISTED_REQUIRED'
        monkeypatch.setattr(settings,'auto_creatives_auto_enabled',True)
        with pytest.raises(Invalid) as exc:await service.validate_auto_settings(s,flow)
        assert exc.value.code=='ASSISTED_REQUIRED'


async def test_quarantine_cannot_be_selected_in_studio_and_expired_reject_is_deleted(auth_client,monkeypatch):
    fid,cid,iid,owner=await strict_flow(auth_client,monkeypatch)
    key='studio/quarantine/test-only-rejected.mp4'
    path=storage.path(key);path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(b'test-only-invalid-video')
    async with SessionMaker() as s:
        asset=MediaAsset(user_id=owner,type='video',status='ready',source_path=key,filename='test.mp4',size_bytes=23,
            metadata_json={'quarantine':True},duration_ms=32000,mime_type='video/mp4')
        s.add(asset);await s.flush();aid=asset.id
        flow=await s.get(CreativeFlow,fid);brief=search.brief_for(flow)
        s.add(VideoSuitabilityAnalysis(creative_flow_id=fid,candidate_id=cid,asset_id=aid,brief_hash=search.brief_hash(brief),
            brief_json=brief.model_dump(),status='REJECT',result_json={},expires_at=datetime.now(UTC)-timedelta(seconds=1)))
        await s.commit()
    assert not any(a['id']==str(aid) for a in (await auth_client.get('/studio/assets')).json())
    project=await auth_client.post('/studio/projects',json={'name':'Must not render quarantine','assetIds':[str(aid)]})
    assert project.status_code==422 and project.json()['code']=='VIDEO_GATE_REQUIRED'
    async with SessionMaker() as s:
        await flow_search.cleanup_quarantine(s)
        assert not path.exists()
        assert (await s.get(MediaAsset,aid)).status.value=='error'


def test_precision_calculator_requires_100_independent_labels_and_full_top20():
    from evaluate_creative_search import evaluate
    labels=[{'candidate_id':str(i),'source_url':'https://fixture.invalid/'+str(i),'suitable':i<15} for i in range(100)]
    run=[{'search_run_id':'test-only','candidate_ids':[str(i) for i in range(20)]}]
    assert evaluate(labels,run)['runs'][0]['precision_at_20']==.75
    assert evaluate(labels,run)['passed']
    labels[0]['suitable']=False
    assert not evaluate(labels,run)['passed']
    with pytest.raises(ValueError):evaluate(labels[:99],run)


@pytest.mark.real_ffmpeg
@pytest.mark.parametrize('audio_duration',[None,6,16])
async def test_video_analyzer_supplies_actual_frames_to_model(tmp_path,monkeypatch,audio_duration):
    source=tmp_path/'observed.mp4'
    args=[ff.ffmpeg_bin(),'-f','lavfi','-i','testsrc2=s=320x180:r=8:d=4']
    if audio_duration:args+=['-f','lavfi','-i',f'sine=frequency=440:duration={audio_duration}','-c:a','aac']
    subprocess.run([*args,'-c:v','libx264','-preset','ultrafast','-y',str(source)],check=True,capture_output=True,timeout=30)
    calls=[]
    def ocr(image):
        with Image.open(io.BytesIO(image)) as frame:frame.verify()
        return []
    monkeypatch.setattr(gate,'ocr_frame',ocr)
    async def model(cls,name,content,instructions,**kwargs):
        calls.append((name,content))
        if cls is gate.FrameBatch:
            meta=json.loads(content[0]['text'])
            batch=gate.FrameBatch(frames=[gate.FrameObservation(frame_id=i,summary='Observed moving test pattern',main_subject_box=[0,0,1,1],overlays=[]) for i in meta['frameIds']])
            kwargs['validate'](batch);return batch
        return result()
    monkeypatch.setattr(gate,'ask_model',model)
    checked=await gate.VideoSuitabilityAnalyzer().analyze(source,SearchBrief(),owner=uuid4(),flow_id=uuid4(),scenes=[{'start':0,'end':4}])
    images=[c for _,content in calls for c in content if c['type']=='input_image']
    assert len(images)==checked['frame_count'] and len(images)>=8
    assert len({c['image_url'] for c in images})>3
    assert checked['video_analyzed'] and checked['sampling_complete']
    assert max(checked['frame_times'])==3.875
    if audio_duration:
        assert (await ff.probe(source)).duration>=audio_duration

