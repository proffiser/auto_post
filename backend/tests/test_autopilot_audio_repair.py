"""One repair revises one variant; gaps, muted edits and stale sources stay guarded."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4
import pytest
from sqlalchemy import select,func
from app.db.base import SessionMaker
from app.db.models import StudioMediaJob,StudioOutput,CreativeVariant,MediaAsset,CreativeCandidate
from app.db.auto_creative_models import CreativeFlow,FlowSource,FlowItem,CreativeFlowJob
from app.services.autopilot_audio_repair import continuous_revision,verify
from app.services.autopilot_config import state
from app.services import auto_creatives as auto
from app.services.creative_montage_strategies import plan_genre
from app.schemas.autopilot import DesignProfile
from test_autopilot_montage import scenes,classification,features
from test_autopilot_actions import reviewed_fixture


def input_plan():
    plan=plan_genre(scenes(),[],28,classification=classification(role='AMBIENCE'),features=features(),count=1,
        minimum=15,maximum=30,asset_id='source',language='ru',platform='instagram',speech_checked=True,
        design=DesignProfile().model_dump(by_alias=True))[0]
    plan['segments']=plan['segments'][2:]+plan['segments'][:2]
    plan['audioPlan']['mode']='SCENE_SYNC'
    result={'scenes':scenes(),'sourceWords':[{'word':'first','start':.5,'end':1.}], 'audioFeatures':features()}
    return plan,result


def test_repair_restores_all_selected_footage_once_and_reprojects_captions():
    plan,result=input_plan()
    plan['sourceLocalization']={'language':'ru','subtitleSegments':[{'start':13,'end':14,'text':'first'}]}
    before=deepcopy(plan)
    fixed=continuous_revision(plan,result)
    assert fixed and plan==before
    assert fixed['audioPlan']['mode']=='SOURCE_BED' and fixed['audioPlan']['sourceStart']==0
    assert fixed['version']==plan['version']+1 and fixed['duration']==plan['duration']
    assert sorted((s['start'],s['end']) for s in plan['segments'])==[(s['start'],s['end']) for s in fixed['segments']]
    assert fixed['subtitleSegments']==[{'start':.5,'end':1.,'text':'first'}]
    assert 'sourceLocalization' not in fixed
    assert fixed['openingSceneEvidence']['observed'] and fixed['timelineQA']['status']=='PASS'


@pytest.mark.parametrize('change',['gap','repeat','muted','voice','title','replay','editor'])
def test_repair_never_fills_gaps_repeats_material_or_overrides_intentional_design(change):
    plan,result=input_plan()
    if change=='gap':plan['segments'].pop()
    if change=='repeat':plan['segments'].append(deepcopy(plan['segments'][0]))
    if change=='muted':plan['segments'][0]['originalAudioVolume']=0
    if change=='voice':plan['flowAudio']={'voiceoverEnabled':True}
    if change=='title':plan['hookText']='A grounded custom opening'
    if change=='replay':plan['editingStrategy']='RESULT_FIRST_REPLAY'
    if change=='editor':plan['studioEditorSettings']={'clips':[{'start':4,'end':8}]}
    assert continuous_revision(plan,result) is None


async def repair_fixture(auth_client,monkeypatch,checksum='fixture-source-fingerprint'):
    from app.services import auto_creative_search
    data=await reviewed_fixture(auth_client,monkeypatch)
    async with SessionMaker() as session:
        item=await session.get(FlowItem,data['item']);job=await session.get(StudioMediaJob,data['job'])
        source=await session.get(FlowSource,item.source_id);asset=await session.get(MediaAsset,data['asset'])
        asset.metadata_json={'videoGateChecksum':checksum}
        candidate=CreativeCandidate(user_id=asset.user_id,provider='own_storage',provider_reference_id=str(asset.id),
            url='nerra://asset/'+str(asset.id),title='Permitted fixture')
        session.add(candidate);await session.flush();source.candidate_id=candidate.id;item.candidate_id=candidate.id
        result=deepcopy(job.result_json);plan=result['plans'][0]
        plan['segments']=plan['segments'][2:]+plan['segments'][:2];plan['audioPlan']['mode']='SCENE_SYNC'
        job.result_json=result;job.payload_json={'autopilot':{'sourceGate':{'checksum':checksum}}}
        item.data_json={**item.data_json,'plan':deepcopy(plan),'publicationCaption':{'status':'READY','caption':'Old caption'}}
        item.qa_json={'status':'WARNINGS','errors':[],'warnings':['На перестановке сцен возможен резкий скачок громкости'],
            'components':{'audio':{'status':'WARN'}}}
        output=await session.get(StudioOutput,data['preview']);output.metadata_json={**output.metadata_json,'creative':deepcopy(plan)}
        variant=await session.get(CreativeVariant,item.variant_id);variant.plan_json=deepcopy(plan)
        original_variant=item.variant_id;source_id=item.source_id
        await session.commit()
    monkeypatch.setattr(auto,'usable_source',AsyncMock(return_value=(source,asset)))
    monkeypatch.setattr(auto_creative_search,'require_gate',AsyncMock(return_value=SimpleNamespace(result_json={'checksum':checksum})))
    return data,original_variant,source_id


async def test_bulk_audio_fix_revises_the_same_variant_and_double_click_queues_only_one_job(auth_client,monkeypatch):
    data,original_variant,source_id=await repair_fixture(auth_client,monkeypatch)
    for _ in range(2):
        response=await auth_client.post('/auto-creatives/items/bulk-action',json={'itemIds':[str(data['item'])],'action':'auto-fix'})
        assert response.status_code==200 and response.json()['items'][0]['ok'],response.text
    async with SessionMaker() as session:
        item=await session.get(FlowItem,data['item']);job=await session.get(StudioMediaJob,data['job'])
        assert item.variant_id==original_variant and item.source_id==source_id
        assert item.stage=='CREATING' and item.preview_output_id is None and item.output_id is None
        assert not item.approved_at and not item.qa_json
        assert item.data_json['plan']['version']==2 and item.data_json['plan']['audioPlan']['mode']=='SOURCE_BED'
        assert item.data_json['publicationCaption']['status']=='OUTDATED'
        assert len(job.result_json['plans'])==1 and await session.scalar(select(func.count()).select_from(CreativeVariant))==1
        assert await session.scalar(select(func.count()).select_from(CreativeFlowJob).where(CreativeFlowJob.stage=='ADVANCE'))==1
        assert await session.scalar(select(func.count()).select_from(FlowItem).where(FlowItem.kind=='IDEA'))==0
        assert await session.get(StudioOutput,data['preview'])
        assert state(await session.get(CreativeFlow,data['flow']))['calibrationCompleted']==0


async def test_repair_verification_does_not_promote_a_confirmed_bad_cut(monkeypatch):
    from app.services import creative_audio_phrases
    from app.core.errors import Invalid
    asset=SimpleNamespace(id=uuid4(),source_path='fixture.wav',metadata_json={'videoGateChecksum':'known'})
    monkeypatch.setattr(auto,'usable_source',AsyncMock(return_value=(None,asset)))
    called=AsyncMock(return_value=([],[{'status':'REJECT'}]));monkeypatch.setattr(creative_audio_phrases,'verify_music_plans',called)
    plan,_=input_plan();plan['audioPlan']['mode']='SOURCE_BED';plan['audioRepair']={'status':'PENDING','sourceChecksum':'known'}
    with pytest.raises(Invalid) as caught:
        await verify(None,SimpleNamespace(user_id=uuid4(),id=uuid4()),None,
            SimpleNamespace(result_json={'audioFeatures':features()}),plan)
    assert caught.value.code=='AUDIO_REPAIR_UNVERIFIED' and plan['audioRepair']['status']=='PENDING'
    assert called.await_count==1 and not plan.get('audioPhraseQA')


async def test_paused_flow_does_not_report_a_repair_started_without_a_worker(auth_client,monkeypatch):
    data,_,_=await repair_fixture(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,data['flow']);flow.status='PAUSED';await session.commit()
    response=await auth_client.post('/auto-creatives/items/bulk-action',json={'itemIds':[str(data['item'])],'action':'auto-fix'})
    assert response.status_code==200 and response.json()['items'][0]['ok'] is False
    assert 'запустите' in response.json()['items'][0]['message']
    async with SessionMaker() as session:
        item=await session.get(FlowItem,data['item']);assert item.preview_output_id==data['preview']
        assert await session.scalar(select(func.count()).select_from(CreativeFlowJob).where(CreativeFlowJob.stage=='ADVANCE'))==0


@pytest.mark.real_ffmpeg
async def test_real_repaired_preview_removes_audio_rewind_and_preserves_old_file(auth_client,monkeypatch):
    """Semantic API is mocked; actual FFmpeg files verify ordering and sound."""
    import hashlib,subprocess,wave
    import numpy as np
    from app.core.config import settings
    from app.db.models import StudioProject,StudioProjectAsset
    from app.services import ffmpeg as ff,creative_audio_phrases
    from app.services.storage import storage
    from app.services.studio_render import _render_one
    from app.services.creative_audio import check_rendered_audio
    from app.api.routes import studio
    source=storage.path('fixtures/scenic.mp4');source.parent.mkdir(parents=True,exist_ok=True)
    wav=source.with_suffix('.wav');rate=44100;length=28
    time=np.arange(rate*length)/rate;rng=np.random.default_rng(2026)
    signal=rng.normal(0,.15,len(time))*(.1+.7*time/length)
    with wave.open(str(wav),'wb') as out:
        out.setnchannels(1);out.setsampwidth(2);out.setframerate(rate)
        out.writeframes((np.clip(signal,-1,1)*32767).astype('<i2').tobytes())
    subprocess.run([ff.ffmpeg_bin(),'-v','error','-f','lavfi','-i','testsrc2=size=540x960:rate=25:duration=28',
        '-i',str(wav),'-c:v','libx264','-preset','ultrafast','-crf','30','-c:a','aac','-shortest','-y',str(source)],
        check=True,capture_output=True,timeout=60)
    checksum=hashlib.sha256(source.read_bytes()).hexdigest()
    data,original_variant,_=await repair_fixture(auth_client,monkeypatch,checksum)
    async with SessionMaker() as session:
        project=await session.get(StudioProject,data['project'])
        project.settings_json={'creativeVariationEnabled':True,'publishing':{'minDurationSec':15}}
        session.add(StudioProjectAsset(project_id=project.id,asset_id=data['asset'],position=0))
        output=await session.get(StudioOutput,data['preview']);output.status='queued'
        job=await session.get(StudioMediaJob,data['job']);job.kind='creative_analysis'
        await session.commit()
    await _render_one(data['preview'])
    async with SessionMaker() as session:
        old=await session.get(StudioOutput,data['preview']);assert old.status.value=='ready',old.error_message
        old_path=storage.path(old.output_path);old_sha=hashlib.sha256(old_path.read_bytes()).hexdigest()
        old_timeline=deepcopy(old.metadata_json['renderTimeline'])
    response=await auth_client.post('/auto-creatives/items/bulk-action',json={'itemIds':[str(data['item'])],'action':'auto-fix'})
    assert response.status_code==200 and response.json()['items'][0]['ok'],response.text
    monkeypatch.setattr(settings,'creative_text_api_key','fixture-not-a-secret')
    heard=creative_audio_phrases.BoundaryReview(start_complete=True,end_complete=True,cut_word=False,
        cut_musical_phrase=False,audible_music=False,confidence=.97,explanation='Signal fixture; semantic response mocked')
    monkeypatch.setattr(creative_audio_phrases,'request_review',AsyncMock(return_value=heard))
    monkeypatch.setattr(studio,'enqueue',AsyncMock())
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,data['flow']);item=await session.get(FlowItem,data['item'])
        await auto.prepare_variant(session,flow,item)
        created=await studio.preview_creative_plan(str(data['project']),str(data['job']),0,SimpleNamespace(id=flow.user_id),session)
        assert created.id!=data['preview'];item.preview_output_id=created.id;await session.commit()
    await _render_one(created.id)
    async with SessionMaker() as session:
        output=await session.get(StudioOutput,created.id);assert output.status.value=='ready',output.error_message
        plan=output.metadata_json['creative'];timeline=output.metadata_json['renderTimeline']
        assert plan['version']==2 and plan['variantId']==str(original_variant)
        assert plan['audioRepair']['status']=='PASS' and len(timeline)==1 and timeline[0]['start']==0
        info=await ff.probe(storage.path(output.output_path));assert (info.width,info.height)==(540,960)
        before=await check_rendered_audio(source,old_path,plan,old_timeline)
        after=await check_rendered_audio(source,storage.path(output.output_path),plan,timeline)
        assert before['status']=='FAIL' and after['status']=='PASS',(before,after)
        assert hashlib.sha256(old_path.read_bytes()).hexdigest()==old_sha
        assert await session.scalar(select(func.count()).select_from(CreativeVariant))==1
