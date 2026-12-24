"""Genre routing, no repeated hooks, complete audio phrases and exact captions."""
from copy import deepcopy
from pathlib import Path
from array import array
import subprocess
import pytest
from app.schemas.autopilot import DesignProfile
from app.services.creative_content_type import ContentClassification
from app.services.creative_montage_strategies import plan_genre,finalize_genre_plans
from app.services.creative_timeline import validate_timeline
from app.services.creative_audio import project_words,merge_contiguous_spans,render_audio
from app.services import ffmpeg as ff


@pytest.mark.real_ffmpeg
async def test_audio_measurements_stop_at_the_actual_video_end(tmp_path):
    from app.services.creative_audio import analyze_audio
    source=tmp_path/'long-audio.wav'
    subprocess.run([ff.ffmpeg_bin(),'-v','error','-f','lavfi','-i','sine=frequency=440:duration=6',
        '-y',str(source)],check=True,capture_output=True,timeout=30)
    measured=await analyze_audio(source,[],4,True)
    assert 79<=len(measured['rms'])<=81
    assert max(measured['quietBoundaries'])<=4 and max(measured['phraseBoundaries'])<=4


def test_audio_qa_detects_wrong_track_repeated_phrase_and_timing_drift():
    import numpy as np
    from app.services.creative_audio import waveform_match
    rng=np.random.default_rng(42);signal=rng.normal(0,.1,8000*12)
    assert waveform_match(signal,signal*.3)['status']=='PASS'
    assert waveform_match(signal,np.roll(signal,800))['status']=='FAIL'
    repeated=signal.copy();repeated[40000:]=np.resize(signal[:40000],len(signal)-40000)
    assert waveform_match(signal,repeated)['status']=='FAIL'
    assert waveform_match(signal,rng.normal(0,.1,len(signal)))['status']=='FAIL'
    # Equivalent correlation peaks in a periodic tone are not timing evidence.
    tone=np.sin(np.arange(8000*12)*2*np.pi*440/8000)*.1
    assert waveform_match(tone,tone*.3)['status']=='PASS'
    assert waveform_match(signal,np.roll(signal,400))['status']=='FAIL'


def classification(kind='LIFESTYLE_AESTHETIC',role='MUSIC_WITH_VOCALS',independent=False):
    return ContentClassification(content_type=kind,confidence=.95,audio_role=role,audio_role_confidence=.9,
        speech_essential=False,independent_scenes=independent,explanation='Observed complete scenic sequence',
        important_scene_ids=[1,2,3,4],warnings=[],episode_groups=[])


def scenes(duration=28,count=8):
    return [{'scene_id':i+1,'start':i*duration/count,'end':(i+1)*duration/count,'duration':duration/count,
        'classificationSource':'ai','confidence':.95,'scene_type':'ACTION','summary':'Observed scenery',
        'hook_score':.7,'reaction_score':.1,'payoff_score':.1} for i in range(count)]


def features(duration=28):
    return {'complete':True,'hasAudio':True,'quietBoundaries':[0,duration],'phraseBoundaries':[0,duration],
        'rms':[.1]*round(duration/.05),'hop':.05,'beatConfidence':.1}


def test_scenic_song_with_unpunctuated_lyrics_does_not_require_narrative_sentences():
    words=[{'word':f'lyric{i}','start':i*.5,'end':i*.5+.35} for i in range(50)]
    opts=dict(classification=classification(),features=features(),count=3,minimum=15,maximum=30,
        asset_id='source',language='ru',platform='instagram',design=DesignProfile().model_dump(by_alias=True),speech_checked=True)
    plans=plan_genre(scenes(),words,28,**opts)
    plans=finalize_genre_plans(plans,requested=3,duration=28,words=words,features=features())
    assert len(plans)==1 and plans[0]['contentType']=='LIFESTYLE_AESTHETIC'
    assert plans[0]['audioPlan']['mode']=='SOURCE_BED' and plans[0]['audioPlan']['sourceStart']==0
    assert plans[0]['duration']==28 and plans[0]['actualVariants']==1
    assert plans[0]['creationWarnings'] and validate_timeline(plans[0],28,words,features())['status']=='PASS'
    assert not plans[0].get('narrative')


def test_music_uses_distinct_complete_phrase_windows_with_no_vocal_cut():
    f=features(50);f.update(quietBoundaries=[0,16,32,48,50],phraseBoundaries=[0,16,32,48,50])
    plans=plan_genre(scenes(50,16),[],50,classification=classification('MUSIC_PERFORMANCE','MUSIC'),features=f,
        count=3,minimum=15,maximum=30,asset_id='music',language='ru',platform='instagram',
        design=DesignProfile().model_dump(by_alias=True),speech_checked=True)
    plans=finalize_genre_plans(plans,requested=3,duration=50,words=[],features=f)
    assert len(plans)==3 and len({p['segments'][0]['start'] for p in plans})==3
    for p in plans:
        assert p['audioPlan']['mode']=='SOURCE_BED'
        assert p['audioPlan']['sourceStart'] in {0,16,32}
        assert validate_timeline(p,50,[],f)['status']=='PASS'


def test_long_scenery_with_continuous_ambience_uses_visual_bounds_not_finished_speech():
    f=features(60);f.update(quietBoundaries=[0,60],phraseBoundaries=[0,60])
    plans=plan_genre(scenes(60,12),[],60,classification=classification('LIFESTYLE_AESTHETIC','AMBIENCE'),features=f,
        count=3,minimum=15,maximum=30,asset_id='scenery',language='ru',platform='instagram',
        design=DesignProfile().model_dump(by_alias=True),speech_checked=True)
    plans=finalize_genre_plans(plans,requested=3,duration=60,words=[],features=f)
    assert len(plans)==3 and len({p['segments'][0]['start'] for p in plans})==3
    assert all(p['audioPlan']['mode']=='SOURCE_BED' and p['audioPlan']['edgeFadeMs']==120 for p in plans)
    assert all(p['hookType']=='VISUAL_OPENING' for p in plans)


def test_timeline_rejects_repeated_hook_and_only_explicit_replay_can_allow_it():
    p={'assetId':'source','sourceEnd':20,'autopilotVersion':2,'contentType':'LIFESTYLE_AESTHETIC','duration':12,
        'segments':[{'start':5,'end':7},{'start':0,'end':10}],'designProfile':{}}
    assert validate_timeline(p,20)['status']=='FAIL'
    p.update(editingStrategy='RESULT_FIRST_REPLAY',designProfile={'allowReplay':True})
    assert not validate_timeline(p,20)['errors']
    p['designProfile']['allowReplay']=False
    assert validate_timeline(p,20)['status']=='FAIL'


def test_word_timings_keep_original_silence_and_actual_render_offsets():
    words=[{'word':'First','start':2.8,'end':3.1},{'word':'Second','start':8.5,'end':8.8}]
    p={'segments':[{'start':2,'end':4},{'start':8,'end':10}],'audioPlan':{'mode':'SCENE_SYNC'}}
    mapped=project_words(words,p,[{'start':2,'end':4,'timelineStart':0,'renderDuration':2.033},
        {'start':8,'end':10,'timelineStart':2.033,'renderDuration':2}])
    assert mapped==[{'word':'First','start':.8,'end':1.1},{'word':'Second','start':2.533,'end':2.833}]
    assert merge_contiguous_spans([{'start':0,'end':4},{'start':4,'end':8},{'start':12,'end':15}])==[
        {'start':0,'end':8},{'start':12,'end':15}]


def test_cutting_a_word_is_a_hard_failure_not_a_warning():
    p={'assetId':'s','duration':12,'contentType':'MUSIC_PERFORMANCE','autopilotVersion':2,
        'segments':[{'start':0,'end':12}],'audioPlan':{'mode':'SOURCE_BED','sourceStart':0,'role':'MUSIC_WITH_VOCALS'}}
    words=[{'word':'unfinished','start':11.8,'end':12.5}]
    report=validate_timeline(p,20,words,features(20))
    assert report['status']=='FAIL' and any('слово' in e for e in report['errors'])


def test_unknown_dialogue_is_not_silently_sent_to_visual_montage():
    c=classification('UNKNOWN','UNKNOWN');c.confidence=.5
    with pytest.raises(ValueError):
        plan_genre(scenes(),[{'word':'context','start':0,'end':1}],28,classification=c,features=features(),count=3,
            minimum=15,maximum=30,asset_id='s',language='ru',platform='instagram',design=DesignProfile().model_dump(by_alias=True),speech_checked=True)


@pytest.mark.real_ffmpeg
@pytest.mark.skipif(not ff.ffmpeg_available(),reason='ffmpeg unavailable')
async def test_audio_bed_preserves_the_original_sound_once_even_when_images_are_reordered(tmp_path):
    import numpy as np
    source=tmp_path/'original.wav'
    subprocess.run([ff.ffmpeg_bin(),'-v','error','-f','lavfi','-i',
        'aevalsrc=0.4*sin(2*PI*(200+40*t)*t):s=44100:d=12','-c:a','pcm_s16le','-y',str(source)],check=True,capture_output=True,timeout=30)
    p={'duration':12,'sourceEnd':12,'sourceWords':[],'audioPlan':{'mode':'SOURCE_BED','sourceStart':0,'normalize':False},
        'segments':[{'start':8,'end':12},{'start':0,'end':4},{'start':4,'end':8}]}
    rendered=[{**s,'renderDuration':4,'timelineStart':i*4} for i,s in enumerate(p['segments'])]
    result=await render_audio(source,p,rendered,tmp_path)
    def samples(path):
        raw=subprocess.check_output([ff.ffmpeg_bin(),'-v','error','-i',str(path),'-ac','1','-ar','8000','-f','f32le','-'])
        return np.frombuffer(raw,dtype='<f4')
    before,after=samples(source),samples(result)
    assert abs(len(before)-len(after))<8
    assert np.corrcoef(before[:len(after)],after[:len(before)])[0,1]>.9999
