"""The model sees the same policy the backend enforces; scores never waive it."""
import json
from uuid import uuid4
import pytest
from app.schemas.creative_search import SearchBrief
from app.services import video_suitability as gate
from test_video_frame_pipeline import prepare
from test_creative_search_gate import result


@pytest.mark.parametrize('aware,portrait,score,blocked',[
    (True,False,79,True),(True,False,80,False),
    (True,True,40,False),(False,False,59,True),(False,False,60,False),
])
async def test_actual_crop_policy_is_forwarded_and_enforced(monkeypatch,tmp_path,aware,portrait,score,blocked):
    path=prepare(monkeypatch,tmp_path)
    info=gate.ff.probe.return_value;info.has_audio=False
    if not portrait:info.width,info.height=1920,1080
    seen=[]
    async def model(cls,name,content,*args,**kwargs):
        payload=json.loads(content[0]['text'])
        if cls is gate.FrameBatch:
            value=cls(frames=[gate.FrameObservation(frame_id=i,summary='Observed footage',main_subject_box=[0,0,1,1],overlays=[])
                for i in payload['frameIds']])
        else:
            seen.append(payload['decisionPolicy'])
            value=result().model_copy(update={'croppability_score':score})
        if kwargs.get('validate'):kwargs['validate'](value)
        return value
    monkeypatch.setattr(gate,'ask_model',model)
    checked=await gate.VideoSuitabilityAnalyzer().analyze(path,SearchBrief(genre_aware=aware),
        owner=uuid4(),flow_id=uuid4(),scenes=[])
    assert seen[0]['minimumSafeCropScore']==(80 if aware else 60)
    assert seen[0]['cropRequired']==(not portrait)
    assert (checked['decision']=='REJECT')==blocked
