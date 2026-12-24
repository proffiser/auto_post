"""Long sources use observed complete episodes with their original continuous audio clock."""
import pytest
from app.schemas.autopilot import DesignProfile
from app.services.creative_montage_strategies import plan_genre,finalize_genre_plans
from app.services.creative_timeline import validate_timeline
from test_autopilot_montage import scenes,features,classification


@pytest.mark.parametrize('kind',['REACTION_GAMEPLAY','SATISFYING_LOOP'])
def test_long_source_retains_three_observed_complete_episodes_without_repeat_or_audio_reset(kind):
    catalog=scenes(90,9)
    c=classification(kind,'AMBIENCE')
    c.important_scene_ids=list(range(1,10));c.episode_groups=[[1,2],[4,5],[7,8]]
    for i in (1,4,7):
        catalog[i].update(scene_type='PAYOFF',payoff_score=.95)
    f=features(90)
    plans=plan_genre(catalog,[],90,classification=c,features=f,count=3,minimum=15,maximum=30,
        asset_id='actual-source',language='auto',platform='instagram',speech_checked=True,
        design=DesignProfile().model_dump(by_alias=True))
    plans=finalize_genre_plans(plans,requested=3,duration=90,words=[],features=f)
    assert len(plans)==3
    assert {p['segments'][0]['start'] for p in plans}=={0,30,60}
    for p in plans:
        assert p['duration']==20 and p['segments'][-1]['role']=='PAYOFF'
        assert p['audioPlan']['sourceStart']==p['segments'][0]['start']
        assert all(a['end']==b['start'] for a,b in zip(p['segments'],p['segments'][1:]))
        assert validate_timeline(p,90,[],f)['status']=='PASS'


@pytest.mark.parametrize('group',[[],[999],[1,2,3,4,5,6,7,8,9]])
def test_long_gameplay_without_a_verified_short_complete_episode_is_not_arbitrarily_cut(group):
    c=classification('REACTION_GAMEPLAY','AMBIENCE');c.episode_groups=[group] if group else []
    with pytest.raises(ValueError,match='Недостаточно материала'):
        plan_genre(scenes(90,9),[],90,classification=c,features=features(90),count=3,minimum=15,maximum=30,
            asset_id='actual-source',language='auto',platform='instagram',speech_checked=True,
            design=DesignProfile().model_dump(by_alias=True))


def test_episode_selection_never_cuts_a_spoken_word():
    c=classification('REACTION_GAMEPLAY','DIALOGUE');c.episode_groups=[[4,5]]
    words=[{'word':'unfinished','start':29.5,'end':30.5}]
    with pytest.raises(ValueError,match='Недостаточно материала'):
        plan_genre(scenes(90,9),words,90,classification=c,features=features(90),count=1,minimum=15,maximum=30,
            asset_id='actual-source',language='auto',platform='instagram',speech_checked=True,
            design=DesignProfile().model_dump(by_alias=True))
