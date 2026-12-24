"""Approval identity, calibration, bulk style invalidation and real v2 encoding."""
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import UUID,uuid4
import subprocess
import pytest
from sqlalchemy import select,func
from app.db.base import SessionMaker,Base
from app.db.models import User,StudioProject,StudioProjectAsset,MediaAsset,StudioMediaJob,StudioOutput,CreativeSource,CreativeVariant,Post,utcnow
from app.db.auto_creative_models import CreativeFlow,FlowSource,FlowItem
from app.db.autopilot_models import AutoCreativePlacement
from app.schemas.autopilot import DesignProfile
from app.services.autopilot_config import state,update_state,strategy_hash,configuration
from app.services import auto_creatives as auto,ffmpeg as ff
from app.services.storage import storage
from test_autopilot_contract import setup
from test_autopilot_montage import scenes,classification,features
from app.services.creative_montage_strategies import plan_genre,finalize_genre_plans


async def reviewed_fixture(client,monkeypatch):
    value,result=await setup(client,monkeypatch)
    monkeypatch.setattr(auto,'usable_source',AsyncMock())
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,UUID(result['id']));flow.status='ACTIVE'
        update_state(flow,confirmedStrategyHash=strategy_hash(configuration(flow)))
        project=StudioProject(user_id=flow.user_id,name='Fixture project',settings_json={'creativeVariationEnabled':True})
        asset=MediaAsset(user_id=flow.user_id,type='video',source_path='fixtures/scenic.mp4',filename='Scenic.mp4',mime_type='video/mp4',
            size_bytes=1,duration_ms=28000,width=540,height=960,status='ready')
        s.add_all([project,asset]);await s.flush()
        source=FlowSource(creative_flow_id=flow.id,asset_id=asset.id,usage_type='OWNED',rights_status='OWNED',rights_confirmed=True)
        engine_source=CreativeSource(user_id=flow.user_id,asset_id=asset.id,analysis_status='ready')
        job=StudioMediaJob(user_id=flow.user_id,project_id=project.id,asset_id=asset.id,kind='creative',status='ready',payload_json={'similarityThreshold':75})
        s.add_all([source,engine_source,job]);await s.flush()
        plan=finalize_genre_plans(plan_genre(scenes(),[],28,classification=classification(role='AMBIENCE'),features=features(),count=1,
            minimum=15,maximum=30,asset_id=str(asset.id),language='ru',platform='instagram',speech_checked=True,
            design=DesignProfile().model_dump(by_alias=True)),requested=1,duration=28,words=[],features=features())[0]
        plan.update(analysisJobId=str(job.id),campaignRules={'minDurationSec':15,'caption':'','hashtags':[],'forbiddenClaims':[]})
        variant=CreativeVariant(user_id=flow.user_id,project_id=project.id,source_id=engine_source.id,analysis_job_id=job.id,
            plan_index=0,generation_seed=1,plan_json=plan)
        s.add(variant);await s.flush();plan['variantId']=str(variant.id);variant.plan_json=plan
        preview=StudioOutput(project_id=project.id,variant_number=1,kind='preview',status='ready',output_path='fixtures/preview.mp4',metadata_json={'creative':plan})
        s.add(preview);await s.flush();variant.preview_output_id=preview.id
        for key in (asset.source_path,preview.output_path):
            path=storage.path(key);path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(b'fixture')
        job.result_json={'plans':[plan],'scenes':scenes(),'sourceWords':[],'audioFeatures':features(),'duration':28}
        item=FlowItem(creative_flow_id=flow.id,kind='VARIANT',stage='REVIEW',dedup_key='variant:'+str(variant.id),source_id=source.id,
            project_id=project.id,analysis_job_id=job.id,variant_id=variant.id,preview_output_id=preview.id,title='Fixture',
            data_json={'plan':plan,'planIndex':0},qa_json={'status':'PASSED','errors':[],'warnings':[]})
        s.add(item);await s.commit()
        return {'flow':flow.id,'item':item.id,'preview':preview.id,'asset':asset.id,'project':project.id,'job':job.id}


async def test_approval_is_bound_to_preview_and_repeated_click_does_not_double_count(auth_client,monkeypatch):
    data=await reviewed_fixture(auth_client,monkeypatch);url=f'/auto-creatives/items/{data["item"]}/approve'
    stale=await auth_client.post(url,json={'previewOutputId':data['preview']+1,'contentConfirmed':True})
    assert stale.status_code==409
    good={'previewOutputId':data['preview'],'contentConfirmed':True}
    first=await auth_client.post(url,json=good);assert first.status_code==200,first.text
    again=await auth_client.post(url,json=good);assert again.status_code==200,again.text
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow']);item=await s.get(FlowItem,data['item'])
        assert state(flow)['calibrationCompleted']==1 and item.stage=='FULL_RENDER'
        assert item.qa_json['reviewHash']==auto.render_identity(item.data_json['plan'])
        assert await s.scalar(select(func.count()).select_from(Post))==0


async def test_bulk_style_really_changes_plan_and_invalidates_media_approval_and_caption(auth_client,monkeypatch):
    data=await reviewed_fixture(auth_client,monkeypatch)
    await auth_client.post(f'/auto-creatives/items/{data["item"]}/approve',json={'previewOutputId':data['preview'],'contentConfirmed':True})
    async with SessionMaker() as s:
        item=await s.get(FlowItem,data['item']);item.stage='READY_TO_PUBLISH';item.data_json={**item.data_json,'publicationCaption':{'status':'READY','caption':'Old caption'}};await s.commit()
    response=await auth_client.post('/auto-creatives/items/bulk-action',json={'itemIds':[str(data['item'])],'action':'style','design':{'captionStyle':'BOLD'}})
    assert response.status_code==200 and response.json()['items'][0]['ok'],response.text
    async with SessionMaker() as s:
        item=await s.get(FlowItem,data['item']);flow=await s.get(CreativeFlow,data['flow']);job=await s.get(StudioMediaJob,data['job'])
        assert not item.approved_at and not item.preview_output_id and not item.output_id and item.stage=='CREATING'
        assert item.data_json['publicationCaption']['status']=='OUTDATED'
        assert state(flow)['calibrationCompleted']==0 and job.result_json['plans'][0]['captionStyle']=='BOLD'
        assert job.result_json['plans'][0]['version']==2
        assert await s.get(StudioOutput,data['preview']) # Existing file/link is retained.


async def test_automatic_approval_cannot_accept_warning_even_when_config_is_ready(auth_client,monkeypatch):
    from app.services.autopilot_actions import auto_approve
    from app.services import autopilot_service
    from app.core.errors import Invalid
    data=await reviewed_fixture(auth_client,monkeypatch)
    monkeypatch.setattr(autopilot_service,'automatic_blockers',AsyncMock(return_value=[]))
    async with SessionMaker() as s:
        item=await s.get(FlowItem,data['item']);flow=await s.get(CreativeFlow,data['flow'])
        item.qa_json={'status':'WARNINGS','errors':[],'warnings':['Audio needs review']}
        with pytest.raises(Invalid):await auto_approve(s,flow,item)
        assert not item.approved_at


async def test_error_in_one_bulk_item_does_not_roll_back_other_approval(auth_client,monkeypatch):
    data=await reviewed_fixture(auth_client,monkeypatch)
    async with SessionMaker() as s:
        bad=FlowItem(creative_flow_id=data['flow'],kind='IDEA',stage='NEEDS_ATTENTION',dedup_key='bad-item',data_json={})
        s.add(bad);await s.commit();bad_id=str(bad.id)
    response=await auth_client.post('/auto-creatives/items/bulk-action',json={'itemIds':[str(data['item']),bad_id],
        'action':'approve','previewOutputIds':{str(data['item']):data['preview']},'contentConfirmed':True})
    assert response.status_code==200,response.text
    assert [r['ok'] for r in response.json()['items']]==[True,False]
    async with SessionMaker() as s:
        assert (await s.get(FlowItem,data['item'])).stage=='FULL_RENDER'
        assert state(await s.get(CreativeFlow,data['flow']))['calibrationCompleted']==1


async def test_source_failures_are_bounded_and_do_not_stop_the_flow(auth_client,monkeypatch):
    from app.services.autopilot_orchestrator import job_failed
    from types import SimpleNamespace
    data=await reviewed_fixture(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow'])
        idea=FlowItem(creative_flow_id=flow.id,kind='IDEA',stage='DOWNLOADING',dedup_key='failing-source',data_json={})
        s.add(idea);await s.flush()
        job=SimpleNamespace(stage='SOURCE_DOWNLOAD',error_code='SOURCE_UNAVAILABLE')
        for attempt in range(3):await job_failed(s,flow,job,idea,'Не удалось получить видеофайл')
        assert idea.stage=='SKIPPED' and idea.data_json['autopilotSourceAttempts']==3
        assert not idea.data_json['autopilotRetryAt'] and flow.status=='ACTIVE'
        assert (await s.get(FlowItem,data['item'])).stage=='REVIEW'


async def test_overview_groups_source_permissions_and_does_not_count_completed_parent_as_work(auth_client,monkeypatch):
    from app.services.autopilot_exceptions import report
    from app.services.autopilot_views import overview
    data=await reviewed_fixture(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow']);variant=await s.get(FlowItem,data['item'])
        parent=FlowItem(creative_flow_id=flow.id,kind='IDEA',stage='SELECTED',dedup_key='finished-parent',data_json={})
        s.add(parent);await s.flush();variant.parent_id=parent.id
        for n in range(2):
            item=FlowItem(creative_flow_id=flow.id,kind='IDEA',stage='NEEDS_ATTENTION',title=f'Source {n}',dedup_key=f'rights-{n}',data_json={})
            s.add(item);await s.flush()
            await report(s,flow,'SOURCE_RIGHTS_UNCONFIRMED','Подтвердите права',item=item,category='SOURCE')
        result=await overview(s,flow)
        grouped=[e for e in result['exceptions'] if e['id']=='source-rights-group']
        assert len(grouped)==1 and grouped[0]['groupCount']==2
        assert {e['title'] for e in grouped[0]['items']}=={'Source 0','Source 1'}
        assert result['buffer']['preparingSourceCount']==0


async def test_discovery_waits_for_rights_without_rebuying_rankings_and_resumes_after_rejection(auth_client,monkeypatch):
    from app.services import autopilot_orchestrator as orchestrator,autopilot_discovery
    from app.db.auto_creative_models import CreativeFlowJob
    data=await reviewed_fixture(auth_client,monkeypatch)
    cached=AsyncMock(return_value=0);deferred=AsyncMock(return_value=0)
    monkeypatch.setattr(orchestrator,'cached_sources',cached);monkeypatch.setattr(autopilot_discovery,'continue_ranked',deferred)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow']);flow.next_run_at=utcnow()-timedelta(hours=1)
        pending=[FlowItem(creative_flow_id=flow.id,kind='IDEA',stage='NEEDS_ATTENTION',dedup_key=f'consent-{n}',data_json={'needsSourceRights':True}) for n in range(10)]
        s.add_all(pending);await s.flush()
        await orchestrator.reconcile(s,flow)
        assert cached.await_count==1 and deferred.await_count==1
        query=select(func.count()).select_from(CreativeFlowJob).where(CreativeFlowJob.creative_flow_id==flow.id,CreativeFlowJob.stage=='DISCOVERY')
        assert await s.scalar(query)==0
        for item in pending:item.stage='REJECTED'
        await orchestrator.reconcile(s,flow)
        assert await s.scalar(query)==1


@pytest.mark.parametrize('render_status,expected',[('ready','ADVANCE'),('processing','AUTOPILOT_RECONCILE')])
async def test_ready_preview_comes_before_new_discovery_but_render_wait_does_not_block_it(auth_client,monkeypatch,render_status,expected):
    from app.db.auto_creative_models import CreativeFlowJob
    data=await reviewed_fixture(auth_client,monkeypatch)
    fixed_now=utcnow();monkeypatch.setattr(auto,'utcnow',lambda:fixed_now)
    async with SessionMaker() as s:
        item=await s.get(FlowItem,data['item']);item.stage='CREATING'
        (await s.get(StudioOutput,data['preview'])).status=render_status
        jobs=[CreativeFlowJob(creative_flow_id=data['flow'],stage='DISCOVERY',key='older-discovery',status='QUEUED',created_at=utcnow()-timedelta(minutes=1)),
            CreativeFlowJob(creative_flow_id=data['flow'],entity_id=item.id,stage='ADVANCE',key='ready-preview',status='QUEUED',created_at=fixed_now-timedelta(seconds=1))]
        s.add_all(jobs);await s.commit()
    enqueue=AsyncMock();monkeypatch.setattr(auto,'enqueue',enqueue)
    await auto.scan_flows()
    selected=[UUID(call.kwargs['job_id']) for call in enqueue.await_args_list if call.args[0]=='auto_creative_job']
    async with SessionMaker() as s:
        chosen=[await s.get(CreativeFlowJob,ident) for ident in selected]
        assert [job.stage for job in chosen]==[expected]
        if render_status=='processing':
            # Reconciliation now precedes costly work. Once this tick is
            # reconciled, an unfinished render must not starve discovery.
            chosen[0].status='SUCCEEDED';chosen[0].finished_at=fixed_now
            await s.commit()
    if render_status=='processing':
        enqueue.reset_mock();await auto.scan_flows()
        selected=[UUID(call.kwargs['job_id']) for call in enqueue.await_args_list if call.args[0]=='auto_creative_job']
        async with SessionMaker() as s:
            chosen=[await s.get(CreativeFlowJob,ident) for ident in selected]
            assert [job.stage for job in chosen]==['DISCOVERY']


async def test_calendar_reservation_is_idempotent_and_does_not_create_posts(auth_client,monkeypatch):
    from app.services.autopilot_schedule import reserve
    from app.services.autopilot_accounts import selected_accounts
    data=await reviewed_fixture(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow']);item=await s.get(FlowItem,data['item'])
        item.stage='READY_TO_PUBLISH';item.approved_at=utcnow();item.output_id=data['preview']
        accounts=await selected_accounts(s,flow)
        first=await reserve(s,flow,accounts,[item]);assert len(first)==1
        second=await reserve(s,flow,accounts,[item]);assert not second
        assert await s.scalar(select(func.count()).select_from(AutoCreativePlacement))==1
        assert await s.scalar(select(func.count()).select_from(Post))==0


def test_additive_migration_matches_metadata_and_keeps_old_tables(tmp_path):
    import importlib.util
    from sqlalchemy import create_engine,MetaData,inspect
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from alembic.autogenerate import compare_metadata
    names={'content_campaigns','autocreative_exceptions','autocreative_placements'}
    old=MetaData()
    for table in Base.metadata.sorted_tables:
        if table.name not in names:table.to_metadata(old)
    engine=create_engine('sqlite:///'+str(tmp_path/'migration.sqlite3'));old.create_all(engine)
    spec=importlib.util.spec_from_file_location('autopilot_migration','app/alembic/versions/0045_autopilot_foundation.py')
    migration=importlib.util.module_from_spec(spec);spec.loader.exec_module(migration)
    with engine.begin() as conn:
        context=MigrationContext.configure(conn,opts={'include_object':lambda obj,name,kind,reflected,other:name in names if kind=='table' else True})
        with Operations.context(context):
            before=set(inspect(conn).get_table_names());migration.upgrade()
            assert compare_metadata(context,Base.metadata)==[]
            assert before<=set(inspect(conn).get_table_names())
            migration.downgrade();assert before==set(inspect(conn).get_table_names())
    engine.dispose()


@pytest.mark.real_ffmpeg
@pytest.mark.skipif(not ff.ffmpeg_available(),reason='ffmpeg unavailable')
@pytest.mark.parametrize('with_music',[False,True])
async def test_real_v2_preview_is_540_and_continuous_audio_is_not_replayed(auth_client,monkeypatch,with_music):
    data=await reviewed_fixture(auth_client,monkeypatch)
    source=storage.path('fixtures/scenic.mp4');source.parent.mkdir(parents=True,exist_ok=True)
    subprocess.run([ff.ffmpeg_bin(),'-v','error','-f','lavfi','-i','testsrc2=size=480x854:rate=30:duration=28',
        '-f','lavfi','-i','sine=frequency=440:sample_rate=44100:duration=28','-c:v','libx264','-preset','ultrafast','-crf','30',
        '-c:a','aac','-shortest','-y',str(source)],check=True,capture_output=True,timeout=60)
    async with SessionMaker() as s:
        project=await s.get(StudioProject,data['project']);project.settings_json={'creativeVariationEnabled':True,'publishing':{'minDurationSec':15}}
        s.add(StudioProjectAsset(project_id=project.id,asset_id=data['asset'],position=0))
        output=await s.get(StudioOutput,data['preview']);output.status='queued'
        metadata=deepcopy(output.metadata_json)
        if with_music:
            music_path=storage.path('fixtures/background.wav')
            subprocess.run([ff.ffmpeg_bin(),'-v','error','-f','lavfi','-i','sine=frequency=880:sample_rate=44100:duration=8',
                '-c:a','pcm_s16le','-y',str(music_path)],check=True,capture_output=True,timeout=30)
            music=MediaAsset(user_id=project.user_id,type='music',source_path='fixtures/background.wav',filename='Background.wav',
                mime_type='audio/wav',size_bytes=music_path.stat().st_size,status='ready')
            s.add(music);await s.flush();s.add(StudioProjectAsset(project_id=project.id,asset_id=music.id,position=1))
            metadata['creative']['flowAudio']={'musicAssetId':str(music.id),'musicVolume':.6}
        for i,span in enumerate(metadata['creative']['segments']):span['cropX']=.4+i*.01
        output.metadata_json=metadata;await s.commit()
    from app.services.studio_render import _render_one
    await _render_one(data['preview'])
    async with SessionMaker() as s:
        output=await s.get(StudioOutput,data['preview']);assert output.status.value=='ready',output.error_message
        info=await ff.probe(storage.path(output.output_path))
        assert (info.width,info.height)==(540,960) and info.has_audio
        assert abs(info.duration-28)<.1
        render=output.metadata_json['renderTimeline']
        assert len(render)==1 and render[0]['start']==0 and render[0]['end']==28
        assert not output.metadata_json['creative'].get('recapText')
        import numpy as np
        raw=await ff.run_capture([ff.ffmpeg_bin(),'-v','error','-i',str(storage.path(output.output_path)),
            '-ss','2','-t','5','-ac','1','-ar','8000','-f','f32le','-'],timeout=30,what='actual output audio')
        samples=np.frombuffer(raw,dtype='<f4');spectrum=np.abs(np.fft.rfft(samples*np.hanning(len(samples))))
        frequencies=np.fft.rfftfreq(len(samples),1/8000)
        def peak(hz):return max(spectrum[np.abs(frequencies-hz)<2])
        ratio=peak(880)/peak(440)
        assert ratio>.15 if with_music else ratio<.05
