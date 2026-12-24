"""A false copyright reading needs pixel evidence; actual foreign marks remain blocked."""
import io
from uuid import uuid4
from unittest.mock import AsyncMock
from PIL import Image
import pytest
from app.schemas.creative_search import SearchBrief
from app.services.video_suitability import FrameObservation,FrameOverlay,aggregate_overlays,apply_video_rules,validate_genre_reasons
from app.services.creative_overlay_evidence import verify,EvidenceBatch
from test_creative_search_gate import result as fixture_result


def result(**changes):return fixture_result().model_copy(update=changes)


async def checked(monkeypatch,kind,confidence=.99,*,text='2, ®',ocr=None,reason='Explicit model fixture',overlay_type='FOREIGN_WATERMARK'):
    from app.services import creative_overlay_evidence,creative_search
    raw=io.BytesIO();Image.new('RGB',(160,240),'#657282').save(raw,format='PNG')
    monkeypatch.setattr(creative_overlay_evidence,'capture_frame',AsyncMock(return_value=raw.getvalue()))
    calls=[]
    async def judge(schema,name,content,instructions,**kwargs):
        calls.append(content)
        value=EvidenceBatch(items=[{'id':0,'kind':kind,'confidence':confidence,'reason':reason}])
        kwargs['validate'](value);return value
    monkeypatch.setattr(creative_search,'ask_model',judge)
    observed=[FrameObservation(frame_id=i,summary='Observed outdoor scene',main_subject_box=[.1,.1,.4,.7],overlays=(
        [FrameOverlay(type=overlay_type,text=text,bounding_box=[.7,.4,.1,.1],confidence=.9)] if i==7 else [])) for i in range(20)]
    lines={i:[] for i in range(20)}
    if ocr:lines[7]=[{'text':ocr,'bounding_box':[.7,.4,.1,.1]}]
    proof=await verify('fixture.mp4',observed,list(range(20)),lines,owner=uuid4(),flow_id=uuid4())
    overlays=aggregate_overlays(observed,list(range(20)),lines,20)
    decision=apply_video_rules(result(content_type='LIFESTYLE'),SearchBrief(genre_aware=True,overlay_policy='BLOCK_ALL_FOREIGN'),
        overlays=overlays,measurements=[],has_audio=True)
    return observed,proof,calls,decision


async def test_absent_symbol_requires_actual_full_frame_and_region_verification(monkeypatch):
    observed,proof,calls,decision=await checked(monkeypatch,'NOT_PRESENT')
    assert len(calls)==1 and len([c for c in calls[0] if c['type']=='input_image'])==2
    assert not observed[7].overlays and proof[0]['editorialDetectionRemoved']
    assert decision.decision=='PASS'


async def test_confirmed_even_brief_copyright_mark_is_still_rejected(monkeypatch):
    observed,proof,_,decision=await checked(monkeypatch,'EDITORIAL_OVERLAY')
    assert observed[7].overlays and not proof[0]['editorialDetectionRemoved']
    assert decision.decision=='REJECT'


@pytest.mark.parametrize('kind,expected',[('NOT_PRESENT','PASS'),('UNCERTAIN','WARN'),('EDITORIAL_OVERLAY','WARN')])
async def test_short_unknown_text_receives_actual_pixel_verification_and_uncertainty_stays_in_review(monkeypatch,kind,expected):
    observed,proof,calls,decision=await checked(monkeypatch,kind,text='МИ',overlay_type='UNKNOWN_OVERLAY')
    assert calls and proof
    assert bool(observed[7].overlays)==(kind!='NOT_PRESENT')
    assert decision.decision==expected


async def test_uncertain_pixels_cannot_become_automatic_pass(monkeypatch):
    observed,_,_,decision=await checked(monkeypatch,'UNCERTAIN',.6)
    assert observed[7].overlays[0].type=='UNKNOWN_OVERLAY'
    assert decision.decision=='WARN'


async def test_low_confidence_absence_does_not_remove_a_mark(monkeypatch):
    observed,proof,_,decision=await checked(monkeypatch,'NOT_PRESENT',.7)
    assert observed[7].overlays and not proof[0]['editorialDetectionRemoved']
    assert decision.decision=='REJECT'


@pytest.mark.parametrize('reason',['Нельзя с уверенностью определить наличие маркировки','Надпись неразборчива','The detail is unreadable'])
async def test_uncertain_explanation_cannot_claim_high_confidence_absence(monkeypatch,reason):
    with pytest.raises(ValueError,match='uncertain explanation'):
        await checked(monkeypatch,'NOT_PRESENT',.99,reason=reason)


async def test_text_identifiers_with_matching_ocr_are_not_silently_discarded(monkeypatch):
    observed,proof,calls,decision=await checked(monkeypatch,'NOT_PRESENT',text='publisher',ocr='publisher')
    assert observed[7].overlays and not proof and not calls
    assert decision.decision=='REJECT'


async def test_verified_physical_scene_text_is_not_editor_added_branding(monkeypatch):
    observed,proof,_,decision=await checked(monkeypatch,'IN_SCENE_TEXT')
    assert not observed[7].overlays and observed[7].scene_elements[0].kind=='IN_SCENE_TEXT'
    assert proof[0]['editorialDetectionRemoved'] and decision.decision=='PASS'


@pytest.mark.parametrize('content_type',['LIFESTYLE','MUSIC'])
def test_visual_genres_must_not_be_rejected_for_lack_of_a_finished_story(content_type):
    with pytest.raises(ValueError):
        validate_genre_reasons(result(content_type=content_type,decision='REJECT',reasons=['Отсутствует явный хук и завершенный сюжет.']),SearchBrief(genre_aware=True))
    validate_genre_reasons(result(content_type=content_type,reasons=['В начале кадр не в фокусе.']),SearchBrief(genre_aware=True))


@pytest.mark.parametrize('decision',['PASS','WARN'])
def test_positive_lifestyle_observations_do_not_cause_a_validation_loop(decision):
    validate_genre_reasons(result(content_type='LIFESTYLE',decision=decision,
        reasons=['Отсутствует сюжет, что допустимо для атмосферной прогулки.']),SearchBrief(genre_aware=True))


@pytest.mark.parametrize('reason',[
    'Отсутствие явно выраженного броского хука или яркого payoff, что снижает динамичность ролика.',
    'No clear payoff at the end of the scenic walk.',
])
def test_missing_narrative_payoff_is_not_a_lifestyle_quality_warning(reason):
    with pytest.raises(ValueError,match='does not require'):
        validate_genre_reasons(result(content_type='LIFESTYLE',decision='WARN',reasons=[reason]),SearchBrief(genre_aware=True))


def test_actual_bad_visual_opening_and_cut_music_still_require_review():
    for reason in ['В начале кадр не в фокусе.','Музыкальная фраза обрывается до завершения.']:
        validate_genre_reasons(result(content_type='LIFESTYLE',decision='WARN',reasons=[reason]),SearchBrief(genre_aware=True))
