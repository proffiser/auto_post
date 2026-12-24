"""The gate evaluates the same vertical center crop that the shared renderer applies."""
import base64,io,json,subprocess
from uuid import uuid4
from PIL import Image
from app.schemas.creative_search import SearchBrief
from app.schemas.autopilot import DesignProfile
from app.services import video_suitability as gate,ffmpeg as ff
from app.services.creative_design import apply_design
from app.services.storage import storage
from test_creative_search_gate import result


def test_autopilot_rejects_a_source_that_would_fall_back_to_narrow_letterboxing():
    source=result().model_copy(update={'croppability_score':70})
    framing=gate.output_framing(1920,1080)
    assert gate.apply_video_rules(source,SearchBrief(genre_aware=True),overlays=[],measurements=[],has_audio=True,framing=framing).decision=='REJECT'
    assert gate.apply_video_rules(source,SearchBrief(),overlays=[],measurements=[],has_audio=True,framing=framing).decision=='PASS'
    assert gate.apply_video_rules(source,SearchBrief(genre_aware=True),overlays=[],measurements=[],has_audio=True,
        framing=gate.output_framing(1080,1920)).decision=='PASS'


async def test_summary_sees_actual_original_crop_pairs_before_approving_vertical_fit(monkeypatch):
    path=storage.path('fixtures/vertical-fit-'+str(uuid4())+'.mp4');path.parent.mkdir(parents=True,exist_ok=True)
    subprocess.run([ff.ffmpeg_bin(),'-v','error','-f','lavfi','-i','testsrc2=size=640x360:rate=10:duration=3',
        '-f','lavfi','-i','sine=frequency=440:duration=3','-c:v','libx264','-preset','ultrafast','-c:a','aac',
        '-y',str(path)],check=True,capture_output=True,timeout=30)
    observed=[]
    async def model(cls,name,content,*args,**kwargs):
        payload=json.loads(content[0]['text'])
        if cls is gate.FrameBatch:
            return cls(frames=[gate.FrameObservation(frame_id=i,summary='Fixture',main_subject_box=[.4,.2,.2,.4],overlays=[])
                for i in payload['frameIds']])
        images=[c['image_url'] for c in content if c['type']=='input_image'];assert len(images)==6
        for original,cropped in zip(images[::2],images[1::2]):
            with Image.open(io.BytesIO(base64.b64decode(original.split(',',1)[1]))) as image:assert image.width>image.height
            with Image.open(io.BytesIO(base64.b64decode(cropped.split(',',1)[1]))) as image:assert abs(image.width/image.height-9/16)<.005
        observed.append(True);return result().model_copy(update={'content_type':'LIFESTYLE','croppability_score':90})
    monkeypatch.setattr(gate,'ask_model',model);monkeypatch.setattr(gate,'ocr_frame',lambda _:[])
    checked=await gate.VideoSuitabilityAnalyzer().analyze(path,SearchBrief(genre_aware=True),owner=uuid4(),flow_id=uuid4(),scenes=[])
    assert observed and checked['decision']=='PASS' and checked['vertical_crop_evidence']['method']=='ACTUAL_CENTER_9_16'
    plan={'autopilotVersion':2,'fitMode':'contain','segments':[]}
    apply_design(plan,checked,DesignProfile().model_dump(mode='json',by_alias=True))
    assert plan['fitMode']=='cover','The passing crop must reach the renderer, not become a letterboxed preview'
