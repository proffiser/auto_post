"""A measured blank frame has no subject; invalid visible-subject boxes stay errors."""
import json
from uuid import uuid4
import pytest
from app.schemas.creative_search import SearchBrief
from app.services import video_suitability as gate
from app.services.creative_design import apply_design
from app.schemas.autopilot import DesignProfile
from test_video_frame_pipeline import prepare
from test_creative_search_gate import result


@pytest.mark.parametrize('blank,box,accepted',[(True,None,True),(False,None,False),
    (True,[0,0,0,0],False),(False,[0,0,2,1],False)])
async def test_null_subject_requires_actual_blank_pixels_and_never_waives_invalid_boxes(monkeypatch,tmp_path,blank,box,accepted):
    path=prepare(monkeypatch,tmp_path)
    monkeypatch.setattr(gate,'image_measurements',lambda _:{'brightness':0 if blank else 100,
        'sharpness':0 if blank else 100,'black_bars_ratio':0})
    async def model(cls,name,content,*args,**kwargs):
        if cls is not gate.FrameBatch:return result()
        ids=json.loads(content[0]['text'])['frameIds']
        value=cls(frames=[gate.FrameObservation(frame_id=i,summary='Measured frame',main_subject_box=box,overlays=[]) for i in ids])
        kwargs['validate'](value);return value
    monkeypatch.setattr(gate,'ask_model',model)
    call=lambda:gate.VideoSuitabilityAnalyzer().analyze(path,SearchBrief(),owner=uuid4(),flow_id=uuid4(),scenes=[])
    if accepted:
        checked=await call()
        assert checked['main_subject_boxes']==[None]*24 and checked['sampling_complete']
        # This is not a quality PASS: the unchanged technical quality policy
        # still rejects an entirely black video.
        assert checked['decision']=='REJECT'
    else:
        with pytest.raises(ValueError,match='box'):await call()


def test_blank_frames_do_not_break_existing_design_safe_zone_handling():
    plan={'segments':[],'creationWarnings':[],'captionStyle':'NONE','hookText':'','ctaText':''}
    apply_design(plan,{'main_subject_boxes':[None,[.2,.3,.2,.3]],'overlays':[]},
        DesignProfile().model_dump(mode='json',by_alias=True))
    assert plan['bannerOverlay'] is None
