"""Actual audio evidence, bounded provider calls and source-bound proof identity."""
import base64,hashlib,json
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import AsyncMock
import httpx
import pytest
from app.services import creative_audio_phrases as phrases,creative_search
from app.services.creative_understanding import SemanticAnalysisError


@pytest.fixture(autouse=True)
def configured_audio_provider(monkeypatch):
    monkeypatch.setattr(phrases.settings,'creative_text_api_key','fixture-not-a-secret')


def review(**changes):
    return phrases.BoundaryReview(start_complete=True,end_complete=True,cut_word=False,
        cut_musical_phrase=False,audible_music=True,confidence=.96,explanation='Heard complete musical phrase',**changes)


def proposal(start=0,role='MUSIC',kind='MUSIC_PERFORMANCE'):
    return {'duration':20.,'contentType':kind,'audioPlan':{'mode':'SOURCE_BED','sourceStart':start,'role':role,'enabled':True},
        'classification':{'speech_essential':False}}


@pytest.fixture
def source(tmp_path,monkeypatch):
    path=tmp_path/'source.wav';path.write_bytes(b'actual fixture fingerprint')
    # Keep Windows fixture paths below MAX_PATH; the production cache root is
    # /data/storage. Hash the entire key so different owners/assets stay apart.
    monkeypatch.setattr(phrases,'storage',SimpleNamespace(path=lambda key:tmp_path/'cache'/hashlib.sha256(key.encode()).hexdigest()))
    monkeypatch.setattr(phrases,'audio_bytes',AsyncMock(return_value=b'RIFF'+b'0'*80))
    return path


def provider(monkeypatch,responses):
    calls=[];client=httpx.AsyncClient
    async def transport(request):
        calls.append(json.loads(request.content));value=responses[min(len(calls)-1,len(responses)-1)]
        if isinstance(value,int):return httpx.Response(value,json={'error':{'message':'provider-private-detail'}})
        text=value if isinstance(value,str) else json.dumps(value)
        return httpx.Response(200,json={'choices':[{'finish_reason':'stop','message':{'content':text}}]})
    monkeypatch.setattr(phrases.httpx,'AsyncClient',lambda **kw:client(transport=httpx.MockTransport(transport),**kw))
    claims=AsyncMock();monkeypatch.setattr(creative_search,'claim_ai_call',claims)
    return calls,claims


async def test_two_music_candidates_require_actual_complete_phrases_and_current_source_identity(source,monkeypatch):
    good=review();bad=review().model_copy(update={'end_complete':False,'cut_musical_phrase':True})
    heard=AsyncMock(side_effect=[good,bad]);monkeypatch.setattr(phrases,'request_review',heard)
    plans=[proposal(),proposal(5)]
    accepted,checks=await phrases.verify_music_plans(source,plans,30,owner=uuid4(),flow_id=uuid4(),asset_id=uuid4())
    assert accepted==[plans[0]] and [v['status'] for v in checks]==['PASS','REJECT']
    checksum=hashlib.sha256(source.read_bytes()).hexdigest()
    assert phrases.proof_matches(plans[0],checksum)
    changed=deepcopy(plans[0]);changed['audioPlan']['sourceStart']=1
    assert not phrases.proof_matches(changed,checksum) and not phrases.proof_matches(plans[0],'different file')
    assert not phrases.proof_matches(plans[1],checksum)
    invalid=deepcopy(plans[0]);invalid['audioPhraseQA']['review']['cut_word']=True
    assert not phrases.proof_matches(invalid,checksum)


async def test_uncertainty_produces_a_reviewable_preview_without_automatic_audio_clearance(source,monkeypatch):
    monkeypatch.setattr(phrases,'request_review',AsyncMock(return_value=review().model_copy(update={'confidence':.8})))
    accepted,checks=await phrases.verify_music_plans(source,[proposal()],30,owner=uuid4(),flow_id=None,asset_id=uuid4())
    assert len(accepted)==1 and checks[0]['status']=='WARN'
    assert accepted[0]['creationWarnings']
    assert not phrases.proof_matches(accepted[0],hashlib.sha256(source.read_bytes()).hexdigest())


async def test_actual_music_is_checked_even_when_visual_classifier_guessed_ambience(source,monkeypatch):
    heard=AsyncMock(return_value=review());monkeypatch.setattr(phrases,'request_review',heard)
    plans=[proposal(role='AMBIENCE',kind='LIFESTYLE_AESTHETIC')]
    accepted,_=await phrases.verify_music_plans(source,plans,30,owner=uuid4(),flow_id=None,asset_id=uuid4())
    assert accepted and heard.await_count==1 and accepted[0]['audioPlan']['role']=='MUSIC'


async def test_no_music_cannot_confirm_a_music_performance(source,monkeypatch):
    monkeypatch.setattr(phrases,'request_review',AsyncMock(return_value=review().model_copy(update={'audible_music':False})))
    accepted,_=await phrases.verify_music_plans(source,[proposal()],30,owner=uuid4(),flow_id=None,asset_id=uuid4())
    assert not accepted


@pytest.mark.parametrize('muted,source_audible',[(True,True),(False,False)])
async def test_muted_or_measured_silent_sources_do_not_spend_audio_requests(source,monkeypatch,muted,source_audible):
    heard=AsyncMock();monkeypatch.setattr(phrases,'request_review',heard)
    plan=proposal(kind='LIFESTYLE_AESTHETIC')
    if muted:plan['flowAudio']={'voiceoverEnabled':True,'originalVolume':0}
    accepted,checks=await phrases.verify_music_plans(source,[plan],30,owner=uuid4(),flow_id=None,asset_id=uuid4(),audible=source_audible)
    assert accepted==[plan] and not checks and heard.await_count==0


async def test_tiny_after_context_is_omitted_and_cached_review_does_not_rebuy_the_same_audio(source,monkeypatch):
    heard=AsyncMock(return_value=review());monkeypatch.setattr(phrases,'request_review',heard)
    owner,asset=uuid4(),uuid4();checksum=hashlib.sha256(source.read_bytes()).hexdigest()
    for _ in range(2):
        result=await phrases.review_window(source,5,24.99,25,owner=owner,flow_id=None,asset_id=asset,checksum=checksum)
        assert result.end_complete
    assert heard.await_count==1
    content=heard.call_args.args[0]
    assert [v['text'] for v in content if v['type']=='text']==['SELECTED ACTUAL AUDIO','IMMEDIATELY BEFORE SELECTION']
    assert all(base64.b64decode(v['input_audio']['data']).startswith(b'RIFF') for v in content if v['type']=='input_audio')


@pytest.mark.parametrize('status',[401,403,429,503])
async def test_provider_failure_never_gets_a_json_repair_retry_or_leaks_its_body(monkeypatch,status):
    calls,claims=provider(monkeypatch,[status])
    with pytest.raises(SemanticAnalysisError) as caught:await phrases.request_review([],owner=uuid4(),flow_id=None)
    assert len(calls)==claims.await_count==1
    assert 'provider-private-detail' not in str(caught.value)


async def test_invalid_json_repair_is_bounded_and_never_echoes_the_invalid_reply(monkeypatch):
    calls,claims=provider(monkeypatch,['{"untrusted":"DO_NOT_ECHO_THIS"}',review().model_dump()])
    actual=await phrases.request_review([],owner=uuid4(),flow_id=uuid4())
    assert actual.start_complete and len(calls)==claims.await_count==2
    assert 'DO_NOT_ECHO_THIS' not in json.dumps(calls[1]) and 'Repair the response' in calls[1]['messages'][0]['content']
    assert calls[0]['store'] is False and calls[0]['modalities']==['text']


async def test_failed_schema_repair_keeps_only_controlled_field_names(monkeypatch):
    value={**review().model_dump(),'confidence':'private-reply-value','private-reply-key':'must-not-echo'}
    calls,claims=provider(monkeypatch,[value,value])
    with pytest.raises(SemanticAnalysisError) as caught:await phrases.request_review([],owner=uuid4(),flow_id=None)
    assert len(calls)==claims.await_count==2
    diagnostic=caught.value.validation_failure
    assert diagnostic=={'kind':'SCHEMA','fields':['<unexpected-field>','confidence']}
    serialized=json.dumps([diagnostic,calls[1]])
    assert 'private-reply' not in serialized and 'must-not-echo' not in serialized


@pytest.mark.parametrize('safe_exists',[True,False])
async def test_generation_filters_audio_before_counting_variants_and_retains_failure_diagnostics(source,monkeypatch,safe_exists):
    from app.services import creative_autopilot as pipeline
    from app.services.creative_montage_strategies import MontagePlanningError
    from app.schemas.autopilot import DesignProfile
    from test_autopilot_montage import scenes,classification,features
    observed=classification(role='AMBIENCE')
    monkeypatch.setattr(pipeline,'analyze_audio',AsyncMock(return_value=features(40)))
    monkeypatch.setattr(pipeline,'classify',AsyncMock(return_value=observed))
    plans=[proposal(0,role='AMBIENCE',kind='LIFESTYLE_AESTHETIC'),proposal(5,role='AMBIENCE',kind='LIFESTYLE_AESTHETIC')]
    monkeypatch.setattr(pipeline,'plan_genre',lambda *args,**kwargs:plans)
    bad=review().model_copy(update={'end_complete':False,'cut_musical_phrase':True})
    monkeypatch.setattr(phrases,'request_review',AsyncMock(side_effect=[review() if safe_exists else bad,bad]))
    finalized=[]
    def finish(current,**kwargs):
        assert all(p['audioPhraseQA']['status']=='PASS' for p in current)
        finalized.extend(current);return current
    monkeypatch.setattr(pipeline,'finalize_genre_plans',finish)
    monkeypatch.setattr(pipeline,'apply_design',lambda *args:None)
    from app.services import autopilot_preferences
    async def unchanged(current,*args,**kwargs):return current
    monkeypatch.setattr(autopilot_preferences,'prefer_plans',unchanged)
    catalog=scenes(40);catalog[0]['semanticAnalysis']={'source':'observed'}
    payload={'count':3,'minSeconds':15,'maxSeconds':30,'autopilot':{'design':DesignProfile().model_dump(by_alias=True)}}
    if safe_exists:
        accepted,result=await pipeline.generate(source,catalog,[],40,uuid4(),uuid4(),payload,
            speech_checked=True,has_audio=True,step=AsyncMock())
        assert len(accepted)==len(finalized)==result['actualVariants']==1
        assert result['requestedVariants']==3 and len(result['audioPhraseChecks'])==2
    else:
        with pytest.raises(MontagePlanningError) as caught:
            await pipeline.generate(source,catalog,[],40,uuid4(),uuid4(),payload,
                speech_checked=True,has_audio=True,step=AsyncMock())
        assert not finalized and caught.value.montage_diagnostics['candidateCount']==2
        assert caught.value.montage_diagnostics['reason']=='TIMELINE_REJECTED'
