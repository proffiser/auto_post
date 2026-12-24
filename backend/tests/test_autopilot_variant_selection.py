"""Diversity counts actual footage, and the bounded pool covers distinct windows."""
from copy import deepcopy
import pytest

from app.schemas.autopilot import DesignProfile
from app.services.creative_diversity import assess_diversity
from app.services.creative_montage_strategies import plan_genre, finalize_genre_plans
from test_autopilot_montage import scenes, classification, features


def rotated_pair():
    spans = [{'start': i * 5., 'end': (i + 1) * 5.} for i in range(4)]
    first = {'index': 0, 'autopilotVersion': 2, 'variationMode': 'BALANCED',
             'contentType': 'LIFESTYLE_AESTHETIC', 'openingSceneEvidence': {'observed': True},
             'segments': spans}
    second = deepcopy(first)
    second.update(index=1, segments=deepcopy(spans[2:] + spans[:2]))
    return first, second


def test_rotating_identical_footage_is_one_change_beyond_the_opening():
    first, second = rotated_pair()
    assess_diversity([first, second])
    score = second['similarityScores'][0]
    assert score['opening_similarity'] == 0
    assert score['scene_similarity'] == 100
    assert score['creativeDifferences'] == ['scene_sequence']
    assert second['diversityErrors'] and second['diversityStatus'] == 'INVALID'


def test_replacing_footage_and_duration_are_real_additional_changes():
    first, second = rotated_pair()
    second['segments'] = [{'start': 10., 'end': 15.}, {'start': 20., 'end': 30.}]
    assess_diversity([first, second])
    assert {'scene_sequence', 'scene_set', 'duration'} <= set(second['similarityScores'][0]['creativeDifferences'])
    assert not second['diversityErrors'] and not second['similarityWarning']


def test_legacy_rotation_assessment_keeps_its_existing_contract():
    first, second = rotated_pair()
    for plan in (first, second):
        plan.pop('autopilotVersion')
        plan['hookText'] = 'Legacy hook'
        plan['segments'][-1]['role'] = 'PAYOFF'
    assess_diversity([first, second])
    assert 'scene_set' in second['similarityScores'][0]['creativeDifferences']


def test_bounded_visual_pool_uses_other_windows_before_more_rotations():
    f = features(60)
    f.update(hasAudio=False, quietBoundaries=list(range(0, 61, 5)))
    plans = plan_genre(scenes(60, 12), [], 60,
        classification=classification('LIFESTYLE_AESTHETIC', 'NONE', independent=True),
        features=f, count=3, minimum=15, maximum=45, asset_id='source',
        language='ru', platform='instagram', design=DesignProfile().model_dump(by_alias=True),
        speech_checked=True)
    windows = {(p['audioPlan']['sourceStart'], p['duration']) for p in plans}
    assert len(plans) == 9 and len(windows) == 9
    accepted = finalize_genre_plans(plans, requested=3, duration=60, words=[], features=f)
    assert len(accepted) == 3
    assert len({p['segments'][0]['start'] for p in accepted}) == 3
    assert all(not p['diversityErrors'] for p in accepted)


def test_single_safe_window_is_not_inflated_into_three_rotations():
    f = features(20)
    plans = plan_genre(scenes(20, 4), [], 20,
        classification=classification('LIFESTYLE_AESTHETIC', 'MUSIC', independent=True),
        features=f, count=3, minimum=20, maximum=20, asset_id='source',
        language='ru', platform='instagram', design=DesignProfile().model_dump(by_alias=True),
        speech_checked=True)
    accepted = finalize_genre_plans(plans, requested=3, duration=20, words=[], features=f)
    assert len(accepted) == 1 and accepted[0]['actualVariants'] == 1
    assert accepted[0]['creationWarnings']


@pytest.mark.parametrize('proof_valid', [True, False])
def test_confirmed_audio_precedes_uncertain_proposals_without_trusting_stale_proof(proof_valid):
    from app.services.creative_audio_phrases import VERSION, audio_range, BoundaryReview

    f = features(50)
    f.update(quietBoundaries=[0, 16, 32, 48, 50], phraseBoundaries=[0, 16, 32, 48, 50],
             sourceChecksum='fixture-source-checksum')
    plans = plan_genre(scenes(50, 16), [], 50,
        classification=classification('MUSIC_PERFORMANCE', 'MUSIC'), features=f,
        count=3, minimum=15, maximum=30, asset_id='music', language='ru', platform='instagram',
        design=DesignProfile().model_dump(by_alias=True), speech_checked=True)
    assert len(plans) >= 2
    first, later = plans[0], plans[1]
    first.setdefault('creationWarnings', []).append('Audio boundary requires review')
    later['audioPhraseQA'] = {
        'version': VERSION, 'status': 'PASS', 'sourceChecksum': f['sourceChecksum'] if proof_valid else 'old-source',
        'sourceRange': list(audio_range(later)), 'confidence': .96,
        'review': BoundaryReview(start_complete=True, end_complete=True, cut_word=False,
            cut_musical_phrase=False, audible_music=True, confidence=.96,
            explanation='Fixture: verified complete musical phrase').model_dump(),
    }
    selected = finalize_genre_plans([first, later], requested=1, duration=50, words=[], features=f)
    assert selected[0] is (later if proof_valid else first)
    assert 'Audio boundary requires review' in first['creationWarnings']
