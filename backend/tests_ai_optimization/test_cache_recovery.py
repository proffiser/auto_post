"""Recovery is offline, genre aware and cannot escape its operation spend policy."""
import uuid
import pytest
from app.services.ai_policy import scoped_context,AIContext,AIControlError,credentials
from app.services import ai_gateway
from app.services.creative_content_type import ContentClassification
from app.services.cached_montage_planners import recover_plan,genre_with_fallback
from app.services.creative_timeline import validate_timeline
from app.schemas.autopilot import CacheRecoveryRequest


def evidence(kind='REACTION_GAMEPLAY',speech=False):
    scenes=[{'scene_id':i+1,'start':i*4.,'end':(i+1)*4.,'scene_type':'ACTION' if i<2 else 'REACTION',
        'classificationSource':'ai','confidence':.9,'summary':'Футбольный эпизод: удар и реакция',
        'score':.8,'payoff_score':.7 if i>=2 else 0,'reaction_score':.8 if i>=2 else 0} for i in range(10)]
    c=ContentClassification(content_type=kind,confidence=.95,audio_role='MUSIC_WITH_VOCALS',audio_role_confidence=.95,
        speech_essential=speech,independent_scenes=False,important_scene_ids=[1,2,3],warnings=[],explanation='Observed source',episode_groups=[])
    return scenes,c,{'complete':False,'hasAudio':True,'phraseBoundaries':[0,40]}


def test_cached_sports_with_no_episode_groups_produces_one_continuous_preview_plan():
    scenes,c,f=evidence()
    plan,proof=recover_plan(scenes,c,f,[],40,asset_id=uuid.uuid4(),minimum=15,maximum=30)
    assert plan['contentType']=='SPORTS_ACTION'
    assert plan['editingStrategy']=='SPORTS_ACTION'
    assert len(plan['segments'])==1 and 15<=plan['duration']<=30
    assert proof['geometry']=='PASSED'
    assert not plan['hookText'] and not plan['recapText'] and not plan['subtitles']
    assert plan['audioPlan']['mode']=='SOURCE_BED'
    assert not validate_timeline(plan,40,[],f)['errors']
    assert plan['creationWarnings']  # Preview is not an invented creative/audio QA PASS.


@pytest.mark.parametrize('strategy',['EVENT_WINDOW','VISUAL_FLOW','FIXED_WINDOW'])
def test_each_local_fallback_works_without_speech_or_episode_groups(strategy):
    scenes,c,f=evidence('LIFESTYLE_AESTHETIC')
    plan,_=recover_plan(scenes,c,f,[],40,asset_id=uuid.uuid4(),minimum=15,maximum=25,strategy=strategy)
    assert plan['editingStrategy']==strategy
    assert len(plan['segments'])==1


@pytest.mark.parametrize('kind',['NARRATIVE','TALKING_HEAD','PODCAST','MUSIC_PERFORMANCE'])
def test_fallback_does_not_remove_phrase_requirements_for_speech_or_performance(kind):
    scenes,c,f=evidence(kind)
    with pytest.raises(ValueError) as caught:recover_plan(scenes,c,f,[],40,asset_id=uuid.uuid4(),minimum=15,maximum=30)
    assert len(caught.value.recovery_attempts)==4


def test_unknown_gameplay_is_not_mislabeled_as_real_sport():
    scenes,c,f=evidence()
    for s in scenes:s['summary']='Game HUD, player moving'
    p,_=recover_plan(scenes,c,f,[],40,asset_id=uuid.uuid4(),minimum=15,maximum=30)
    assert p['contentType']=='REACTION_GAMEPLAY'
    assert p['editingStrategy']=='EVENT_WINDOW'


@pytest.mark.parametrize('kind',['LIFESTYLE_AESTHETIC','MUSIC_PERFORMANCE'])
def test_existing_content_specific_plan_is_reused_before_generic_fallback(kind):
    scenes,c,f=evidence(kind)
    scenes=scenes[:5];f.update(complete=True,phraseBoundaries=[0,20])
    p,proof=recover_plan(scenes,c,f,[],20,asset_id=uuid.uuid4(),minimum=15,maximum=30)
    assert p['contentType']==kind
    assert p['editingStrategy'] in {'VISUAL_FLOW','MUSIC_SYNC'}
    assert proof['attempts'][0]=={'strategy':kind,'status':'PLAN_CREATED'}


@pytest.mark.asyncio
async def test_no_paid_policy_blocks_gateway_before_db_credentials_or_transport(monkeypatch):
    async def forbidden(*args,**kwargs):raise AssertionError('Should block before reserve/HTTP')
    monkeypatch.setattr(ai_gateway,'reserve',forbidden)
    with scoped_context(allow_paid_ai_calls=False):
        with scoped_context(allow_paid_ai_calls=True):
            with pytest.raises(AIControlError) as caught:
                await ai_gateway.request('creative_content_type',{},context=AIContext(allow_paid_ai_calls=True))
            assert caught.value.code=='PAID_AI_CALL_BLOCKED_BY_OPERATION_POLICY'
        with pytest.raises(AIControlError) as caught:credentials()
        assert caught.value.code=='PAID_AI_CALL_BLOCKED_BY_OPERATION_POLICY'


@pytest.mark.parametrize('change',[{'allow_paid_ai_calls':True},{'initial_preview_count':5},{'reuse_existing_analysis':False}])
def test_client_cannot_weaken_recovery_policy(change):
    with pytest.raises(ValueError):CacheRecoveryRequest(**change)


@pytest.mark.parametrize('bad',[float('nan'),float('inf'),-.1])
def test_local_validator_rejects_nonfinite_or_negative_source_timestamps(bad):
    assert validate_timeline({'segments':[{'start':bad,'end':20}],'duration':20},40)['errors']


def test_overlap_and_hook_duplication_remain_blocked():
    report=validate_timeline({'segments':[{'start':10,'end':13},{'start':0,'end':20}],'duration':23},40)
    assert report['errors']


@pytest.mark.asyncio
async def test_cached_preview_license_never_refreshes_provider_and_rejects_revoked_proof(monkeypatch):
    from types import SimpleNamespace
    from app.services.autopilot_source_rights import require_license
    from app.services.creative_mining_provider import YouTubeProvider
    from app.core.errors import Invalid
    async def forbidden(*args,**kwargs):raise AssertionError('No provider refresh during recovery')
    monkeypatch.setattr(YouTubeProvider,'get_details',forbidden)
    candidate=SimpleNamespace(provider='youtube',provider_reference_id='abcdef12345',metadata_json={
        'rightsStatus':'CREATIVE_COMMONS_VERIFIED','providerLicense':'creativeCommon',
        'openLicenseProof':{'videoId':'abcdef12345','license':'creativeCommon','verifiedAt':'2026-01-01T00:00:00+00:00'}})
    with scoped_context(allow_paid_ai_calls=False,cache_only_recovery=True):
        await require_license(None,candidate)
        candidate.metadata_json['rightsStatus']='BLOCKED'
        with pytest.raises(Invalid):await require_license(None,candidate)
