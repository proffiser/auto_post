from copy import deepcopy
from types import SimpleNamespace
import pytest
from app.schemas.autopilot import DesignProfile
from app.services.creative_content_type import ContentClassification
from app.services.cached_montage_planners import sports_classification
from app.services.penalty_episode_planner import build,camera_shots,control_text,plan,safe_word_edges
from app.services.creative_montage_strategies import finalize_genre_plans


def classification():
    return ContentClassification(content_type='REACTION_GAMEPLAY',confidence=.95,audio_role='DIALOGUE',
        audio_role_confidence=.95,speech_essential=True,independent_scenes=False,
        explanation='Football gameplay simulator with commentary',important_scene_ids=[1],warnings=[],episode_groups=[])


def test_gameplay_is_not_relabelled_from_football_scene_summaries():
    scenes=[{'classificationSource':'ai','summary':'Football goalkeeper saves the penalty'}]
    c=classification()
    assert sports_classification(c,scenes).content_type.value=='REACTION_GAMEPLAY'
    unknown=c.model_copy(update={'explanation':'Observed football'})
    gate={'video_analyzed':True,'sampling_complete':True,'content_type':'GAMEPLAY','media_kind':'GAMEPLAY'}
    assert sports_classification(unknown,scenes,source_gate=gate).content_type.value=='REACTION_GAMEPLAY'
    gate.update(content_type='SPORTS_ACTION',media_kind='LIVE_ACTION')
    assert sports_classification(unknown,scenes,source_gate=gate).content_type.value=='SPORTS_ACTION'
    assert sports_classification(unknown,scenes).content_type.value=='SPORTS_ACTION'


@pytest.mark.parametrize('text',['MOVE KEEPER','© GOALKEEPER DIVE','SHOOT — AIM','moveKeeper'])
def test_local_control_ocr(text):
    assert control_text([{'text':text}])


def test_scoreboard_or_ads_alone_do_not_prove_a_kick():
    assert not control_text([{'text':'Real Madrid 3 — 2 Barcelona Adidas'}])


def test_camera_shots_use_native_bounds_not_analysis_slices():
    assert camera_shots([{'start':0,'end':4,'shotStart':0,'shotEnd':10},
        {'start':4,'end':8,'shotStart':0,'shotEnd':10},{'start':10,'end':14,'shotStart':10,'shotEnd':20}],20)==[(0,0,10),(1,10,20)]


def fixture():
    catalog=[]
    for i in range(8):
        for j in range(3):catalog.append({'scene_id':i*3+j+1,'start':i*10+j*10/3,'end':i*10+(j+1)*10/3,
            'shotStart':i*10,'shotEnd':(i+1)*10,'classificationSource':'ai','summary':'Gameplay penalty','confidence':.95})
    episodes=[{'shotIndex':i,'start':i*10,'end':(i+1)*10,'controlsSeenAt':i*10+5} for i in range(8)]
    features={'complete':True,'hasAudio':True,'rms':[.1]*1600,'hop':.05}
    opts=dict(count=3,minimum=15,maximum=30,asset_id='asset',language='es',platform='instagram',
        design=DesignProfile().model_dump(by_alias=True))
    return catalog,episodes,features,opts


def test_three_distinct_consecutive_groups_keep_outcomes_and_continuous_kicks():
    catalog,episodes,features,opts=fixture()
    # Speech crosses artificial analysis-window edges, which must not be cuts.
    words=[{'word':'commentary','start':6.4,'end':6.9}]
    proposals=build(episodes,catalog,words,80,classification(),features,**opts)
    plans=finalize_genre_plans(proposals,requested=3,duration=80,words=words,features=features,minimum=15,maximum=30)
    assert len(plans)==3
    assert len({p['segments'][0]['start'] for p in plans})==3
    assert len({p['duration'] for p in plans})>=2
    for p in plans:
        assert p['timelineQA']['errors']==[] and len(p['segments'])==3
        assert p['language']=='es' and p['contentType']=='REACTION_GAMEPLAY'
        assert not p['hookText'] and p['creationWarnings']
        ids=[e['shotIndex'] for e in p['penaltyEpisodes']]
        assert ids==list(range(ids[0],ids[0]+3))
        for segment,episode in zip(p['segments'],p['penaltyEpisodes']):
            assert segment['start']==episode['start']<episode['controlsSeenAt']<segment['end']==episode['end']
            assert abs(segment['end']-episode['shotEnd'])<.2
            assert episode['shotStart']<=segment['start']<segment['end']<=episode['shotEnd']


def test_missing_episode_does_not_invent_an_uninterrupted_series():
    catalog,episodes,features,opts=fixture()
    episodes=[e for e in episodes if e['shotIndex'] in {0,2,4,6}]
    assert build(episodes,catalog,[],80,classification(),features,**opts)==[]


def test_word_edges_move_inside_real_camera_shot():
    a,b=safe_word_edges(4.5,9.92,.12,9.92,[{'start':4.3,'end':4.7},{'start':9.8,'end':10}])
    assert a<=4.325 and b<=9.825


def test_overlapping_asr_words_do_not_leave_an_edge_inside_another_word():
    words=[{'start':4.1,'end':4.6},{'start':4.4,'end':4.9},{'start':4.8,'end':5.2}]
    a,b=safe_word_edges(4.5,9.92,.12,9.92,words)
    assert all(not w['start']+.025<a<w['end']-.025 for w in words)


async def test_other_topic_does_not_trigger_extra_ocr(monkeypatch):
    from app.services import penalty_episode_planner as p
    async def forbidden(*args,**kwargs):raise AssertionError('No local episode scan outside penalty topic')
    monkeypatch.setattr(p,'episodes',forbidden)
    context={'sourceGate':{'content_type':'GAMEPLAY','media_kind':'GAMEPLAY','sampling_complete':True},
        'contentStrategy':{'topicDescription':'A driving simulator'}}
    assert await plan('source',[],[],60,classification(),{},context,owner='owner') is None
