from copy import deepcopy
import pytest
from app.services.creative_diversity import (speech_units,scene_catalog,build_diverse_plans,
    assert_narrative,assert_renderable,validate_narrative,NARRATIVE_VERSION)


def narrative_fixture():
    catalog=scene_catalog([],[],32)
    for s in catalog:
        s.update(classificationSource='ai',confidence=.98,scene_type='REACTION' if s['scene_id']==5 else 'ACTION',
            reaction_score=.99 if s['scene_id']==5 else 0,hook_score=.8,motion_score=.5)
    units=[{'id':i+1,'start':i*4.,'end':(i+1)*4.,'text':text,'sceneIds':[i+1]} for i,text in enumerate([
        'Protesters stop a truck with a bear.','They read the demands.','The driver is told to open the truck.',
        'The driver opens it and a rescuer approaches.','The bear knocks the rescuer down.',
        'The player drives away.','Subscribe to the channel.','Unrelated recap.'])]
    story=dict(version=NARRATIVE_VERSION,units=units,story='The released bear knocks down its rescuer',
        setup_unit_ids=[1],action_unit_ids=[3,4],outcome_unit_ids=[5],essential_unit_ids=[1,3,4,5],
        optional_unit_ids=[2,6],dependencies=[{'unit_id':4,'requires':[1,3]},{'unit_id':5,'requires':[4]}])
    return catalog,story


def test_five_edits_preserve_the_whole_causal_chain_before_optimizing_diversity():
    catalog,story=narrative_fixture()
    plans=build_diverse_plans(catalog,[],32,count=5,minimum=15,maximum=30,asset_id='source',semantic=True,narrative=story)
    assert len(plans)==5
    assert len({p['segments'][0]['start'] for p in plans})>=4
    assert len({round(p['duration'],1) for p in plans})>=3
    for p in plans:
        assert_narrative(p);assert_renderable(p,plans)
        assert {1,3,4,5}<=set(p['selectedUnitIds'])
        assert 7 not in p['selectedUnitIds'] and 8 not in p['selectedUnitIds']
        body=[s for s in p['segments'] if not s.get('teaser')]
        assert all(a['end']<=b['start'] for a,b in zip(body,body[1:]))
        if p['segments'][0].get('teaser'):assert p['segments'][0]['originalAudioVolume']==0
        if p['strategy']=='RESULT_FIRST':assert p['segments'][0]['sceneId']==5


@pytest.mark.parametrize('damage',['cut_sentence','drop_setup','drop_real_outcome','shuffle','unmute_teaser'])
def test_context_damage_blocks_a_plan_even_if_it_is_technically_diverse(damage):
    catalog,story=narrative_fixture()
    plan=build_diverse_plans(catalog,[],32,count=5,minimum=15,maximum=30,asset_id='source',narrative=story)[4 if damage=='shuffle' else 0]
    if damage=='cut_sentence':plan['segments'][1]['start']+=.5
    elif damage=='drop_setup':plan['segments']=[s for s in plan['segments'] if 1 not in s.get('unitIds',[])]
    elif damage=='drop_real_outcome':plan['segments']=[s for s in plan['segments'] if 5 not in s.get('unitIds',[])]
    elif damage=='shuffle':plan['segments']=[plan['segments'][0],*reversed(plan['segments'][1:])]
    else:plan['segments'][0]['originalAudioVolume']=1
    with pytest.raises(ValueError):assert_narrative(plan)


def test_optional_pronoun_cannot_lose_its_antecedent():
    _,story=narrative_fixture()
    story['dependencies'].append({'unit_id':6,'requires':[2]})
    validate_narrative(story)
    broken=deepcopy(story);broken['essential_unit_ids'].append(6)
    broken['optional_unit_ids'].remove(6)
    validate_narrative(broken)
    assert 2 in broken['essential_unit_ids']  # promoting a dependent also preserves its explanation
    broken['dependencies'].append({'unit_id':2,'requires':[6]})
    with pytest.raises(ValueError,match='контекст'):validate_narrative(broken)


def test_cut_points_follow_sentences_even_when_a_visual_cut_splits_a_word():
    words=[{'word':w,'start':a,'end':b} for w,a,b in [
        ('He',0,.2),('opened',.2,2.2),('it.',2.2,3.),('The',3.5,3.9),('bear',3.9,4.4),('escaped.',4.4,5.)]]
    units=speech_units(words,[{'scene_id':1,'start':0,'end':2},{'scene_id':2,'start':2,'end':6}],6)
    assert len(units)==2 and units[0]['end']>3 and units[1]['start']<3.5
    assert units[0]['sceneIds']==[1,2]
    for u in units:
        assert all(not w['start']<at<w['end'] for w in words for at in (u['start'],u['end']))


def test_duration_limit_never_removes_required_explanation():
    catalog,story=narrative_fixture()
    with pytest.raises(ValueError,match='Сюжет не помещается'):
        build_diverse_plans(catalog,[],32,count=5,minimum=10,maximum=15,asset_id='source',narrative=story)


def test_baked_captions_are_not_overlaid_with_another_copy_of_the_same_narration():
    catalog,story=narrative_fixture()
    # Separate reaction and payoff utterances permit distinct audible openings.
    catalog[3].update(scene_type='REACTION',reaction_score=.98)
    plans=build_diverse_plans(catalog,[],32,count=5,minimum=15,maximum=30,asset_id='source',
        narrative=story,source_has_captions=True)
    assert all(not p['subtitles'] for p in plans)


@pytest.mark.parametrize('baked',[True,False])
def test_spoken_openings_keep_each_caption_with_its_complete_original_phrase(baked):
    catalog,story=narrative_fixture()
    catalog[3].update(scene_type='REACTION',reaction_score=.98)
    words=[{'word':u['text'],'start':u['start']+.05,'end':u['end']-.05} for u in story['units']]
    plans=build_diverse_plans(catalog,words,32,count=5,minimum=15,maximum=30,asset_id='source',
        narrative=story,source_has_captions=baked)
    for plan in plans:
        assert_narrative(plan);assert_renderable(plan,plans)
        opening=plan['segments'][0]
        if not opening.get('teaser'):continue
        assert opening['originalAudioVolume']==1
        unit=next(u for u in story['units'] if u['id']==opening['unitIds'][0])
        assert (opening['start'],opening['end'])==(unit['start'],unit['end'])
        assert plan['subtitleSegments'][0]['start']==0
        assert plan['subtitleSegments'][0]['text']==unit['text']
        for damage in ['muted','cut_word']:
            broken=deepcopy(plan)
            if damage=='muted':broken['segments'][0]['originalAudioVolume']=0
            else:broken['segments'][0]['start']+=.2
            with pytest.raises(ValueError):assert_narrative(broken)


def test_spoken_openings_do_not_fall_back_to_moving_silent_captions():
    catalog,story=narrative_fixture()  # only one reaction/payoff utterance
    with pytest.raises(ValueError,match='целых фраз'):
        build_diverse_plans(catalog,[],32,count=5,minimum=15,maximum=30,asset_id='source',
            narrative=story,source_has_captions=True)


def test_spoken_ab_preserves_body_and_duration_without_muting_the_hook():
    catalog,story=narrative_fixture()
    catalog[3].update(scene_type='REACTION',reaction_score=.98)
    plans=build_diverse_plans(catalog,[],32,count=5,minimum=15,maximum=30,asset_id='source',
        narrative=story,source_has_captions=True,mode='AB_TEST')
    assert len({tuple((s['start'],s['end']) for s in p['segments'][1:]) for p in plans})==1
    assert len({p['duration'] for p in plans})==1
    assert all(p['segments'][0]['originalAudioVolume']==1 for p in plans)


def test_chronological_spoken_hook_is_not_repeated_at_the_start_of_the_body():
    catalog,story=narrative_fixture()
    catalog[3].update(scene_type='REACTION',reaction_score=.98)
    story.update(setup_unit_ids=[2],essential_unit_ids=[2,3,4,5],optional_unit_ids=[1,6])
    story['units'][1]['text']='Protesters stop the truck.'
    story['dependencies']=[{'unit_id':4,'requires':[2,3]},{'unit_id':5,'requires':[4]}]
    plans=build_diverse_plans(catalog,[],32,count=5,minimum=15,maximum=30,asset_id='source',
        narrative=story,source_has_captions=True,banner_available=True)
    fast=next(p for p in plans if p['strategy']=='FAST_CUT')
    assert not fast['segments'][0].get('teaser') and fast['teaserDuration']==0
    assert fast['segments'][0]['end']<=fast['segments'][1]['start']
    assert len([uid for s in fast['segments'] for uid in s['unitIds']])==len(fast['selectedUnitIds'])
    assert_renderable(fast,plans)


def test_pronoun_dependencies_are_retained_even_when_the_model_omits_them():
    catalog,story=narrative_fixture()
    story['units'][5]['text']='Вместо этого она уехала.'
    story['dependencies']=[]
    story['action_unit_ids']=[3];story['essential_unit_ids']=[1,3,5];story['optional_unit_ids']=[2,4,6]
    plans=build_diverse_plans(catalog,[],32,count=5,minimum=15,maximum=30,asset_id='source',narrative=story)
    assert {'unit_id':6,'requires':[4,5]} in story['dependencies']
    assert all(6 not in p['selectedUnitIds'] or 4 in p['selectedUnitIds'] for p in plans)


def test_narrative_ab_test_preserves_body_timing_and_banner_configuration():
    catalog,story=narrative_fixture()
    plans=build_diverse_plans(catalog,[],32,count=5,minimum=15,maximum=30,asset_id='source',
        narrative=story,mode='AB_TEST',banner_available=True)
    assert len({tuple((s['start'],s['end']) for s in p['segments'][1:]) for p in plans})==1
    assert len({p['duration'] for p in plans})==1
    assert len({(p['bannerMode'],p['bannerStart']) for p in plans})==1
    for p in plans:assert_renderable(p,plans)


@pytest.mark.real_ffmpeg
async def test_silent_teaser_does_not_cut_or_mute_the_body_audio(tmp_path):
    import re,subprocess
    from pathlib import Path
    from app.services import ffmpeg as ff,composer
    from app.services.composer import Fragment
    source=tmp_path/'tone.mp4'
    subprocess.run([ff.ffmpeg_bin(),'-f','lavfi','-i','color=c=blue:s=160x284:r=15:d=3',
        '-f','lavfi','-i','sine=frequency=440:duration=3','-c:v','libx264','-preset','ultrafast',
        '-c:a','aac','-shortest','-y',str(source)],check=True,capture_output=True,timeout=30)
    volumes=[]
    with ff.encoding_profile(preview=True):
        for index,volume in enumerate((0,1)):
            directory=tmp_path/str(index);directory.mkdir()
            fragment=Fragment(index=index,source_start=.1,source_end=1.5,path=Path(),dissolve_before=False)
            await composer._cut_fragments(source,[fragment],directory,has_audio=True,audio_volume=volume)
            report=await ff.run([ff.ffmpeg_bin(),'-v','info','-i',str(fragment.path),'-af','volumedetect','-vn','-f','null','-'],timeout=30)
            volumes.append(float(re.search(r'max_volume: (-?[\d.]+)',report).group(1)))
    assert volumes[0]<-80 and volumes[1]>-30
