"""A failed import record cannot discard bytes that still pass full file checks."""
import hashlib,subprocess
from uuid import uuid4
from unittest.mock import AsyncMock
import pytest
from sqlalchemy import select,func
from app.db.base import SessionMaker
from app.db.models import MediaAsset,ImportJob,ImportStatus
from app.db.auto_creative_models import CreativeFlow,FlowItem,DownloadSourceJob,VideoSuitabilityAnalysis,FlowSource
from app.schemas.auto_creatives import CandidateCreation
from app.services import auto_creative_sources as sources,auto_creative_search as search,ffmpeg as ff
from app.services.creative_search import brief_for,brief_hash
from app.services.storage import storage
from test_creative_search_gate import strict_flow,result


async def retained_fixture(client,monkeypatch,status='failed',changed=False):
    fid,cid,iid,owner=await strict_flow(client,monkeypatch)
    # This fixture checks real file validation and source promotion, not the
    # separate montage worker. Do not start it during SQLite schema teardown.
    monkeypatch.setattr('app.services.auto_creatives.plan_item',AsyncMock())
    path=storage.path('fixtures/retained-'+str(uuid4())+'.mp4');path.parent.mkdir(parents=True,exist_ok=True)
    subprocess.run([ff.ffmpeg_bin(),'-v','error','-f','lavfi','-i','testsrc2=size=128x224:rate=10',
        '-t','16','-c:v','libx264','-preset','ultrafast','-y',str(path)],check=True,capture_output=True,timeout=30)
    digest=hashlib.sha256(path.read_bytes()).hexdigest()
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,fid);brief=brief_for(flow)
        asset=MediaAsset(user_id=owner,type='video',status='ready',source_path=str(path.relative_to(storage.path(''))),
            filename='retained.mp4',mime_type='video/mp4',size_bytes=path.stat().st_size,duration_ms=16000,
            metadata_json={'quarantine':True})
        session.add(asset);await session.flush()
        imported=ImportJob(user_id=owner,source_type='external_provider',provider='youtube',
            source_url='https://www.youtube.com/watch?v=abcdefghijk',status=status,media_asset_id=asset.id,
            error_code='YOUTUBE_DOWNLOAD_FAILED' if status=='failed' else None)
        session.add(imported);await session.flush()
        gate=VideoSuitabilityAnalysis(creative_flow_id=fid,candidate_id=cid,asset_id=asset.id,import_job_id=imported.id,
            brief_hash=brief_hash(brief),brief_json=brief.model_dump(),status='PASS',
            result_json={'video_analyzed':True,'sampling_complete':True,'checksum':'changed' if changed else digest})
        session.add(gate);await session.flush()
        op=DownloadSourceJob(creative_flow_id=fid,candidate_id=cid,item_id=iid,status='DOWNLOADING',
            provider='youtube',source_url=imported.source_url,import_job_id=imported.id)
        session.add(op);await session.flush()
        item=await session.get(FlowItem,iid);item.stage='DOWNLOADING'
        item.data_json={**item.data_json,'videoGateId':str(gate.id),'operationId':str(op.id)}
        await session.commit()
        return fid,iid,op.id,gate.id,imported.id,asset.id


@pytest.mark.parametrize('status,changed,expected',[
    ('failed',False,'COMPLETED'),('ready',False,'COMPLETED'),('failed',True,'BLOCKED'),('cancelled',False,'FAILED')])
async def test_retained_file_requires_unchanged_checksum_and_respects_cancellation(auth_client,monkeypatch,status,changed,expected):
    fid,iid,oid,gid,import_id,aid=await retained_fixture(auth_client,monkeypatch,status,changed)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,fid);item=await session.get(FlowItem,iid);op=await session.get(DownloadSourceJob,oid)
        await sources.advance_download(session,flow,item)
        assert op.status==expected
        assert (await session.get(ImportJob,import_id)).status.value==status,'Preserve the historical importer state'
        assert await session.scalar(select(func.count()).select_from(ImportJob))==1,'No repeated download'
        if expected=='COMPLETED':
            assert (await session.get(FlowSource,item.source_id)).asset_id==aid
            assert not (await session.get(MediaAsset,aid)).metadata_json['quarantine']
        else:
            assert item.source_id is None and (await session.get(MediaAsset,aid)).metadata_json['quarantine']
            if changed:assert op.error_code=='SOURCE_FILE_CHANGED'


async def test_retry_does_not_reset_import_that_supplied_the_verified_gate(auth_client,monkeypatch):
    fid,iid,oid,gid,import_id,aid=await retained_fixture(auth_client,monkeypatch,'ready')
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,fid);item=await session.get(FlowItem,iid);op=await session.get(DownloadSourceJob,oid)
        op.status='FAILED';op.error_code='SOURCE_FILE_INVALID';await session.commit()
        await sources.request_creation(session,flow,item,CandidateCreation(creative_flow_id=fid,retry=True),flow.user_id)
        imported=await session.get(ImportJob,import_id)
        assert imported.status==ImportStatus.ready and imported.media_asset_id==aid


async def test_fresh_gate_rechecks_retained_bytes_even_when_import_history_failed(auth_client,monkeypatch):
    fid,iid,oid,gid,import_id,aid=await retained_fixture(auth_client,monkeypatch)
    monkeypatch.setattr('app.services.studio_render.detect_scenes',AsyncMock(return_value=[{'start':0,'end':16}]))
    monkeypatch.setattr('app.services.subtitles.available',lambda:False)
    analyze=AsyncMock(return_value={**result().model_dump(),'video_analyzed':True,'sampling_complete':True,'frame_count':10})
    monkeypatch.setattr('app.services.video_suitability.VideoSuitabilityAnalyzer.analyze',analyze)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,fid);item=await session.get(FlowItem,iid);gate=await session.get(VideoSuitabilityAnalysis,gid)
        gate.asset_id=None;gate.import_job_id=None;gate.status='QUEUED';gate.result_json={};await session.commit()
        await search.acquire_for_gate(session,flow,item)
        assert gate.asset_id==aid and gate.import_job_id==import_id and gate.status=='ACQUIRED'
        await search.run_video_gate(session,flow,item)
        assert gate.status=='PASS' and analyze.await_count==1
        assert gate.result_json['checksum'] and gate.result_json['video_analyzed']
        assert (await session.get(ImportJob,import_id)).status==ImportStatus.failed
        assert await session.scalar(select(func.count()).select_from(ImportJob))==1


async def test_gate_history_recovers_cleared_import_link_before_starting_another_download(auth_client,monkeypatch):
    fid,iid,oid,gid,import_id,aid=await retained_fixture(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,fid);item=await session.get(FlowItem,iid)
        old=await session.get(VideoSuitabilityAnalysis,gid);old.brief_hash='previous-policy'
        imported=await session.get(ImportJob,import_id);imported.media_asset_id=None
        pending=ImportJob(user_id=flow.user_id,source_type='external_provider',provider='youtube',
            source_url=imported.source_url,status='queued')
        brief=brief_for(flow)
        fresh=VideoSuitabilityAnalysis(creative_flow_id=fid,candidate_id=item.candidate_id,
            brief_hash=brief_hash(brief),brief_json=brief.model_dump(),status='QUEUED')
        session.add_all([pending,fresh]);await session.flush()
        item.data_json={**item.data_json,'videoGateId':str(fresh.id)};await session.commit()
        await search.acquire_for_gate(session,flow,item)
        assert fresh.status=='ACQUIRED' and fresh.asset_id==aid and fresh.import_job_id==import_id
        assert (await session.get(ImportJob,import_id)).media_asset_id is None
        assert await session.scalar(select(func.count()).select_from(ImportJob))==2
        assert not fresh.result_json.get('video_analyzed'),'Old PASS is not a new verification'


async def test_gate_history_cache_respects_owner_url_expiry_and_cancellation(auth_client,monkeypatch):
    fid,iid,oid,gid,import_id,aid=await retained_fixture(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,fid);imported=await session.get(ImportJob,import_id)
        asset=await session.get(MediaAsset,aid);gate=await session.get(VideoSuitabilityAnalysis,gid)
        imported.media_asset_id=None;await session.flush();url=imported.source_url
        assert (await sources.cached_import_asset(session,flow.user_id,url))[1].id==aid
        assert await sources.cached_import_asset(session,uuid4(),url) is None
        assert await sources.cached_import_asset(session,flow.user_id,url+'&different') is None
        imported.status=ImportStatus.cancelled;await session.flush()
        assert await sources.cached_import_asset(session,flow.user_id,url) is None
        imported.status=ImportStatus.failed;gate.status='REJECT';await session.flush()
        assert await sources.cached_import_asset(session,flow.user_id,url) is None
        gate.status='PASS';asset.metadata_json={**asset.metadata_json,'quarantineExpired':True};await session.flush()
        assert await sources.cached_import_asset(session,flow.user_id,url) is None


async def test_failed_queued_import_recovers_through_normal_gate_job_without_manual_retry(auth_client,monkeypatch):
    fid,iid,oid,gid,import_id,aid=await retained_fixture(auth_client,monkeypatch)
    monkeypatch.setattr('app.services.studio_render.detect_scenes',AsyncMock(return_value=[{'start':0,'end':16}]))
    monkeypatch.setattr('app.services.subtitles.available',lambda:False)
    analyze=AsyncMock(return_value={**result().model_dump(),'video_analyzed':True,'sampling_complete':True,'frame_count':10})
    monkeypatch.setattr('app.services.video_suitability.VideoSuitabilityAnalyzer.analyze',analyze)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,fid);item=await session.get(FlowItem,iid)
        old=await session.get(VideoSuitabilityAnalysis,gid);old.brief_hash='previous-policy'
        imported=await session.get(ImportJob,import_id);imported.media_asset_id=None
        failed=ImportJob(user_id=flow.user_id,source_type='external_provider',provider='youtube',
            source_url=imported.source_url,status='failed',error_code='YOUTUBE_DOWNLOAD_FAILED')
        session.add(failed);await session.flush();brief=brief_for(flow)
        fresh=VideoSuitabilityAnalysis(creative_flow_id=fid,candidate_id=item.candidate_id,
            brief_hash=brief_hash(brief),brief_json=brief.model_dump(),status='ACQUIRING',import_job_id=failed.id)
        session.add(fresh);await session.flush();item.data_json={**item.data_json,'videoGateId':str(fresh.id)}
        await session.commit();await search.run_video_gate(session,flow,item)
        assert fresh.status=='PASS' and fresh.asset_id==aid and fresh.import_job_id==import_id
        assert analyze.await_count==1 and fresh.result_json['checksum']==old.result_json['checksum']
        assert await session.scalar(select(func.count()).select_from(ImportJob))==2


@pytest.mark.parametrize('previous_stage',['SKIPPED','NEEDS_ATTENTION'])
async def test_retry_reenters_active_scanner_instead_of_waiting_forever(auth_client,monkeypatch,previous_stage):
    from app.db.auto_creative_models import CreativeFlowJob
    fid,iid,oid,gid,import_id,aid=await retained_fixture(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,fid);item=await session.get(FlowItem,iid);gate=await session.get(VideoSuitabilityAnalysis,gid)
        item.stage=previous_stage;gate.status='FAILED';gate.error_code='YOUTUBE_DOWNLOAD_FAILED'
        item.data_json={**item.data_json,'semanticAnalysis':{'status':'COMPLETED','briefHash':brief_hash(brief_for(flow)),
            'topic_match_score':90,'format_match_score':90,'emotion_match_score':90,'visual_match_score':90,
            'short_form_fit_score':90,'overall_relevance_score':90,'reasons':['Fixture']}}
        await session.commit();await search.request_video_check(session,flow,item,retry=True)
        assert item.stage=='CHECKING' and item.error_message is None
        gate.status='ACQUIRING';await session.commit()
        await search.scan_video_checks(session,flow);await search.scan_video_checks(session,flow)
        jobs=list(await session.scalars(select(CreativeFlowJob).where(CreativeFlowJob.creative_flow_id==fid,
            CreativeFlowJob.stage=='VIDEO_ANALYSIS',CreativeFlowJob.entity_id==iid)))
        assert len(jobs)==1,'A finished import must wake the ordinary scanner exactly once'


async def test_skip_during_file_validation_cannot_promote_the_source(auth_client,monkeypatch):
    fid,iid,oid,gid,import_id,aid=await retained_fixture(auth_client,monkeypatch)
    validate=sources.validate_file
    async def skip_after_decode(*args):
        result=await validate(*args)
        async with SessionMaker() as operator:
            item=await operator.get(FlowItem,iid);item.stage='SKIPPED';await operator.commit()
        return result
    monkeypatch.setattr(sources,'validate_file',skip_after_decode)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,fid);item=await session.get(FlowItem,iid)
        await sources.advance_download(session,flow,item)
        assert item.stage=='SKIPPED' and item.source_id is None
        assert (await session.get(MediaAsset,aid)).metadata_json['quarantine']


async def test_skip_during_ai_check_is_not_undone_when_the_result_returns(auth_client,monkeypatch):
    fid,iid,oid,gid,import_id,aid=await retained_fixture(auth_client,monkeypatch)
    monkeypatch.setattr('app.services.studio_render.detect_scenes',AsyncMock(return_value=[{'start':0,'end':16}]))
    monkeypatch.setattr('app.services.subtitles.available',lambda:False)
    async def skip_during_analysis(*args,**kwargs):
        async with SessionMaker() as operator:
            item=await operator.get(FlowItem,iid);item.stage='SKIPPED';await operator.commit()
        return {**result().model_dump(),'video_analyzed':True,'sampling_complete':True,'frame_count':10}
    monkeypatch.setattr('app.services.video_suitability.VideoSuitabilityAnalyzer.analyze',skip_during_analysis)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,fid);item=await session.get(FlowItem,iid);gate=await session.get(VideoSuitabilityAnalysis,gid)
        gate.status='ACQUIRED';item.stage='CHECKING';await session.commit()
        await search.run_video_gate(session,flow,item)
        assert gate.status=='PASS' and item.stage=='SKIPPED' and item.source_id is None
        await sources.prepare_download(session,flow,item);await sources.advance_download(session,flow,item)
        assert item.stage=='SKIPPED' and item.source_id is None
