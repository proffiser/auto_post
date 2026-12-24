"""Visual stories use observed scenes without inventing reactions or speech."""
from copy import deepcopy
import pytest
from app.services.creative_diversity import build_diverse_plans,assert_renderable,assert_narrative,NARRATIVE_VERSION


def visual_fixture():
    bounds=[0.,3.667,7.333,11.033,14.536]
    scenes=[dict(scene_id=i+1,start=a,end=b,duration=b-a,scene_type='SETUP' if i==0 else 'ACTION',
        classificationSource='ai',confidence=.9,hook_score=.7,reaction_score=.1,payoff_score=.2,motion_score=.5,
        ocr='Какой вид вам нравится больше?') for i,(a,b) in enumerate(zip(bounds,bounds[1:]))]
    units=[dict(id=s['scene_id'],start=s['start'],end=s['end'],text='',sceneIds=[s['scene_id']]) for s in scenes]
    story=dict(version=NARRATIVE_VERSION,units=units,story='A scenic road and changing sky',setup_unit_ids=[1],
        action_unit_ids=[2],outcome_unit_ids=[4],outcome_scene_ids=[4],essential_unit_ids=[1,2,4],optional_unit_ids=[3],dependencies=[])
    return scenes,story


def plan(scenes,story,**kw):
    evidence=kw.pop('caption_evidence',{'captionSamples':['Какой вид вам нравится больше?']*4,
        'checkedFrames':20,'framePresence':.35,'sourceChecksum':'fixture-checksum'})
    return build_diverse_plans(scenes,[],14.536,count=5,minimum=10,maximum=20,asset_id='visual-source',
        language='ru',mode='BALANCED',strategies=['REACTION_FIRST','RESULT_FIRST','QUESTION_HOOK','STORY','FAST_CUT'],
        narrative=story,source_has_captions=True,caption_evidence=evidence,**kw)


def test_short_visual_source_produces_five_diverse_grounded_plans_with_original_audio():
    scenes,story=visual_fixture();plans=plan(scenes,story,speech_checked=True)
    assert len(plans)==5
    assert not {'REACTION_FIRST','RESULT_FIRST'}&{p['strategy'] for p in plans}
    assert plans[0]['requestedStrategy']=='REACTION_FIRST' and plans[0]['strategyAdapted']
    assert len({p['segments'][0]['start'] for p in plans})>=4
    assert len({p['hookType'] for p in plans})>=3
    assert len({p['duration'] for p in plans})>=3
    assert len({tuple((s['start'],s['end']) for s in p['segments']) for p in plans})>=3
    assert any(p['duration']>14.536 for p in plans)  # real teaser + complete body
    for p in plans:
        assert 10<=p['duration']<=20
        assert not p['subtitles'] and p['assetId']=='visual-source'
        assert {1,2,4}<=set(p['selectedUnitIds'])
        assert_renderable(p,plans)
        assert all(0<=s['start']<s['end']<=14.536 for s in p['segments'])
        body=[s for s in p['segments'] if not s.get('teaser')]
        assert all(a['end']<=b['start'] for a,b in zip(body,body[1:]))
        for s in p['segments']:
            if s.get('teaser'):assert s['originalAudioVolume']==1 and s['openingNarration']=='VISUAL_SCENE'


@pytest.mark.parametrize('bad_evidence',['unchecked_speech','moving_text','missing_text','uncertain_scene','spoken_unit','unchecked_captions','one_frame_caption'])
def test_visual_mode_requires_checked_absent_speech_and_consistent_captions(bad_evidence):
    scenes,story=visual_fixture();checked=True
    evidence={'captionSamples':['Same question']*4,'checkedFrames':20,'framePresence':.35,'sourceChecksum':'fixture'}
    if bad_evidence=='unchecked_speech':checked=False
    elif bad_evidence=='moving_text':evidence['captionSamples'][1]='Следующее произнесённое слово'
    elif bad_evidence=='missing_text':evidence['captionSamples']=[]
    elif bad_evidence=='uncertain_scene':scenes[1]['confidence']=.4
    elif bad_evidence=='spoken_unit':story['units'][0]['text']='An actual spoken sentence.'
    elif bad_evidence=='unchecked_captions':evidence['checkedFrames']=0
    else:evidence['framePresence']=.05
    with pytest.raises(ValueError):plan(scenes,story,speech_checked=checked,caption_evidence=evidence)


@pytest.mark.parametrize('damage',['mute_audio','lose_setup','lose_finale','trim_body','outside_scene','speech_unchecked','moving_caption','inject_speech'])
def test_visual_opening_does_not_weaken_context_caption_or_audio_guards(damage):
    scenes,story=visual_fixture();p=deepcopy(plan(scenes,story,speech_checked=True)[0])
    if damage=='mute_audio':p['segments'][0]['originalAudioVolume']=0
    elif damage=='lose_setup':p['segments']=[s for s in p['segments'] if 1 not in s.get('unitIds',[])]
    elif damage=='lose_finale':p['segments']=[s for s in p['segments'] if 4 not in s.get('unitIds',[])]
    elif damage=='trim_body':p['segments'][1]['start']+=.2
    elif damage=='outside_scene':p['segments'][0]['start']=-.5
    elif damage=='speech_unchecked':p['visualOpeningEvidence']['speechChecked']=False
    elif damage=='moving_caption':p['visualOpeningEvidence']['captionSamples'][1]='Changed text'
    else:p['narrative']['units'][0]['text']='A spoken phrase must remain whole.'
    with pytest.raises(ValueError):assert_narrative(p)
