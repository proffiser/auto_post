"""Genre contracts use explicit model fixtures; actual model acceptance is separate."""
from unittest.mock import AsyncMock
from uuid import uuid4
from PIL import Image
from app.services import creative_content_type as content
from app.services.creative_montage_strategies import plan_genre
from app.schemas.autopilot import DesignProfile
from test_autopilot_montage import scenes,features,classification


async def test_sung_lyrics_do_not_become_spoken_context_after_model_repair(tmp_path,monkeypatch):
    source=tmp_path/'source-fixture.mp4';source.write_bytes(b'fixture')
    frame=tmp_path/'frame.jpg';Image.new('RGB',(16,16),'blue').save(frame)
    monkeypatch.setattr(content,'_frames',AsyncMock(return_value=[(0,frame),(.5,frame),(1,frame)]))
    good=classification('MUSIC_PERFORMANCE','MUSIC_WITH_VOCALS').model_dump(mode='json')
    bad={**good,'speech_essential':True}
    model=AsyncMock(side_effect=[bad,good]);monkeypatch.setattr(content,'_response',model)
    result=await content.classify(source,scenes(),[],{**features(),'peakRms':.1},uuid4(),uuid4())
    assert result.content_type.value=='MUSIC_PERFORMANCE' and not result.speech_essential
    assert model.await_count==2


async def test_verified_lifestyle_gate_repairs_routine_walk_misclassified_as_story(tmp_path,monkeypatch):
    import hashlib
    source=tmp_path/'walking-fixture.mp4';source.write_bytes(b'actual fixture fingerprint')
    frame=tmp_path/'walk.jpg';Image.new('RGB',(16,16),'blue').save(frame)
    monkeypatch.setattr(content,'_frames',AsyncMock(return_value=[(0,frame),(.5,frame),(1,frame)]))
    good=classification('LIFESTYLE_AESTHETIC','AMBIENCE').model_dump(mode='json')
    bad=classification('NARRATIVE','DIALOGUE').model_dump(mode='json');bad['speech_essential']=True
    model=AsyncMock(side_effect=[bad,good]);monkeypatch.setattr(content,'_response',model)
    asset=uuid4();gate={'assetId':str(asset),'video_analyzed':True,'sampling_complete':True,
        'checksum':hashlib.sha256(source.read_bytes()).hexdigest(),'content_type':'LIFESTYLE','summary':'An ordinary scenic walk'}
    observed=await content.classify(source,scenes(),[],features(),asset,uuid4(),source_gate=gate)
    assert observed.content_type.value=='LIFESTYLE_AESTHETIC' and not observed.speech_essential
    assert model.await_count==2
    assert 'sourceGateEvidence' in model.call_args_list[0].args[2][0]['text']


async def test_unmatched_gate_fingerprint_cannot_override_actual_content(tmp_path,monkeypatch):
    source=tmp_path/'actual.mp4';source.write_bytes(b'fixture')
    frame=tmp_path/'actual.jpg';Image.new('RGB',(16,16),'blue').save(frame)
    monkeypatch.setattr(content,'_frames',AsyncMock(return_value=[(0,frame),(.5,frame),(1,frame)]))
    model=AsyncMock(return_value=classification('NARRATIVE','DIALOGUE').model_dump(mode='json'))
    monkeypatch.setattr(content,'_response',model)
    asset=uuid4();gate={'assetId':str(asset),'video_analyzed':True,'sampling_complete':True,
        'checksum':'another-file','content_type':'LIFESTYLE'}
    observed=await content.classify(source,scenes(),[],features(),asset,uuid4(),source_gate=gate)
    assert observed.content_type.value=='NARRATIVE' and model.await_count==1
    assert 'sourceGateEvidence' not in model.call_args.args[2][0]['text']


async def test_nonessential_background_speech_is_not_an_editing_risk(tmp_path,monkeypatch):
    source=tmp_path/'background.mp4';source.write_bytes(b'fixture')
    frame=tmp_path/'background.jpg';Image.new('RGB',(16,16),'blue').save(frame)
    monkeypatch.setattr(content,'_frames',AsyncMock(return_value=[(0,frame),(.5,frame),(1,frame)]))
    good=classification('LIFESTYLE_AESTHETIC','AMBIENCE').model_dump(mode='json')
    bad={**good,'warnings':['Фоновая речь не критична для понимания видео.']}
    model=AsyncMock(side_effect=[bad,good]);monkeypatch.setattr(content,'_response',model)
    observed=await content.classify(source,scenes(),[],features(),uuid4(),uuid4())
    assert not observed.warnings and model.await_count==2


async def test_actual_audio_uncertainty_remains_a_warning(tmp_path,monkeypatch):
    source=tmp_path/'uncertain.mp4';source.write_bytes(b'fixture')
    frame=tmp_path/'uncertain.jpg';Image.new('RGB',(16,16),'blue').save(frame)
    monkeypatch.setattr(content,'_frames',AsyncMock(return_value=[(0,frame),(.5,frame),(1,frame)]))
    observed=classification('LIFESTYLE_AESTHETIC','AMBIENCE').model_dump(mode='json')
    observed['warnings']=['Не удалось уверенно определить роль звука.']
    model=AsyncMock(return_value=observed);monkeypatch.setattr(content,'_response',model)
    result=await content.classify(source,scenes(),[],features(),uuid4(),uuid4())
    assert result.warnings==observed['warnings'] and model.await_count==1


def test_music_uses_musical_boundaries_even_when_spoken_intro_is_marked_essential():
    observed=classification('MUSIC_PERFORMANCE','MIXED').model_copy(update={'speech_essential':True})
    plans=plan_genre(scenes(),[],28,classification=observed,features=features(),count=3,minimum=15,maximum=30,
        asset_id=str(uuid4()),language='auto',platform='instagram',speech_checked=True,
        design=DesignProfile().model_dump(mode='json',by_alias=True))
    assert plans and all(plan['editingStrategy']=='MUSIC_SYNC' for plan in plans)
    assert all(plan['segments'][0]['start']==0 and plan['segments'][-1]['end']==28 for plan in plans)
