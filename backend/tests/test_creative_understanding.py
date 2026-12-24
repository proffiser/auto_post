"""Contract tests use explicit fake model responses; no live AI is claimed."""
import json
import subprocess
from copy import deepcopy
from unittest.mock import AsyncMock
from unittest.mock import Mock
import httpx
import pytest
from PIL import Image
from app.core.config import settings
from app.services import creative_understanding as ai
from app.services.creative_diversity import scene_catalog,build_diverse_plans,assert_renderable


@pytest.mark.real_ffmpeg
async def test_three_actual_frames_are_ordered_and_come_from_the_source(tmp_path):
    from app.services import ffmpeg as ff
    source=tmp_path/'frames.mp4'
    subprocess.run([ff.ffmpeg_bin(),'-f','lavfi','-i','testsrc2=s=160x90:r=12:d=4',
        '-c:v','libx264','-preset','ultrafast','-pix_fmt','yuv420p','-y',str(source)],check=True,capture_output=True,timeout=30)
    scene={'scene_id':1,'start':0,'end':4}
    frames=await ai._frames(source,scene,'real-frame-asset','frame-owner')
    assert len(frames)==3 and [at for at,_ in frames]==sorted(at for at,_ in frames)
    assert all(0<=at<4 for at,_ in frames)
    assert len({path.read_bytes() for _,path in frames})>=2
    for _,path in frames:
        with Image.open(path) as frame:assert frame.size==(512,288)


@pytest.mark.real_ffmpeg
@pytest.mark.parametrize('extension',['mp4','webm'])
async def test_scene_frames_stay_inside_video_when_audio_outlasts_it_and_cache_keeps_real_times(tmp_path,extension):
    from app.services import ffmpeg as ff
    source=tmp_path/('long-audio.'+extension)
    codecs=['-c:v','libvpx-vp9','-deadline','realtime','-cpu-used','8','-c:a','libopus'] if extension=='webm' else ['-c:v','libx264','-preset','ultrafast','-c:a','aac']
    subprocess.run([ff.ffmpeg_bin(),'-v','error','-f','lavfi','-i','testsrc2=s=160x90:r=12:d=4',
        '-f','lavfi','-i','sine=frequency=440:duration=6',*codecs,
        '-y',str(source)],check=True,capture_output=True,timeout=30)
    scene={'scene_id':1,'start':3.7,'end':6}
    extent,last=await ai.video_extent(source,'audio-tail-asset','frame-owner')
    assert 3.9<=extent<4.12
    if extension=='webm':assert last is not None and last<4.02
    frames=await ai._frames(source,scene,'audio-tail-asset','frame-owner')
    assert len(frames)==3 and all(3.7<=at<4 for at,_ in frames)
    assert all(path.is_file() for _,path in frames)
    assert await ai._frames(source,scene,'audio-tail-asset','frame-owner')==frames
    shifted=await ai._frames(source,{'scene_id':1,'start':1,'end':2},'audio-tail-asset','frame-owner')
    assert all(1<=at<2 for at,_ in shifted)
    assert not {p for _,p in shifted}&{p for _,p in frames},'New scene bounds must not reuse stale frames'
    with pytest.raises(ai.SemanticAnalysisError):
        await ai._frames(source,{'scene_id':2,'start':4.5,'end':6},'audio-tail-asset','frame-owner')


@pytest.mark.real_ffmpeg
async def test_autopilot_analysis_never_plans_audio_only_tail(auth_client,monkeypatch):
    from sqlalchemy import select
    from app.db.base import SessionMaker
    from app.db.models import User,MediaAsset,StudioProject,StudioMediaJob,SceneDetectionResult
    from app.services import studio_media,creative_autopilot,ffmpeg as ff
    from app.services.storage import storage
    key='test/short-video-long-audio.mp4';source=storage.path(key);source.parent.mkdir(parents=True,exist_ok=True)
    subprocess.run([ff.ffmpeg_bin(),'-v','error','-f','lavfi','-i','testsrc2=s=160x90:r=12:d=4',
        '-f','lavfi','-i','sine=frequency=440:duration=6','-c:v','libx264','-preset','ultrafast','-c:a','aac',
        '-y',str(source)],check=True,capture_output=True,timeout=30)
    async with SessionMaker() as session:
        owner=await session.scalar(select(User))
        asset=MediaAsset(user_id=owner.id,type='video',status='ready',source_path=key,filename='tail.mp4',
            mime_type='video/mp4',size_bytes=source.stat().st_size,duration_ms=6000,width=160,height=90,
            metadata_json={'videoGateWords':[{'word':'audio-only','start':5,'end':5.5}]})
        project=StudioProject(user_id=owner.id,name='Tail extent integration',settings_json={})
        session.add_all([asset,project]);await session.flush()
        session.add(SceneDetectionResult(asset_id=asset.id,scenes_json=[{'start':0,'end':6}],algorithm='test-cache'))
        job=StudioMediaJob(user_id=owner.id,project_id=project.id,asset_id=asset.id,kind='creative_analysis',
            status='queued',payload_json={'autopilot':{'version':2},'count':1,'minSeconds':1,'maxSeconds':6,
                'variationMode':'MAX_DIVERSITY','semanticAnalysis':False})
        session.add(job);await session.commit()
    seen={}
    async def generate(path,scenes,words,duration,*args,**kwargs):
        seen.update(duration=duration,scenes=scenes,words=words)
        return [{'index':0,'analysisMethod':'visual','semanticAnalysis':{'status':'NOT_RUN'},
            'duration':duration,'sourceStart':0,'sourceEnd':duration,
            'segments':[{'start':0,'end':duration}]}],{}
    monkeypatch.setattr(creative_autopilot,'generate',generate)
    monkeypatch.setattr(ai,'understand_scenes',AsyncMock(return_value=None))
    _,result=await studio_media._creative_analysis(job)
    assert 3.9<=seen['duration']<4.12 and seen['words']==[]
    assert all(0<=s['start']<s['end']<=seen['duration'] for s in seen['scenes'])
    assert result['duration']==seen['duration'] and result['metadata']['duration']==seen['duration']


@pytest.mark.real_ffmpeg
async def test_success_without_frame_retries_within_scene_and_records_actual_sample(tmp_path,monkeypatch):
    from app.services import ffmpeg as ff
    source=tmp_path/'source.mp4'
    subprocess.run([ff.ffmpeg_bin(),'-v','error','-f','lavfi','-i','testsrc2=s=160x90:r=12:d=4',
        '-c:v','libx264','-preset','ultrafast','-y',str(source)],check=True,capture_output=True,timeout=30)
    original=ff.run;attempts=[]
    async def missing_once(args,**kwargs):
        attempts.append(float(args[args.index('-ss')+1]))
        if len(attempts)==1:return ''
        return await original(args,**kwargs)
    monkeypatch.setattr(ff,'run',missing_once)
    scene={'scene_id':7,'start':2,'end':4}
    first=await ai._frames(source,scene,'retry-asset','frame-owner',count=1)
    assert len(attempts)==2 and first[0][0]==attempts[1] and 2<=first[0][0]<4
    again=await ai._frames(source,scene,'retry-asset','frame-owner',count=1)
    assert again==first and len(attempts)==2


def meaning(scene_id):
    role='PAYOFF' if scene_id==24 else 'REACTION' if scene_id==25 else 'SETUP' if scene_id==18 else 'ACTION' if 18<scene_id<28 else 'FILLER'
    return dict(scene_id=scene_id,scene_type=role,summary='Observed event '+str(scene_id),emotion='SURPRISE' if scene_id==25 else 'NEUTRAL',
        confidence=.95,score=.8,hook_score=.95 if scene_id in {20,21,22,25} else .2,
        reaction_score=.99 if scene_id==25 else .01,payoff_score=.99 if scene_id==24 else .01,
        focus_x=.6,ocr='',reason='Observed in supplied frames and speech')


def catalog():
    return scene_catalog([], [{'word':'wow!','start':92,'end':92.5}],128)


def install_model(monkeypatch,calls,*,bad_hooks=False,fail=False,duration=128):
    original=httpx.AsyncClient
    async def handler(request):
        body=json.loads(request.content);calls.append(body)
        assert str(request.url)=='https://api.openai.com/v1/responses'
        if fail:return httpx.Response(429,json={'error':{'code':'insufficient_quota','message':'quota'}})
        name=body['text']['format']['name']
        if name=='creative_scene_meaning_v3':
            texts=body['input'][0]['content']
            scenes=[json.loads(t['text']) for t in texts if t['type']=='input_text' and t['text'].startswith('{')]
            assert len([t for t in texts if t['type']=='input_image'])==3*len(scenes)
            assert all('nearby_speech' in s for s in scenes)
            result={'scenes':{str(s['scene_id']):{k:v for k,v in meaning(s['scene_id']).items() if k!='scene_id'} for s in scenes}}
        elif name=='creative_narrative_story':
            data=json.loads(body['input'][0]['content'][0]['text'])
            available={sid:u['id'] for u in data['units'] for sid in u['sceneIds']}
            result={'story':'The complete observed event, from setup through the final outcome',
                'setup_unit_ids':[available[18]],'action_unit_ids':[available[20],available[21]],
                'climax_unit_ids':[available[24]],'climax_scene_ids':[24],'essential_unit_ids':[available[i] for i in (18,20,21,24)],
                'optional_unit_ids':[available[i] for i in (19,22,23,25,26,27)],'dependencies':[]}
        else:
            data=json.loads(body['input'][0]['content'][0]['text'])
            result={'hooks':{str(p['variant_index']):{'hook_text':'Посмотрите на момент '+str(p['variant_index']+1),
                'evidence_scene_ids':[99999 if bad_hooks else p['opening_scene_id']]} for p in data['variants']}}
        return httpx.Response(200,json={'status':'completed','output':[{'content':[{'type':'output_text','text':json.dumps(result)}]}]})
    monkeypatch.setattr(ai.httpx,'AsyncClient',lambda **kw:original(transport=httpx.MockTransport(handler),**kw))
    async def frame(args,**kw):Image.new('RGB',(512,288),'blue').save(args[-1]);return ''
    monkeypatch.setattr(ai.ff,'run',frame)
    from app.services.ffmpeg import MediaInfo
    monkeypatch.setattr(ai.ff,'probe',AsyncMock(return_value=MediaInfo(duration=duration,video_duration=duration,
        width=1280,height=720,fps=25,video_codec='h264')))
    monkeypatch.setattr(settings,'creative_text_api_key','synthetic-test-key')


async def test_semantic_frames_drive_the_event_and_grounded_hooks(monkeypatch,tmp_path):
    calls=[];install_model(monkeypatch,calls)
    source=tmp_path/'source.mp4';source.write_bytes(b'synthetic-source')
    scenes=catalog()
    notice=await ai.understand_scenes(source,scenes,'asset','owner',required=True)
    assert 'ИИ' in notice and any(s.get('classificationSource')=='ai' for s in scenes)
    plans=build_diverse_plans(scenes,[],128,count=5,minimum=15,maximum=30,asset_id='asset',semantic=True,language='ru')
    assert all(set(s['sceneId'] for s in p['segments'])<=set(range(18,28)) for p in plans)
    assert all(p['segments'][-1]['sceneId']==24 for p in plans)  # observed outcome, not the video's last frame
    reaction=next(p for p in plans if p['strategy']=='REACTION_FIRST')
    assert reaction['segments'][0]['sceneId']==25
    await ai.ground_hooks(plans,scenes,language='ru',rules={})
    for p in plans:
        assert p['hookSource']=='scene_ai' and p['semanticAnalysis']['status']=='COMPLETED'
        assert_renderable(p,plans)
    assert len({p['hookText'] for p in plans})==5
    count=len(calls)
    again=catalog();await ai.understand_scenes(source,again,'asset','owner',required=True)
    assert len(calls)==count and next(s for s in again if s.get('semanticAnalysis'))['semanticAnalysis']['cacheHit']


async def test_missing_key_and_service_failure_do_not_become_ai_success(monkeypatch,tmp_path):
    monkeypatch.setattr(settings,'creative_text_api_key','')
    frames=AsyncMock();monkeypatch.setattr(ai,'_frames',frames)
    with pytest.raises(ai.SemanticAnalysisError,match='ключ'):
        await ai.understand_scenes(tmp_path/'absent',catalog(),'asset','owner',required=True)
    frames.assert_not_awaited()
    source=tmp_path/'source.mp4';source.write_bytes(b'source')
    calls=[];install_model(monkeypatch,calls,fail=True)
    # The real frame stub is required after checking the early configuration gate.
    monkeypatch.undo();install_model(monkeypatch,calls,fail=True)
    scenes=catalog()
    with pytest.raises(ai.SemanticAnalysisError,match='лимит|баланс'):
        await ai.understand_scenes(source,scenes,'failed-asset','owner',required=True)
    assert not any(s.get('classificationSource')=='ai' for s in scenes)


async def test_long_source_has_a_bounded_frame_and_request_budget(monkeypatch,tmp_path):
    calls=[];install_model(monkeypatch,calls,duration=800)
    source=tmp_path/'long.mp4';source.write_bytes(b'long-source')
    scenes=scene_catalog([],[],800)
    await ai.understand_scenes(source,scenes,'long-asset','owner',required=True)
    observed=[s for s in scenes if s.get('classificationSource')=='ai']
    assert len(observed)<=settings.creative_scene_max_scenes
    assert len(calls)<settings.creative_text_calls_per_project
    sampled_ids={s['scene_id'] for s in observed}
    assert 1 in sampled_ids and len(scenes) in sampled_ids


async def test_studio_uses_semantic_evidence_and_reuses_source_speech(auth_client,monkeypatch,tmp_path):
    from sqlalchemy import select,func
    from app.db.base import SessionMaker
    from app.db.models import User,MediaAsset,StudioProject,StudioProjectAsset,StudioMediaJob,SceneDetectionResult,CreativeCandidate,CreativeVariant
    from app.db.auto_creative_models import SourceScene
    from app.services import studio_media,auto_creative_sources
    from app.services.ffmpeg import MediaInfo
    from app.services.storage import storage
    from app.api.routes import studio
    calls=[];install_model(monkeypatch,calls)
    monkeypatch.setattr(studio,'enqueue',AsyncMock())
    monkeypatch.setattr(studio_media.ff,'probe',AsyncMock(return_value=MediaInfo(duration=128,video_duration=128,fps=25,
        width=1280,height=720,video_codec='h264',audio_codec='aac')))
    transcribe=Mock(side_effect=AssertionError('The same source speech must be reused'))
    monkeypatch.setattr(studio_media,'source_timings',transcribe)
    monkeypatch.setattr(studio_media,'subtitles_available',lambda:True)
    monkeypatch.setattr(auto_creative_sources,'analyze_signals',AsyncMock())
    path=storage.path('test/semantic-source.mp4');path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(b'source')
    async with SessionMaker() as s:
        owner=await s.scalar(select(User))
        asset=MediaAsset(user_id=owner.id,type='video',status='ready',source_path='test/semantic-source.mp4',
            filename='source.mp4',mime_type='video/mp4',size_bytes=6,duration_ms=128000,width=1280,height=720)
        project=StudioProject(user_id=owner.id,name='Semantic integration',settings_json={'sourceLanguage':'auto'})
        candidate=CreativeCandidate(user_id=owner.id,provider='manual',provider_reference_id='semantic-test',url='https://example.com/source.mp4',title='Owned test')
        s.add_all([asset,project,candidate]);await s.flush()
        s.add(StudioProjectAsset(project_id=project.id,asset_id=asset.id,position=0))
        s.add(SceneDetectionResult(asset_id=asset.id,scenes_json=[],algorithm='test-cache'))
        s.add(StudioMediaJob(user_id=owner.id,project_id=project.id,asset_id=asset.id,kind='creative_analysis',status='ready',
            payload_json={},result_json={'sourceWords':[{'word':'wow!','start':92,'end':92.5}]}))
        await s.commit();pid,aid,cid=str(project.id),str(asset.id),str(candidate.id)
    created=await auth_client.post('/studio/projects/'+pid+'/creative',json={'assetId':aid,'count':5,'minSeconds':15,'maxSeconds':30,'semanticAnalysis':True})
    assert created.status_code==202,created.text
    from uuid import UUID
    jid=UUID(created.json()['id'])
    async with SessionMaker() as s:
        job=await s.get(StudioMediaJob,jid)
        assert job.payload_json['variationMode']=='MAX_DIVERSITY' and job.payload_json['semanticAnalysis']
        job.payload_json={**job.payload_json,'sourceCandidateId':cid};await s.commit()
    await studio_media.run_media_job(str(jid))
    async with SessionMaker() as s:
        job=await s.get(StudioMediaJob,jid)
        assert job.status=='ready',job.error_message
        assert job.result_json['transcriptReused']
        assert job.result_json['semanticAnalysis']['status']=='COMPLETED'
        plans=job.result_json['plans'];assert len(plans)==5
        assert all(p['hookSource']=='scene_ai' and p.get('creativeDnaId') for p in plans)
        assert await s.scalar(select(func.count()).select_from(CreativeVariant).where(CreativeVariant.analysis_job_id==jid))==5
        assert await s.scalar(select(func.count()).select_from(SourceScene))>0
    transcribe.assert_not_called()


@pytest.mark.parametrize('change',[
    lambda rows:rows+rows[:1],lambda rows:[],lambda rows:[{**rows[0],'scene_id':999}],
    lambda rows:[{**rows[0],'confidence':float('nan')}],lambda rows:[{**rows[0],'payoff_score':2}],
])
def test_malformed_scene_evidence_is_rejected(change):
    with pytest.raises(ValueError):ai.validate_meanings(change([meaning(24)]),[24])


def test_scene_schema_requires_original_nonconsecutive_ids():
    schema=ai.indexed_schema('scenes',ai.Meaning,[17,193],'scene_id')
    assert schema['properties']['scenes']['required']==['17','193']
    assert set(schema['properties']['scenes']['properties'])=={'17','193'}
    assert not schema['properties']['scenes']['additionalProperties']
    assert 'scene_id' not in schema['$defs']['entry']['properties']
    rows={str(i):{k:v for k,v in meaning(i).items() if k!='scene_id'} for i in [17,193]}
    assert [r.scene_id for r in ai.validate_meanings(ai.indexed_rows({'scenes':rows},'scenes',[17,193],'scene_id'),[17,193])]==[17,193]


@pytest.mark.parametrize('rows',[{}, {'1':{}}, {'17':{},'193':{},'194':{}}, {'17':{'scene_id':193},'193':{}}])
def test_indexed_scene_response_cannot_drop_or_replace_ids(rows):
    with pytest.raises(ai.SemanticAnalysisError):ai.indexed_rows({'scenes':rows},'scenes',[17,193],'scene_id')


async def test_hook_cannot_use_an_event_missing_from_the_variant(monkeypatch,tmp_path):
    calls=[];install_model(monkeypatch,calls,bad_hooks=True)
    source=tmp_path/'source.mp4';source.write_bytes(b'source')
    scenes=catalog();await ai.understand_scenes(source,scenes,'hook-asset','owner',required=True)
    plans=build_diverse_plans(scenes,[],128,count=5,minimum=15,maximum=30,asset_id='asset',semantic=True)
    before=deepcopy(plans)
    with pytest.raises(ai.SemanticAnalysisError,match='сцену'):
        await ai.ground_hooks(plans,scenes,language='ru',rules={})
    assert plans==before


def test_semantic_planner_rejects_unrelated_samples_and_unobserved_payoff():
    scenes=catalog()
    for s in scenes:s.update(meaning(s['scene_id']),classificationSource='ai')
    plans=build_diverse_plans(scenes,[],128,count=5,minimum=15,maximum=30,asset_id='asset',semantic=True)
    assert all(p['segments'][-1]['sceneId']==24 for p in plans)
    for s in scenes:s['payoff_score']=0
    with pytest.raises(ValueError,match='развязку'):
        build_diverse_plans(scenes,[],128,count=5,minimum=15,maximum=30,asset_id='asset',semantic=True)
