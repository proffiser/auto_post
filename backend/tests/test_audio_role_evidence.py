"""Heard audio, rather than silent images or lyrics, informs the source gate."""
import base64,hashlib,json
from uuid import uuid4
from unittest.mock import AsyncMock
import pytest
from app.services import creative_audio_phrases as audio
from app.services.creative_understanding import SemanticAnalysisError
from test_audio_phrase_verification import source,provider,configured_audio_provider


def role(**changes):
    return {'role':'MUSIC_WITH_VOCALS','music_present':True,'speech_present':False,
        'confidence':.96,'explanation':'Actual singing in the recording',**changes}


@pytest.mark.parametrize('reason',[
    'Нет явного контента за пределами музыкального выступления.',
    'Отсутствие явных визуальных элементов музыкального исполнения.',
    'Отсутствие субтитров затрудняет проверку музыкальных фраз.',
    'Нет обрывов музыкальных и вокальных фраз.',
    'No musical instruments are visible.',
    'No music cuts or abrupt transitions.',
])
def test_visual_or_editing_absence_is_not_absent_audio(reason):
    from app.services.video_suitability import contradicts_heard_audio
    assert not contradicts_heard_audio(reason,audio.AudioRoleReview(**role()))


@pytest.mark.parametrize('reason',[
    'Нет музыки.', 'Отсутствие музыки снижает соответствие.',
    'Музыка отсутствует.', 'В видео не содержится музыки.',
    'No music is present.', 'Music is absent.', 'There is no audible music.',
    'Нет вокала.', 'Singing is absent.',
])
def test_actual_absence_claim_still_contradicts_heard_singing(reason):
    from app.services.video_suitability import contradicts_heard_audio
    assert contradicts_heard_audio(reason,audio.AudioRoleReview(**role()))


def test_instrumental_music_does_not_prove_vocals_present():
    from app.services.video_suitability import contradicts_heard_audio
    heard=audio.AudioRoleReview(**role(role='MUSIC'))
    assert not contradicts_heard_audio('Нет вокала.',heard)
    assert contradicts_heard_audio('Нет музыки.',heard)


@pytest.mark.parametrize('duration,expected',[(20,[(0,20)]),(100,[(0,12),(44,56),(88,100)])])
async def test_actual_audio_ranges_and_source_bound_cache(source,monkeypatch,duration,expected):
    calls,claims=provider(monkeypatch,[role()]);owner,asset,flow=uuid4(),uuid4(),uuid4()
    evidence=await audio.review_audio_role(source,duration,owner=owner,flow_id=flow)
    assert evidence['status']=='VERIFIED' and evidence['review']['music_present']
    assert evidence['sourceChecksum']==hashlib.sha256(source.read_bytes()).hexdigest()
    assert audio.audio_bytes.await_count==len(expected)
    assert [tuple(call.args[1:]) for call in audio.audio_bytes.await_args_list]==expected
    assert all(base64.b64decode(v['input_audio']['data']).startswith(b'RIFF')
        for v in calls[0]['messages'][1]['content'] if v['type']=='input_audio')
    assert len(calls)==1 and claims.call_args.args[2]=='creative_audio_role'
    assert await audio.review_audio_role(source,duration,owner=owner,flow_id=flow)==evidence
    assert len(calls)==1
    source.write_bytes(b'different recording')
    changed=await audio.review_audio_role(source,duration,owner=owner,flow_id=flow)
    assert changed['sourceChecksum']!=evidence['sourceChecksum'] and len(calls)==2
    await audio.review_audio_role(source,duration,owner=uuid4(),flow_id=flow)
    assert len(calls)==3


async def test_uncertain_listening_is_not_verified_music_or_silence(source,monkeypatch):
    provider(monkeypatch,[role(confidence=.6)])
    evidence=await audio.review_audio_role(source,20,owner=uuid4(),flow_id=uuid4())
    assert evidence['status']=='UNCERTAIN'
    assert audio.verified_audio_role(evidence,evidence['sourceChecksum']) is None


async def test_audio_provider_error_is_not_a_content_rejection_and_does_not_leak_details(source,monkeypatch):
    provider(monkeypatch,[429])
    with pytest.raises(SemanticAnalysisError) as exc:
        await audio.review_audio_role(source,20,owner=uuid4(),flow_id=uuid4())
    assert 'provider-private-detail' not in str(exc.value)


async def test_contradictory_audio_role_is_repaired_before_caching(source,monkeypatch):
    calls,_=provider(monkeypatch,[role(music_present=False),role()])
    value=await audio.review_audio_role(source,20,owner=uuid4(),flow_id=uuid4())
    assert len(calls)==2 and value['review']['music_present']
    assert audio.verified_audio_role(value,'another file') is None


@pytest.mark.parametrize('has_audio',[True,False])
@pytest.mark.parametrize('confidence',[.96,.6])
async def test_genre_gate_receives_actual_audio_evidence(monkeypatch,tmp_path,has_audio,confidence):
    from app.schemas.creative_search import SearchBrief
    from app.services import video_suitability as gate
    from test_video_frame_pipeline import prepare
    from test_creative_search_gate import result
    path=prepare(monkeypatch,tmp_path);gate.ff.probe.return_value.has_audio=has_audio
    digest=hashlib.sha256(path.read_bytes()).hexdigest()
    evidence={'version':'actual-audio-role-v1','status':'VERIFIED' if confidence>=.85 else 'UNCERTAIN','sourceChecksum':digest,
        'sampleRanges':[[0,24]],'coverage':'FULL','review':role(confidence=confidence)}
    heard=AsyncMock(return_value=evidence);monkeypatch.setattr(audio,'review_audio_role',heard,raising=False)
    payloads=[]
    async def model(cls,name,content,*args,**kwargs):
        payload=json.loads(content[0]['text'])
        if cls is gate.FrameBatch:
            value=cls(frames=[gate.FrameObservation(frame_id=i,summary='A person holding a microphone',main_subject_box=[0,0,1,1],overlays=[])
                for i in payload['frameIds']])
        else:
            payloads.append(payload);value=result().model_copy(update={'content_type':'MUSIC',
                'reasons':['Нет явного контента за пределами музыкального выступления.']})
        if kwargs.get('validate'):kwargs['validate'](value)
        return value
    monkeypatch.setattr(gate,'ask_model',model)
    value=await gate.VideoSuitabilityAnalyzer().analyze(path,SearchBrief(genre_aware=True,desired_content_types=['MUSIC']),
        owner=uuid4(),flow_id=uuid4(),scenes=[])
    if has_audio:
        heard.assert_awaited_once()
        assert payloads[0]['audioEvidence']==evidence and value['audio_evidence']==evidence
        if confidence<.85:
            assert value['decision']=='WARN'
            assert any('роль звука' in message for message in value['warning_reasons'])
    else:heard.assert_not_awaited()


async def test_heard_music_repairs_an_ambience_guess_without_changing_visual_genre(tmp_path,monkeypatch):
    from PIL import Image
    from app.services import creative_content_type as content
    from test_autopilot_montage import scenes,features,classification
    path=tmp_path/'source.mp4';path.write_bytes(b'actual recording')
    frame=tmp_path/'frame.jpg';Image.new('RGB',(16,16),'blue').save(frame)
    monkeypatch.setattr(content,'_frames',AsyncMock(return_value=[(0,frame),(.5,frame),(1,frame)]))
    good=classification('LIFESTYLE_AESTHETIC','MUSIC').model_dump(mode='json')
    bad={**good,'audio_role':'AMBIENCE'};model=AsyncMock(side_effect=[bad,good]);monkeypatch.setattr(content,'_response',model)
    asset=uuid4();digest=hashlib.sha256(path.read_bytes()).hexdigest()
    evidence={'version':'actual-audio-role-v1','status':'VERIFIED','sourceChecksum':digest,
        'sampleRanges':[[0,20]],'coverage':'FULL','review':role(role='MUSIC')}
    checked={'assetId':str(asset),'video_analyzed':True,'sampling_complete':True,'checksum':digest,
        'content_type':'LIFESTYLE','audio_evidence':evidence}
    value=await content.classify(path,scenes(),[],features(),asset,uuid4(),source_gate=checked)
    assert value.content_type.value=='LIFESTYLE_AESTHETIC' and value.audio_role=='MUSIC'
    assert model.await_count==2


async def test_stale_listening_proof_is_not_forwarded_to_visual_classifier(tmp_path,monkeypatch):
    from PIL import Image
    from app.services import creative_content_type as content
    from test_autopilot_montage import scenes,features,classification
    path=tmp_path/'source.mp4';path.write_bytes(b'current recording')
    frame=tmp_path/'frame.jpg';Image.new('RGB',(16,16),'blue').save(frame)
    monkeypatch.setattr(content,'_frames',AsyncMock(return_value=[(0,frame),(.5,frame),(1,frame)]))
    model=AsyncMock(return_value=classification('LIFESTYLE_AESTHETIC','AMBIENCE').model_dump(mode='json'))
    monkeypatch.setattr(content,'_response',model)
    asset=uuid4();checked={'assetId':str(asset),'video_analyzed':True,'sampling_complete':True,
        'checksum':hashlib.sha256(path.read_bytes()).hexdigest(),'content_type':'LIFESTYLE',
        'audio_evidence':{'version':'actual-audio-role-v1','status':'VERIFIED','sourceChecksum':'another recording',
            'sampleRanges':[[0,20]],'coverage':'FULL','review':role()}}
    value=await content.classify(path,scenes(),[],features(),asset,uuid4(),source_gate=checked)
    assert value.audio_role=='AMBIENCE' and model.await_count==1
    payload=json.loads(model.call_args.args[2][0]['text'])
    assert 'audio_evidence' not in payload['sourceGateEvidence']
