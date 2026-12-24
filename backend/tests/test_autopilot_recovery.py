"""Recovery must advance other material without weakening file QA or consent."""
from datetime import UTC,datetime,timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID,uuid4
import pytest
from sqlalchemy import select
from app.core.errors import Invalid
from app.db.base import SessionMaker
from app.db.models import MediaAsset,CreativeCandidate,utcnow
from app.db.auto_creative_models import CreativeFlow,FlowSource,FlowItem,CreativeFlowJob
from app.db.autopilot_models import AutoCreativeException
from app.services import auto_creative_search as search,autopilot_orchestrator as orchestrator
from app.services.autopilot_config import update_state,state
from app.services.storage import storage
from test_autopilot_contract import setup


async def own_file(session,flow,index=0):
    asset=MediaAsset(user_id=flow.user_id,type='video',source_path=f'fixtures/selected-{index}.mp4',
        filename='youtube-selected-source.mp4',mime_type='video/mp4',size_bytes=1,duration_ms=29000,status='ready')
    session.add(asset);await session.flush()
    path=storage.path(asset.source_path);path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(b'fixture')
    candidate=CreativeCandidate(user_id=flow.user_id,provider='own_storage',provider_reference_id=str(asset.id),
        url='nerra://asset/'+str(asset.id),title=asset.filename,duration_seconds=29,metadata_json={'rightsStatus':'OWNED'})
    session.add(candidate);await session.flush()
    source=FlowSource(creative_flow_id=flow.id,asset_id=asset.id,candidate_id=candidate.id,
        usage_type='OWNED',rights_status='OWNED',rights_confirmed=True,usage_mode='DIRECT_SOURCE')
    session.add(source);await session.flush()
    return asset,candidate,source


async def test_selected_file_with_generic_filename_goes_to_real_file_gate_not_metadata_model(auth_client,monkeypatch):
    _,data=await setup(auth_client,monkeypatch)
    model=AsyncMock(side_effect=AssertionError('A filename is not content evidence'))
    monkeypatch.setattr(search.CandidateSemanticReranker,'analyze',model)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,UUID(data['id']));asset,candidate,source=await own_file(s,flow)
        item=FlowItem(creative_flow_id=flow.id,candidate_id=candidate.id,source_id=source.id,dedup_key='own-file')
        s.add(item);await s.commit()
        gate=await search.request_video_check(s,flow,item,asset=asset)
        assert gate.status=='QUEUED' and gate.asset_id==asset.id
        assert item.data_json['semanticAnalysis']['status']=='FILE_CHECK_REQUIRED'
        assert 'overall_relevance_score' not in item.data_json['semanticAnalysis']
        assert model.await_count==0
        jobs=list(await s.scalars(select(CreativeFlowJob).where(CreativeFlowJob.entity_id==item.id)))
        assert [j.stage for j in jobs]==['VIDEO_ACQUISITION']
        # A supplied file cannot bypass an actual REJECT or revoked processing rights.
        gate.status='REJECT';await s.commit()
        with pytest.raises(Invalid) as exc:await search.request_video_check(s,flow,item,asset=asset)
        assert exc.value.code=='VIDEO_GATE_REJECTED'
        source.rights_confirmed=False;await s.flush()
        assert not await search.explicit_owned_file(s,flow,candidate,asset)
        source.rights_confirmed=True;candidate.provider='youtube';await s.flush()
        assert not await search.explicit_owned_file(s,flow,candidate,asset)
        candidate.provider='own_storage';source.rights_status='BLOCKED';await s.flush()
        assert not await search.explicit_owned_file(s,flow,candidate,asset)


async def test_bad_cached_source_does_not_stop_next_source_or_escape_savepoint(auth_client,monkeypatch):
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,UUID(data['id']));flow.status='ACTIVE'
        first=await own_file(s,flow,1);second=await own_file(s,flow,2);await s.commit()
        calls=[]
        async def check(scoped,flow,item,*,asset,retry):
            calls.append(asset.id)
            # Legacy services commit internally; this must remain within the savepoint.
            await scoped.commit()
            if asset.id==first[0].id:raise Invalid('Повреждён исходник','SOURCE_FILE_INVALID')
            return SimpleNamespace(status='QUEUED')
        monkeypatch.setattr(search,'request_video_check',check)
        monkeypatch.setattr(search,'current_gate',AsyncMock(return_value=None))
        assert await orchestrator.cached_sources(s,flow,3)==1
        assert calls==[first[0].id,second[0].id]
        await s.commit()
        items=list(await s.scalars(select(FlowItem).where(FlowItem.creative_flow_id==flow.id).order_by(FlowItem.created_at)))
        assert [i.stage for i in items]==['SKIPPED','CHECKING'] and flow.status=='ACTIVE'
        errors=list(await s.scalars(select(AutoCreativeException).where(AutoCreativeException.flow_id==flow.id)))
        assert len(errors)==1 and errors[0].item_id==items[0].id


async def test_explicit_run_now_retries_are_idempotent_but_new_click_does_not_reuse_done_job(auth_client,monkeypatch):
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,UUID(data['id']));flow.status='ACTIVE'
        update_state(flow,aiUnavailableUntil=(utcnow()+timedelta(hours=1)).isoformat(),
            providerUnavailableUntil=(utcnow()+timedelta(hours=1)).isoformat())
        await s.commit()
    url=f'/auto-creatives/flows/{data["id"]}/run-now'
    first=await auth_client.post(url,headers={'Idempotency-Key':'explicit-request-1'});assert first.status_code==202,first.text
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,UUID(data['id']))
        assert not state(flow)['aiUnavailableUntil'] and not state(flow)['providerUnavailableUntil']
        job=await s.get(CreativeFlowJob,UUID(first.json()['jobId']));job.status='SUCCEEDED'
        update_state(flow,forceDiscovery=False,manualRunKey=None,providerUnavailableUntil='2026-12-09T00:00:00+00:00')
        await s.commit()
    repeated=await auth_client.post(url,headers={'Idempotency-Key':'explicit-request-1'})
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,UUID(data['id']))
        assert not state(flow)['forceDiscovery'] and state(flow)['providerUnavailableUntil']=='2026-12-09T00:00:00+00:00'
    fresh=await auth_client.post(url,headers={'Idempotency-Key':'explicit-request-2'})
    assert repeated.json()['jobId']==first.json()['jobId']
    assert fresh.status_code==202 and fresh.json()['jobId']!=first.json()['jobId']


async def test_automatic_retries_are_not_operator_exceptions_and_exhausted_generic_source_is_skipped(auth_client,monkeypatch):
    from app.services.autopilot_exceptions import list_open
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,UUID(data['id']));flow.status='ACTIVE'
        item=FlowItem(creative_flow_id=flow.id,dedup_key='remote-source',kind='IDEA',stage='DOWNLOADING')
        s.add(item);await s.flush();job=SimpleNamespace(stage='SOURCE_DOWNLOAD',error_code='SOURCE_UNAVAILABLE')
        await orchestrator.job_failed(s,flow,job,item,'Network timeout')
        assert not await list_open(s,flow) and item.data_json['autopilotRetryAt']
        row=await s.scalar(select(AutoCreativeException).where(AutoCreativeException.item_id==item.id))
        assert row.status=='RETRYING'
        await orchestrator.job_failed(s,flow,job,item,'Network timeout')
        await orchestrator.job_failed(s,flow,job,item,'Network timeout')
        assert row.status=='RESOLVED' and item.stage=='SKIPPED' and flow.status=='ACTIVE'


def test_provider_quota_waits_for_actual_reset_and_transient_errors_have_bounded_cooldown():
    from app.services.autopilot_discovery import provider_retry_at
    now=datetime(2026,12,7,23,tzinfo=UTC)
    assert provider_retry_at(['QUOTA_EXCEEDED'],now)==datetime(2026,12,8,8,tzinfo=UTC)
    assert provider_retry_at(['RATE_LIMITED'],now)==now+timedelta(minutes=15)
    assert provider_retry_at(['SOURCE_ERROR'],now)==now+timedelta(minutes=5)
    assert provider_retry_at([],now) is None


async def test_real_file_check_counts_as_preparation_but_deferred_metadata_does_not(auth_client,monkeypatch):
    from app.services.autopilot_views import buffer_state
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,UUID(data['id']))
        checking=FlowItem(creative_flow_id=flow.id,kind='IDEA',stage='CHECKING',dedup_key='checking',
            data_json={'videoGateId':str(uuid4())})
        deferred=FlowItem(creative_flow_id=flow.id,kind='IDEA',stage='CHECKING',dedup_key='metadata',
            data_json={'videoCheckDeferred':True})
        s.add_all([checking,deferred]);await s.flush()
        buffer=await buffer_state(s,flow)
        assert buffer['preparingSourceCount']==1 and buffer['readyCount']==0 and buffer['missingCount']==15
        # An unverified source is not three completed publication variants.
        assert buffer['discoveryNeeded']==15


async def test_resume_in_same_minute_queues_new_work_but_double_click_keeps_active_job(auth_client,monkeypatch):
    from app.services.autopilot_service import start
    from app.services.autopilot_config import configuration,strategy_hash
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,UUID(data['id']))
        update_state(flow,confirmedStrategyHash=strategy_hash(configuration(flow)))
        await start(s,flow);await start(s,flow)
        jobs=list(await s.scalars(select(CreativeFlowJob).where(CreativeFlowJob.creative_flow_id==flow.id)))
        assert len(jobs)==1
        jobs[0].status='SUCCEEDED';await s.flush()
        await start(s,flow)
        jobs=list(await s.scalars(select(CreativeFlowJob).where(CreativeFlowJob.creative_flow_id==flow.id)))
        assert len(jobs)==2 and len({j.key for j in jobs})==2


async def test_selected_import_reuses_actual_confirmed_provenance_without_relabelling_unknown_rights(auth_client,monkeypatch):
    from app.services.auto_creatives import usable_source
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,UUID(data['id']));asset,candidate,source=await own_file(s,flow)
        cfg=state(flow)['configuration'];cfg['strategy'].update(sourceAssetIds=[str(asset.id)],sourceRightsConfirmed=True)
        update_state(flow,configuration=cfg)
        source.metadata_json={'autopilotSelectedAsset':True};source.usage_type=source.rights_status='USER_CONFIRMED'
        asset.metadata_json={'usageType':'REFERENCE_ONLY','videoGateChecksum':'original-file-checksum'}
        prior=CreativeFlow(user_id=flow.user_id,name='Previous permitted flow',status='PAUSED',settings_json={})
        original=CreativeCandidate(user_id=flow.user_id,provider='youtube',provider_reference_id='a'*11,
            url='https://www.youtube.com/watch?v='+'a'*11,title='Original source',metadata_json={'rightsStatus':'LICENSED'})
        s.add_all([prior,original]);await s.flush()
        proven=FlowSource(creative_flow_id=prior.id,asset_id=asset.id,candidate_id=original.id,origin='DISCOVERED_VIDEO',
            usage_mode='DIRECT_SOURCE',rights_confirmed=True,rights_status='LICENSED',usage_type='LICENSED',
            rights_confirmed_by=flow.user_id,rights_confirmed_at=utcnow(),
            metadata_json={'candidateId':str(original.id),'checksum':'original-file-checksum'})
        s.add(proven);await s.commit();await s.refresh(asset)
        chosen,media=await usable_source(s,flow)
        assert chosen.id==source.id and media.id==asset.id
        assert asset.metadata_json['usageType']=='REFERENCE_ONLY' and original.metadata_json['rightsStatus']=='LICENSED'
        original.metadata_json={**original.metadata_json,'openLicenseProof':{'attribution':'Fixture source credit'}}
        chosen,_=await usable_source(s,flow)
        assert chosen.metadata_json['sourceAttribution']=='Fixture source credit'
        proven.metadata_json={**proven.metadata_json,'checksum':'different-file'};await s.flush()
        with pytest.raises(Invalid):await usable_source(s,flow)
        proven.metadata_json={**proven.metadata_json,'checksum':'original-file-checksum'}
        original.metadata_json={'rightsStatus':'BLOCKED'};await s.flush()
        with pytest.raises(Invalid):await usable_source(s,flow)


async def test_failed_planning_is_not_counted_as_active_and_retry_gets_fresh_key(auth_client,monkeypatch):
    from app.services import auto_creatives as auto
    from app.services.autopilot_views import buffer_state
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,UUID(data['id']));flow.status='ACTIVE'
        asset,candidate,source=await own_file(s,flow)
        item=await auto.attach_idea(s,flow,candidate);item.stage='SELECTED';item.source_id=source.id
        failed=CreativeFlowJob(creative_flow_id=flow.id,entity_id=item.id,stage='VARIANT_PLANNING',status='FAILED',
            key='studio-plan:'+str(item.id)+':0',error_code='NO_USABLE_SOURCE',error_message='Не удалось подготовить монтаж')
        s.add(failed);await s.commit();await s.refresh(asset)
        assert (await buffer_state(s,flow))['preparingSourceCount']==0
        assert await orchestrator.cached_sources(s,flow,3)==0
        assert item.stage=='NEEDS_ATTENTION' and item.data_json['autopilotPlanningAttempts']==1
        assert await orchestrator.cached_sources(s,flow,3)==0
        item.data_json={**item.data_json,'autopilotPlanningRetryAt':(utcnow()-timedelta(seconds=1)).isoformat()}
        monkeypatch.setattr(search,'current_gate',AsyncMock(return_value=SimpleNamespace(status='PASS')))
        assert await orchestrator.cached_sources(s,flow,3)==1
        await s.flush()
        jobs=list(await s.scalars(select(CreativeFlowJob).where(CreativeFlowJob.creative_flow_id==flow.id,
            CreativeFlowJob.stage=='VARIANT_PLANNING')))
        assert len(jobs)==2 and len({j.key for j in jobs})==2
        queued=next(j for j in jobs if j.status=='QUEUED')
        assert queued.key.endswith(':1') and flow.status=='ACTIVE'
        queued.status='FAILED';queued.error_code='NO_USABLE_SOURCE'
        await orchestrator.job_failed(s,flow,queued,item,'Не удалось подготовить монтаж')
        assert item.stage=='SKIPPED' and item.data_json['autopilotPlanningAttempts']==2
        assert await orchestrator.cached_sources(s,flow,3)==0


async def test_own_file_autopilot_queues_analysis_without_manual_reference_mechanic(auth_client,monkeypatch):
    from app.services import auto_creatives as auto
    from app.api.routes import studio
    from app.core.config import settings
    from app.db.models import StudioProject,StudioProjectAsset,StudioMediaJob
    from test_autopilot_actions import reviewed_fixture
    data=await reviewed_fixture(auth_client,monkeypatch)
    monkeypatch.setattr(settings,'creative_text_api_key','fixture-only')
    monkeypatch.setattr(studio,'enqueue',AsyncMock(return_value=False))
    monkeypatch.setattr(search,'require_gate',AsyncMock(return_value=SimpleNamespace(status='PASS',result_json={})))
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow']);asset=await s.get(MediaAsset,data['asset'])
        source=await s.scalar(select(FlowSource).where(FlowSource.creative_flow_id==flow.id))
        project=await s.get(StudioProject,data['project'])
        project.settings_json={**project.settings_json,'creativeFlowId':str(flow.id)}
        s.add(StudioProjectAsset(project_id=project.id,asset_id=asset.id,position=0))
        candidate=CreativeCandidate(user_id=flow.user_id,provider='own_storage',provider_reference_id=str(asset.id),
            url='nerra://asset/'+str(asset.id),title='Selected source',metadata_json={'rightsStatus':'OWNED'})
        s.add(candidate);await s.flush();source.candidate_id=candidate.id
        idea=FlowItem(creative_flow_id=flow.id,kind='IDEA',stage='SELECTED',dedup_key='reference:'+str(candidate.id),
            candidate_id=candidate.id,source_id=source.id,project_id=project.id,title='Selected source')
        s.add(idea);await s.commit()
        monkeypatch.setattr(auto,'usable_source',AsyncMock(return_value=(source,asset)))
        await auto.plan_item(s,flow,idea)
        job=await s.get(StudioMediaJob,idea.analysis_job_id)
        assert idea.stage=='CREATING' and job.status=='queued'
        assert job.payload_json.get('referenceId') is None
        assert job.payload_json['autopilot']['version']==2 and job.payload_json['semanticAnalysis']


async def test_global_stage_error_resolves_only_after_that_stage_succeeds(auth_client,monkeypatch):
    from app.services.autopilot_exceptions import report,resolve_stage_failure
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,UUID(data['id']));flow.last_error='Не выполнен этап'
        row=await report(s,flow,'FLOW_STEP_FAILED',flow.last_error,category='PIPELINE',metadata={'stage':'DISCOVERY'})
        await resolve_stage_failure(s,flow,'FINAL_CAPTION')
        assert row.status=='OPEN' and flow.last_error
        await resolve_stage_failure(s,flow,'DISCOVERY')
        assert row.status=='RESOLVED' and flow.last_error is None


async def test_cached_examples_still_receive_new_real_results_but_no_unmeasured_winner_claims(auth_client,monkeypatch):
    from app.services.autopilot_preferences import search_preferences
    from app.services.autopilot_config import configuration,strategy_hash
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,UUID(data['id']))
        update_state(flow,exampleEvidence={'strategyHash':strategy_hash(configuration(flow)),'items':[]})
        pending=FlowItem(creative_flow_id=flow.id,kind='VARIANT',stage='PUBLISHED',dedup_key='pending',
            data_json={'performanceClass':'WINNER','performanceStatus':'DATA_PENDING'})
        measured=FlowItem(creative_flow_id=flow.id,kind='VARIANT',stage='WINNERS',dedup_key='measured',
            data_json={'performanceClass':'WINNER','performanceStatus':'MEASURED','plan':{'hookType':'VISUAL_OPENING'},
                'performanceEvidence':[{'classification':'WINNER','value':5000,'baselineCount':7,'platform':'instagram'}]})
        s.add_all([pending,measured]);await s.flush()
        evidence=await search_preferences(s,flow)
        assert len(evidence)==1 and evidence[0]['type']=='MEASURED_SUCCESS'
        assert evidence[0]['measurements'][0]['value']==5000
        measured.data_json={**measured.data_json,'performanceClass':'UNDERPERFORMER',
            'performanceEvidence':[{'classification':'UNDERPERFORMER','value':0,'baselineCount':7,'platform':'instagram'}]}
        evidence=await search_preferences(s,flow)
        assert len(evidence)==1 and evidence[0]['type']=='MEASURED_UNDERPERFORMANCE'
        assert evidence[0]['measurements'][0]['value']==0
