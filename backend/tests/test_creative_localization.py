import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from app.services import creative_localization as service
from app.services.ffmpeg import MediaInfo
from app.core.errors import Invalid


@pytest.mark.parametrize("mode",["valid","missing_caption","invented_cta","too_long"])
async def test_translation_preserves_source_timing_and_validates_shape(monkeypatch,mode):
    monkeypatch.setattr(service.settings,"creative_text_api_key","synthetic-key")
    original={"subtitleSegments":[{"start":1.25,"end":3.5,"text":"An event."}],
        "hookText":"Watch this.","ctaText":"","duration":15}
    result={"captions":["Событие."],"hook":"Посмотрите.","cta":""}
    if mode=="missing_caption":result["captions"]=[]
    if mode=="invented_cta":result["cta"]="Buy now"
    if mode=="too_long":result["captions"]=["x"*1000]
    class Client:
        def __init__(self,**kwargs):pass
        async def __aenter__(self):return self
        async def __aexit__(self,*args):pass
        async def post(self,*args,**kwargs):
            assert kwargs["json"]["text"]["format"]["strict"]
            return SimpleNamespace(raise_for_status=lambda:None,json=lambda:{"output":[{"type":"message","content":[{"type":"output_text","text":json.dumps(result)}]}]})
    monkeypatch.setattr(service.httpx,"AsyncClient",Client)
    if mode!="valid":
        with pytest.raises(Invalid):await service.translate_plan(original,"ru")
    else:
        translated=await service.translate_plan(original,"ru")
        assert translated["subtitleSegments"]==[{"start":1.25,"end":3.5,"text":"Событие."}]
        assert translated["ctaText"]=="" and translated["localization"]["timingVerified"]
        assert original["subtitleSegments"][0]["text"]=="An event."


async def test_unsynchronizable_dubbing_stops_before_mixing(monkeypatch,tmp_path):
    monkeypatch.setattr(service.storage,"path",lambda key:tmp_path/key)
    async def synthesize(text,voice,path,**kwargs):
        path.write_bytes(b"synthetic");return path
    monkeypatch.setattr(service.tts,"synthesize_speech",synthesize)
    monkeypatch.setattr(service.ff,"probe",AsyncMock(return_value=MediaInfo(duration=10,audio_codec="mp3")))
    run=AsyncMock();monkeypatch.setattr(service.ff,"run",run)
    plan={"subtitleSegments":[{"start":0,"end":2,"text":"Too long for this slot."}],"duration":15,"language":"en"}
    with pytest.raises(Invalid,match="не помещается"):
        await service.dub_plan(plan,SimpleNamespace(voice_id="ru_male_1"),"synthetic-user","synthetic-variant")
    run.assert_not_awaited()


def test_original_ambience_can_be_disabled_without_changing_default_mix():
    from app.services.composer import _audio_graph
    default=[];muted=[]
    _audio_graph(default,None,1,.3)
    _audio_graph(muted,None,1,.3,original_volume=0)
    assert default[0]=="[0:a]volume=0.15[a0]"
    assert muted[0]=="[0:a]volume=0[a0]"


@pytest.mark.real_ffmpeg
async def test_dubbing_mixer_preserves_segment_offsets_and_total_duration(monkeypatch,tmp_path):
    monkeypatch.setattr(service.storage,"path",lambda key:tmp_path/key)
    async def synthetic_voice(text,voice,path,**kwargs):
        await service.ff.run([service.ff.ffmpeg_bin(),"-f","lavfi","-i",
            "sine=frequency=660:duration=0.6","-c:a","libmp3lame","-y",str(path)],
            timeout=30,what="synthetic voice")
        return path
    monkeypatch.setattr(service.tts,"synthesize_speech",synthetic_voice)
    target=await service.dub_plan({"subtitleSegments":[
        {"start":0,"end":2,"text":"First."},{"start":5,"end":7,"text":"Second."}],
        "duration":10,"language":"en"},SimpleNamespace(voice_id="ru_male_1"),"synthetic","variant")
    media=await service.ff.probe(target)
    assert media.has_audio and abs(media.duration-10)<.25
    report=await service.ff.run([service.ff.ffmpeg_bin(),"-i",str(target),"-af",
        "silencedetect=n=-45dB:d=1","-f","null","-"],timeout=30,what="voice timing")
    import re
    gaps=[float(x) for x in re.findall(r"silence_duration:\s*([\d.]+)",report)]
    assert max(gaps)>4
