import asyncio,io,json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4
import pytest
from PIL import Image
from app.schemas.creative_search import SearchBrief
from app.services import video_suitability as gate
from app.services.creative_understanding import SemanticAnalysisError
from test_creative_search_gate import result


def prepare(monkeypatch,tmp_path):
    image=io.BytesIO();Image.new('RGB',(90,160),'green').save(image,format='PNG')
    info=SimpleNamespace(has_video=True,has_audio=True,duration=24,width=540,height=960,rotation=0)
    monkeypatch.setattr(gate.ff,'probe',AsyncMock(return_value=info))
    monkeypatch.setattr(gate.ff,'run_capture',AsyncMock(return_value=image.getvalue()))
    monkeypatch.setattr(gate,'last_video_frame_time',AsyncMock(return_value=23.96))
    monkeypatch.setattr(gate,'frame_times',lambda *_args,**_kwargs:list(range(24)))
    monkeypatch.setattr(gate,'ocr_frame',lambda _:[])
    monkeypatch.setattr(gate,'image_measurements',lambda _:{'brightness':100,'sharpness':100,'black_bars_ratio':0})
    path=tmp_path/'source.mp4';path.write_bytes(b'fixture');return path


@pytest.mark.parametrize('foreign_overlay',[False,True])
async def test_parallel_batches_keep_all_frames_in_order_and_keep_late_watermarks_blocked(monkeypatch,tmp_path,foreign_overlay):
    path=prepare(monkeypatch,tmp_path)
    second_started=asyncio.Event();active=0;peak=0;finished=[];progress=[];seen=[]
    async def model(cls,name,content,*args,**kwargs):
        nonlocal active,peak
        payload=json.loads(content[0]['text'])
        if cls is not gate.FrameBatch:
            seen.extend(frame['frame_id'] for frame in payload['frames']);return result()
        indexes=payload['frameIds'];active+=1;peak=max(peak,active)
        try:
            if indexes[0]==0:
                await asyncio.wait_for(second_started.wait(),2);await asyncio.sleep(.02)
            elif indexes[0]==8:second_started.set()
            frames=[gate.FrameObservation(frame_id=i,summary='Observed fixture',main_subject_box=[0,0,1,1],
                overlays=[gate.FrameOverlay(type='FOREIGN_WATERMARK',text='Publisher',bounding_box=[.1,.1,.1,.1],confidence=.99)]
                    if foreign_overlay and i==8 else []) for i in indexes]
            batch=cls(frames=frames);kwargs['validate'](batch);finished.append(indexes[0]);return batch
        finally:active-=1
    async def report(_label,current,_total):progress.append(current)
    monkeypatch.setattr(gate,'ask_model',model)
    checked=await gate.VideoSuitabilityAnalyzer().analyze(path,SearchBrief(overlay_policy='BLOCK_ALL_FOREIGN'),
        owner=uuid4(),flow_id=uuid4(),scenes=[],progress=report)
    assert peak==2 and active==0 and finished[0]==8
    assert seen==list(range(24)) and progress==[8,16,24]
    assert checked['frame_count']==24 and checked['sampling_complete']
    if foreign_overlay:assert checked['decision']=='REJECT'


async def test_provider_failure_cancels_the_other_inflight_request_and_never_finishes_sampling(monkeypatch,tmp_path):
    path=prepare(monkeypatch,tmp_path);second_started=asyncio.Event();cancelled=[];summary=[]
    async def model(cls,name,content,*args,**kwargs):
        if cls is not gate.FrameBatch:summary.append(True);return result()
        indexes=json.loads(content[0]['text'])['frameIds']
        if indexes[0]==0:
            await asyncio.wait_for(second_started.wait(),2)
            raise SemanticAnalysisError('AI service unavailable')
        second_started.set()
        try:await asyncio.sleep(10)
        except asyncio.CancelledError:cancelled.append(indexes[0]);raise
    monkeypatch.setattr(gate,'ask_model',model)
    with pytest.raises(SemanticAnalysisError,match='unavailable'):
        await gate.VideoSuitabilityAnalyzer().analyze(path,SearchBrief(),owner=uuid4(),flow_id=uuid4(),scenes=[])
    assert cancelled==[8] and not summary
