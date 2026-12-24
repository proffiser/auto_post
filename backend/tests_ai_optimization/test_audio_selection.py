from app.services.conditional_audio import audio_required_reason
from app.services.variant_selection import ai_qa_required


def test_audio_ai_is_not_required_for_lifestyle_or_replaced_satisfying():
    assert audio_required_reason(content_type='LIFESTYLE_AESTHETIC',has_audio=True) is None
    assert audio_required_reason(content_type='SATISFYING_LOOP',has_audio=True,replaced_audio=True) is None
    assert audio_required_reason(content_type='MUSIC_PERFORMANCE',has_audio=True)=='MUSICAL_PHRASE_BOUNDARIES'
    assert audio_required_reason(content_type='MUSIC_PERFORMANCE',has_audio=False) is None
    assert audio_required_reason(content_type='PODCAST',has_audio=True,speakers=2)=='MULTIPLE_SPEAKERS'


def test_selected_or_warning_variant_always_requires_ai_qa(monkeypatch):
    import app.services.variant_selection as selection
    monkeypatch.setattr(selection,'selected_variants',lambda *args,**kwargs:{'best','second'})
    arguments={'limit':2,'source_duration':30}
    assert not ai_qa_required({'variantId':'third'},[],**arguments)
    assert ai_qa_required({'variantId':'third'},[],explicitly_selected=True,**arguments)
    assert ai_qa_required({'variantId':'third'},[],local_warnings=True,**arguments)
    assert ai_qa_required({'variantId':'third'},[],output_kind='full',**arguments)


async def test_lifestyle_background_music_and_muted_gameplay_make_no_hearing_request(monkeypatch,tmp_path):
    from app.services.conditional_audio import verify
    from uuid import uuid4
    # A missing file proves that neither audio extraction nor provider inference is attempted.
    plans=[{'contentType':'LIFESTYLE_AESTHETIC','audioPlan':{'role':'MUSIC'},
        'classification':{'speech_essential':False}},
        {'contentType':'REACTION_GAMEPLAY','audioPlan':{'role':'MIXED'},'flowAudio':{'originalVolume':0}}]
    result,checks=await verify(tmp_path/'not-read.mp4',plans,30,owner=uuid4(),flow_id=None,asset_id=None)
    assert result==plans and checks==[]
    assert all(p['audio_ai_required_reason'] is None for p in plans)
