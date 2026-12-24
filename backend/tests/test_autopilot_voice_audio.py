"""Real render tones verify source mute, independent music and synchronized voice QA.

Tones are signal fixtures, not a claim of evaluated speech or musical meaning.
"""
from copy import deepcopy
import subprocess
import numpy as np
import pytest
from app.db.base import SessionMaker
from app.db.models import MediaAsset,StudioProject,StudioProjectAsset,StudioOutput
from app.services import ffmpeg as ff
from app.services.storage import storage
from app.services.creative_audio import check_rendered_audio
from test_autopilot_actions import reviewed_fixture


@pytest.mark.real_ffmpeg
@pytest.mark.parametrize('source_gain',[0,.15])
async def test_real_voice_render_respects_source_gain_keeps_music_and_passes_waveform_qa(auth_client,monkeypatch,source_gain):
    data=await reviewed_fixture(auth_client,monkeypatch)
    source=storage.path('fixtures/scenic.mp4');source.parent.mkdir(parents=True,exist_ok=True)
    subprocess.run([ff.ffmpeg_bin(),'-v','error','-f','lavfi','-i','testsrc2=size=480x854:rate=30:duration=28',
        '-f','lavfi','-i','sine=frequency=440:sample_rate=44100:duration=28','-c:v','libx264','-preset','ultrafast','-crf','30',
        '-c:a','aac','-shortest','-y',str(source)],check=True,capture_output=True,timeout=60)
    files=[]
    for kind,hz in [('music',880),('voiceover',1320)]:
        path=storage.path(f'fixtures/{kind}.wav')
        subprocess.run([ff.ffmpeg_bin(),'-v','error','-f','lavfi','-i',f'sine=frequency={hz}:sample_rate=44100:duration=28',
            '-c:a','pcm_s16le','-y',str(path)],check=True,capture_output=True,timeout=30)
        files.append(path)
    async with SessionMaker() as s:
        project=await s.get(StudioProject,data['project'])
        project.settings_json={'creativeVariationEnabled':True,'publishing':{'minDurationSec':15}}
        s.add(StudioProjectAsset(project_id=project.id,asset_id=data['asset'],position=0))
        assets=[]
        for i,(kind,path) in enumerate(zip(['music','voiceover'],files),1):
            asset=MediaAsset(user_id=project.user_id,type=kind,source_path=str(path.relative_to(storage.path(''))).replace('\\','/'),
                filename=path.name,mime_type='audio/wav',duration_ms=28000,size_bytes=path.stat().st_size,status='ready')
            s.add(asset);await s.flush();s.add(StudioProjectAsset(project_id=project.id,asset_id=asset.id,position=i));assets.append(asset)
        output=await s.get(StudioOutput,data['preview']);output.status='queued';metadata=deepcopy(output.metadata_json)
        plan=metadata['creative'];plan['flowAudio']={'musicAssetId':str(assets[0].id),'musicVolume':.6,
            'voiceoverEnabled':True,'voiceoverAssetId':str(assets[1].id),'originalVolume':source_gain}
        plan['localization']={'voiceSynced':True};output.metadata_json=metadata;await s.commit()
    from app.services.studio_render import _render_one
    await _render_one(data['preview'])
    async with SessionMaker() as s:
        output=await s.get(StudioOutput,data['preview']);assert output.status=='ready',output.error_message
        path=storage.path(output.output_path);info=await ff.probe(path)
        assert (info.width,info.height)==(540,960) and info.has_audio
        spans=output.metadata_json['renderTimeline']
        result=await check_rendered_audio(source,path,plan,spans,voiceover=files[1],background=files[0])
        assert result['status']=='PASS',result
        raw=await ff.run_capture([ff.ffmpeg_bin(),'-v','error','-i',str(path),'-ss','2','-t','5',
            '-ac','1','-ar','8000','-f','f32le','-'],timeout=30,what='actual voice mix spectrum')
        samples=np.frombuffer(raw,dtype='<f4');spectrum=np.abs(np.fft.rfft(samples*np.hanning(len(samples))))
        frequencies=np.fft.rfftfreq(len(samples),1/8000)
        def peak(hz):return max(spectrum[np.abs(frequencies-hz)<2])
        assert peak(880)/peak(1320)>.01,'Muting original speech must retain the chosen music'
        assert peak(440)/peak(1320)<.005 if not source_gain else peak(440)/peak(1320)>.005
        silent=path.with_name('muted-output.mp4')
        await ff.run([ff.ffmpeg_bin(),'-v','error','-i',str(path),'-f','lavfi','-i','anullsrc=r=44100:cl=stereo',
            '-map','0:v','-map','1:a','-c:v','copy','-c:a','aac','-t','28','-y',str(silent)],timeout=60,what='negative audio fixture')
        failed=await check_rendered_audio(source,silent,plan,spans,voiceover=files[1],background=files[0])
        assert failed['status']=='FAIL'
