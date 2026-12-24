"""Digital silence is source evidence, never a waiver for lost speech/music."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock
import subprocess
import pytest
from app.services.creative_audio import measured_silence,source_audio_expected,analyze_audio
from app.services.creative_montage_strategies import plan_genre
from app.services import ffmpeg as ff
from app.schemas.autopilot import DesignProfile
from test_autopilot_montage import scenes,classification,features


@pytest.mark.parametrize('change',[{'complete':False},{'peakRms':None},{'peakRms':.000001},
    {'wordsPresent':True},{'wordsPresent':None},{'rms':[]},{'rms':[0,.000001]}])
def test_missing_uncertain_or_audible_measurements_do_not_waive_audio(change):
    measured={**features(),'peakRms':0.,'wordsPresent':False,'rms':[0.,0.],**change}
    assert not measured_silence(measured)
    assert source_audio_expected(measured)


@pytest.mark.real_ffmpeg
async def test_real_digital_silence_can_use_visual_boundaries_but_quiet_music_cannot(tmp_path):
    source=tmp_path/'silent.wav'
    subprocess.run([ff.ffmpeg_bin(),'-v','error','-f','lavfi','-i','anullsrc=r=22050:cl=mono',
        '-t','35','-y',str(source)],check=True,capture_output=True,timeout=30)
    measured=await analyze_audio(source,[],35,True)
    assert measured_silence(measured) and not source_audio_expected(measured)
    plans=plan_genre(scenes(35),[],35,classification=classification(role='AMBIENCE'),features=measured,
        count=3,minimum=15,maximum=30,asset_id='source',language='ru',platform='instagram',
        design=DesignProfile().model_dump(by_alias=True),speech_checked=True)
    assert plans and all(p['timelineQA']['status']=='PASS' for p in plans)


@pytest.mark.real_ffmpeg
@pytest.mark.parametrize('source_audible,kind,expected',[(False,'LIFESTYLE_AESTHETIC','PASS'),
    (True,'LIFESTYLE_AESTHETIC','FAIL'),(False,'MUSIC_PERFORMANCE','FAIL')])
async def test_output_qa_distinguishes_existing_silence_from_lost_or_required_sound(auth_client,monkeypatch,source_audible,kind,expected):
    from app.db.base import SessionMaker
    from app.db.models import StudioMediaJob,StudioOutput
    from app.db.auto_creative_models import CreativeFlow,FlowItem
    from app.services.storage import storage
    from app.services import auto_creative_search,autopilot_qa
    from app.services.video_suitability import VideoSuitabilityAnalyzer
    from test_autopilot_actions import reviewed_fixture
    data=await reviewed_fixture(auth_client,monkeypatch)
    source=storage.path('fixtures/scenic.mp4');source.parent.mkdir(parents=True,exist_ok=True)
    preview=storage.path('fixtures/preview.mp4')
    for path,audible in ((source,source_audible),(preview,False)):
        audio='sine=frequency=440:sample_rate=22050' if audible else 'anullsrc=r=22050:cl=mono'
        subprocess.run([ff.ffmpeg_bin(),'-v','error','-f','lavfi','-i','testsrc2=size=540x960:rate=5',
            '-f','lavfi','-i',audio,'-t','28','-c:v','libx264','-preset','ultrafast','-crf','35',
            '-c:a','aac','-y',str(path)],check=True,capture_output=True,timeout=60)
    measured=await analyze_audio(source,[],28,True)
    assert measured_silence(measured)==(not source_audible)
    monkeypatch.setattr(auto_creative_search,'require_gate',AsyncMock(return_value=SimpleNamespace(status='PASS',result_json={})))
    monkeypatch.setattr(VideoSuitabilityAnalyzer,'analyze',AsyncMock(return_value={'decision':'PASS','reasons':[]}))
    async with SessionMaker() as session:
        job=await session.get(StudioMediaJob,data['job']);result=deepcopy(job.result_json)
        result['audioFeatures']=measured;result['plans'][0]['contentType']=kind
        job.result_json=result
        output=await session.get(StudioOutput,data['preview'])
        output.metadata_json={**output.metadata_json,'creative':deepcopy(result['plans'][0])}
        item=await session.get(FlowItem,data['item']);flow=await session.get(CreativeFlow,data['flow'])
        checked=await autopilot_qa.check(session,flow,item,output)
        assert checked['components']['technical']['status']==expected,checked
        if expected=='FAIL':assert 'Звуковая дорожка содержит только тишину' in checked['errors']
