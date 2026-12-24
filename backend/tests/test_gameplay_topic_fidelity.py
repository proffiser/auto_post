"""Real-world false positives must never be admitted as penalty videogames."""
from types import SimpleNamespace
from uuid import uuid4
import pytest
from app.db.models import CreativeCandidate
from app.schemas.creative_search import SearchBrief
from app.services.discovery_local_filter import filter_and_rank
from app.services.video_suitability import apply_video_rules
from test_creative_search_gate import result


@pytest.mark.parametrize('category,title,description,accepted',[
    ('17',"2022 FIFA World Cup's first goal",'Real stadium footage of a penalty',False),
    ('24','Why Japan Banned Draws','J League penalty shootouts',False),
    ('22','Stop thinking penalties are luck','Editing shorts and marketing',False),
    ('17','FIFA 26 penalties','',True),
    ('17','FIFA Mobile penalties','',True),
    ('17','EA FC 27 penalties','',True),
    ('24','A penalty simulator','Videogame gameplay',True),
    ('20','Penalty Shoot-Out','',True),
    (None,'Penalty Shoot-Out','',True),
])
def test_non_gaming_metadata_requires_specific_game_evidence(category,title,description,accepted):
    candidate=CreativeCandidate(id=uuid4(),provider='youtube',provider_reference_id='abcdefghijk',
        url='https://www.youtube.com/watch?v=abcdefghijk',title=title,duration_seconds=30,
        metadata_json={'category':category,'description':description})
    rows,rejected=filter_and_rank([(SimpleNamespace(data_json={}),candidate)],
        SearchBrief(topic_description='Penalty simulator',desired_content_types=['GAMEPLAY']))
    assert bool(rows) is accepted
    assert bool(rejected) is not accepted


@pytest.mark.parametrize('media,expected',[
    ('LIVE_ACTION','REJECT'),('UNKNOWN','WARN'),('GAMEPLAY','PASS'),('MIXED','PASS'),
])
def test_observed_media_cannot_be_overridden_by_model_gameplay_label(media,expected):
    observed=result().model_copy(update={'content_type':'GAMEPLAY','media_kind':media})
    checked=apply_video_rules(observed,SearchBrief(desired_content_types=['GAMEPLAY']),
        overlays=[],measurements=[],has_audio=True)
    assert checked.decision==expected


def test_live_sport_remains_available_to_sports_flows():
    observed=result().model_copy(update={'content_type':'SPORTS_ACTION','media_kind':'LIVE_ACTION'})
    checked=apply_video_rules(observed,SearchBrief(desired_content_types=['SPORTS_ACTION']),
        overlays=[],measurements=[],has_audio=True)
    assert checked.decision=='PASS'


def test_keyword_match_cannot_compensate_for_wrong_observed_format():
    observed=result().model_copy(update={'content_type':'GAMEPLAY','media_kind':'GAMEPLAY','format_match_score':20})
    checked=apply_video_rules(observed,SearchBrief(desired_content_types=['GAMEPLAY']),
        overlays=[],measurements=[],has_audio=True)
    assert checked.decision=='REJECT'
