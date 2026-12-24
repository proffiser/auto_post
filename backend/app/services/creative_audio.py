"""Measured audio evidence and exact word projection for the shared montage renderer."""
import math
from app.services import ffmpeg as ff

VERSION='audio-continuity-v2'
MUSIC_BOUNDARY_WARNING='Не подтверждено завершение музыкальной фразы на границе монтажа'


def waveform_match(expected,actual,rate=8000):
    """Amplitude-invariant comparison; AAC delay is bounded, not silently realigned."""
    import numpy as np
    expected=np.asarray(expected,dtype=float);actual=np.asarray(actual,dtype=float)
    if min(len(expected),len(actual))<rate//2:return {'status':'WARN','reason':'Недостаточно звука для проверки монтажа'}
    if np.sqrt(np.mean(expected**2))<.0001:return {'status':'WARN','reason':'Звук слишком тихий для проверки соответствия монтажу'}
    count=min(len(expected),len(actual));scores=[]
    # Check separate regions: a correct beginning must not conceal a repeated tail.
    for start in range(0,count,max(rate*5,count//6)):
        end=min(count,start+rate*5)
        if end-start<rate//2:continue
        best=(-1.,0)
        def score_at(lag):
            a=max(start,-lag);b=min(end,len(actual)-lag)
            left=expected[a:b];right=actual[a+lag:b+lag]
            denom=float(np.sqrt(np.sum(left*left)*np.sum(right*right)))
            return float(np.sum(left*right)/denom) if denom>1e-8 else 1. if np.max(np.abs(left-right),initial=0)<.0001 else 0.
        for lag in range(-480,481,8):
            score=score_at(lag)
            if score>best[0]:best=(score,lag)
        for lag in range(max(-480,best[1]-7),min(480,best[1]+7)+1):
            score=score_at(lag)
            if score>best[0]:best=(score,lag)
        # A periodic sound can have equivalent peaks many cycles apart. Do not
        # invent drift when the unshifted signal matches within codec tolerance.
        unshifted=score_at(0)
        if unshifted>=best[0]-.002:best=(unshifted,0)
        scores.append(best)
    correlation=min(s[0] for s in scores);lag=max(abs(s[1]) for s in scores)/rate
    return {'status':'FAIL' if correlation<.9 or lag>.04 else 'PASS',
        'correlation':round(correlation,4),'maxOffsetSeconds':round(lag,4),
        'reason':'Звук готового ролика не соответствует монтажу или смещён относительно видео' if correlation<.9 or lag>.04 else None}


async def check_rendered_audio(source,output,plan,rendered_spans,*,voiceover=False,background=None):
    """Compare the decoded output against the independently rebuilt audio timeline."""
    from pathlib import Path
    from tempfile import TemporaryDirectory
    import numpy as np
    if voiceover is True:return {'status':'WARN','reason':'Нет сохранённой озвучки для проверки итогового звука'}
    with TemporaryDirectory(prefix='nerra-audio-qa-') as folder:
        expected=await render_bed(source,plan,rendered_spans,Path(folder),source_has_audio=(await ff.probe(source)).has_audio,
            background=background,voiceover=bool(voiceover))
        if voiceover:
            if not (plan.get('localization') or {}).get('voiceSynced'):
                return {'status':'WARN','reason':'Синхронизация озвучки с монтажом не подтверждена'}
            voice=Path(voiceover)
            if not voice.is_file():return {'status':'WARN','reason':'Сохранённая озвучка недоступна для проверки'}
            mixed=Path(folder)/'expected-voice-mix.wav'
            # Independently reconstruct the expected voice and ducked source/music
            # mix. The renderer's muted video track contributes no source audio.
            filters=('[1:a]asplit=2[key][voice];[0:a][key]sidechaincompress=threshold=0.03:ratio=8.33:attack=20:release=300[bed];'
                '[voice]volume=1.6[spoken];[bed][spoken]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[out]')
            await ff.run([ff.ffmpeg_bin(),'-nostdin','-v','error','-i',str(expected),'-i',str(voice),
                '-filter_complex',filters,'-map','[out]','-t',str(plan['duration']),'-ac','2','-ar','44100',
                '-c:a','pcm_s16le','-y',str(mixed)],timeout=120,what='проверка сведения озвучки')
            expected=mixed
        signals=[]
        for path in (expected,output):
            raw=await ff.run_capture([ff.ffmpeg_bin(),'-nostdin','-v','error','-i',str(path),'-vn','-ac','1','-ar','8000','-f','f32le','-'],
                timeout=120,what='проверка звука готового ролика')
            signals.append(np.frombuffer(raw,dtype='<f4'))
    return waveform_match(*signals)


def measured_silence(features):
    """Only a completed, digitally silent decode proves an existing track is silent."""
    peak=features.get('peakRms')
    return (features.get('complete') is True and features.get('hasAudio') is True
        and type(peak) in (float,int) and peak==0 and features.get('wordsPresent') is False
        and bool(features.get('rms')) and all(level==0 for level in features['rms']))


def source_audio_expected(features):
    return bool(features.get('hasAudio') and not measured_silence(features))


async def analyze_audio(source,words,duration,has_audio):
    if not has_audio:return {'version':VERSION,'complete':True,'hasAudio':False,'quietBoundaries':[0,duration],
        'phraseBoundaries':[0,duration],'tempo':None,'beatConfidence':0,'rms':[],'hop':.05}
    import numpy as np
    pcm=await ff.run_capture([ff.ffmpeg_bin(),'-nostdin','-v','error','-i',str(source),'-t',str(duration),'-vn','-ac','1','-ar','22050',
        '-f','f32le','-'],timeout=120,what='анализ непрерывности звука')
    signal=np.frombuffer(pcm,dtype='<f4')
    if not len(signal):raise ValueError('Не удалось декодировать звук исходника')
    hop_samples=1102;hop=hop_samples/22050
    padded=np.pad(signal,(0,(-len(signal))%hop_samples))
    rms=np.sqrt(np.mean(padded.reshape(-1,hop_samples)**2,axis=1))
    peak=float(np.max(rms));threshold=min(.008,max(.0002,peak*.05))
    quiet=[];start=None
    for i,level in enumerate(rms):
        if level<threshold and start is None:start=i
        if start is not None and (level>=threshold or i==len(rms)-1):
            if (i-start)*hop>=.15:quiet.append(round(min(duration,(start+i)*hop/2),3))
            start=None
    def clear(at):return not any(float(w['start'])+.015<at<float(w['end'])-.015 for w in words)
    quiet=[t for t in quiet if clear(t)]
    envelope=np.maximum(0,np.diff(rms,prepend=rms[0]))
    envelope=envelope-float(np.mean(envelope))
    energy=float(np.dot(envelope,envelope))
    lags=range(max(1,round(60/180/hop)),max(2,round(60/60/hop))+1)
    scored=[(float(np.dot(envelope[:-lag],envelope[lag:]))/energy,lag) for lag in lags if lag<len(envelope)] if energy>1e-10 else []
    confidence,lag=max(scored,default=(0,0))
    tempo=round(60/(lag*hop),2) if lag and confidence>=.2 else None
    # Beat-grid evidence is not proof of complete sung phrases. Vocal cuts
    # remain restricted to actual quiet gaps or the source edges.
    beats=[]
    if tempo:
        offset=int(np.argmax(envelope[:min(len(envelope),lag*2)]))*hop
        beat=offset
        while beat<duration:
            beats.append(round(beat,3));beat+=lag*hop
    instrumental=[t for i,t in enumerate(beats) if i%16==0]
    phrases=sorted({0.0,round(duration,3),*quiet})
    from app.services.creative_music_boundaries import low_energy_proposals
    proposed=low_energy_proposals(rms,hop,duration,words)
    import asyncio,hashlib
    from pathlib import Path
    def fingerprint():
        with Path(source).open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()
    checksum=await asyncio.to_thread(fingerprint)
    return {'version':VERSION,'complete':True,'hasAudio':True,'quietBoundaries':phrases,'phraseBoundaries':phrases,
        'musicBoundaryProposals':proposed,'sourceChecksum':checksum,
        'instrumentalPhraseProposals':instrumental,'tempo':tempo,'beatConfidence':round(max(0,confidence),3),
        'rms':[round(float(x),6) for x in rms],'hop':hop,'peakRms':peak,
        'speechChecked':True,'wordsPresent':bool(words)}


def project_words(words,plan,rendered_spans=None):
    """Use recorded word timestamps. Never spread a sentence evenly over a shot."""
    projected=[];audio=plan.get('audioPlan') or {}
    if not audio.get('enabled',True):return []
    if audio.get('mode')=='SOURCE_BED':
        spans=[{'start':float(audio.get('sourceStart',0)),
            'end':float(audio.get('sourceStart',0))+float(plan['duration']),'originalAudioVolume':1}]
    else:spans=rendered_spans if rendered_spans is not None else plan.get('segments') or []
    cursor=0.
    for span in spans:
        start,end=float(span['start']),float(span['end'])
        cursor=float(span.get('timelineStart',cursor))
        if span.get('originalAudioVolume',1)>0:
            for word in words:
                a,b=float(word['start']),float(word['end'])
                if start-.002<=a<b<=end+.002:
                    projected.append({'word':str(word['word']),'start':round(cursor+a-start,4),'end':round(cursor+b-start,4)})
        cursor+=float(span.get('renderDuration',end-start))
    return sorted(projected,key=lambda w:(w['start'],w['end']))


def merge_contiguous_spans(spans,*,ignore_crop=False):
    """Analysis windows are not edit points: avoid re-encoding a continuous take per window."""
    result=[]
    for raw in spans:
        s=dict(raw)
        if (result and abs(result[-1]['end']-s['start'])<.002 and s.get('transition','cut')=='cut'
                and (ignore_crop or result[-1].get('cropX',.5)==s.get('cropX',.5))
                and result[-1].get('originalAudioVolume',1)==s.get('originalAudioVolume',1)):
            result[-1]['end']=s['end']
        else:result.append(s)
    return result


async def render_audio(source,plan,rendered_spans,workdir,*,source_has_audio=True):
    """One PCM audio timeline, independent from video cuts, with sample-bounded joins."""
    mode=(plan.get('audioPlan') or {}).get('mode','SCENE_SYNC')
    duration=sum(s['renderDuration'] for s in rendered_spans)
    if not source_has_audio:
        dest=workdir/'source-audio-timeline.wav'
        await ff.run([ff.ffmpeg_bin(),'-nostdin','-v','error','-f','lavfi','-i','anullsrc=r=44100:cl=stereo',
            '-t',str(duration),'-c:a','pcm_s16le','-y',str(dest)],timeout=60,what='тихий фон под музыку')
        return dest
    words=plan.get('sourceWords',[])
    if mode=='SOURCE_BED':
        a=float(plan.get('audioPlan',{}).get('sourceStart',0));b=min(float(plan['sourceEnd']),a+float(plan['duration']))
        segments=[{'start':a,'end':b,'renderDuration':duration}]
    else:segments=rendered_spans
    handles=[0.]*(max(0,len(segments)-1))
    for i,(left,right) in enumerate(zip(segments,segments[1:])):
        if abs(left['end']-right['start'])<.002:continue
        half=min(.01,float(plan['sourceEnd'])-left['end'],right['start'])
        if half<=0:continue
        if any(float(w['start'])<left['end']+half and float(w['end'])>left['end'] or
               float(w['start'])<right['start'] and float(w['end'])>right['start']-half for w in words):continue
        handles[i]=half*2
    parts=[]
    for i,s in enumerate(segments):
        before=handles[i-1]/2 if i else 0;after=handles[i]/2 if i<len(handles) else 0
        length=s['renderDuration']+before+after
        volume=float(s.get('originalAudioVolume',(plan.get('audioPlan') or {}).get('volume',1))) if (plan.get('audioPlan') or {}).get('enabled',True) else 0
        parts.append(f"[0:a]atrim=start={max(0,s['start']-before):.6f}:end={s['end']+after:.6f},"
            f"asetpts=PTS-STARTPTS,aresample=44100,apad,atrim=duration={length:.6f},asetpts=N/SR/TB,volume={volume:.5f}[a{i}]")
    current='a0'
    for i in range(1,len(segments)):
        label=f'join{i}';fade=handles[i-1]
        parts.append(f'[{current}][a{i}]acrossfade=d={fade:.6f}:c1=tri:c2=tri[{label}]' if fade else
            f'[{current}][a{i}]concat=n=2:v=0:a=1[{label}]')
        current=label
    normalize=',loudnorm=I=-16:TP=-1.5:LRA=11' if (plan.get('audioPlan') or {}).get('normalize',True) else ''
    edge_fade=min(.25,float((plan.get('audioPlan') or {}).get('edgeFadeMs',0))/1000,duration/4)
    edge_filters=''
    if edge_fade and not words:
        if float(segments[0]['start'])>0:edge_filters+=f',afade=t=in:st=0:d={edge_fade:.6f}'
        if float(segments[-1]['end'])<float(plan['sourceEnd'])-.01:edge_filters+=f',afade=t=out:st={duration-edge_fade:.6f}:d={edge_fade:.6f}'
    parts.append(f'[{current}]{"anull"+normalize}{edge_filters},aresample=44100,apad,atrim=duration={duration:.6f},asetpts=N/SR/TB[out]')
    dest=workdir/'source-audio-timeline.wav'
    await ff.run([ff.ffmpeg_bin(),'-nostdin','-v','error','-i',str(source),'-filter_complex',';'.join(parts),
        '-map','[out]','-ac','2','-ar','44100','-c:a','pcm_s16le','-y',str(dest)],timeout=180,what='непрерывный звуковой монтаж')
    return dest


async def mix_music_bed(source_bed,music,duration,workdir,*,music_volume=.25):
    """Mix an owned library track over the already continuous source audio."""
    duration=float(duration);volume=max(0,min(1,float(music_volume)));fade=min(.25,duration/4)
    dest=workdir/'source-with-music-bed.wav'
    filters=f'[1:a]loudnorm=I=-20:TP=-2:LRA=9,volume={volume:.5f},afade=t=in:st=0:d={fade:.5f},afade=t=out:st={duration-fade:.5f}:d={fade:.5f}[bed];[0:a][bed]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95:latency=1,apad,atrim=duration={duration:.6f}[out]'
    await ff.run([ff.ffmpeg_bin(),'-nostdin','-v','error','-i',str(source_bed),'-stream_loop','-1','-i',str(music),
        '-filter_complex',filters,'-map','[out]','-ac','2','-ar','44100','-c:a','pcm_s16le','-y',str(dest)],timeout=180,what='фоновая музыка и непрерывный звук')
    return dest


async def render_bed(source,plan,rendered_spans,workdir,*,source_has_audio=True,background=None,voiceover=False):
    """Keep source ambience gain independent from selected background music."""
    bed=await render_audio(source,plan,rendered_spans,workdir,source_has_audio=source_has_audio)
    if voiceover:
        volume=max(0,min(1,float((plan.get('flowAudio') or {}).get('originalVolume',.15))))
        target=workdir/'source-under-voice.wav'
        await ff.run([ff.ffmpeg_bin(),'-nostdin','-v','error','-i',str(bed),'-af',f'volume={volume:.5f}',
            '-c:a','pcm_s16le','-y',str(target)],timeout=120,what='громкость исходника под озвучкой')
        bed=target
    if background:
        bed=await mix_music_bed(bed,background,float(plan['duration']),workdir,
            music_volume=(plan.get('flowAudio') or {}).get('musicVolume',.25))
    return bed


def audio_cut_issues(plan,words,features):
    errors=[];warnings=[];audio=plan.get('audioPlan') or {};mode=audio.get('mode','SCENE_SYNC')
    if not audio.get('enabled',True):
        replacement=bool((plan.get('flowAudio') or {}).get('voiceoverEnabled') and (plan.get('localization') or {}).get('voiceSynced'))
        return (['Отключение исходного звука удаляет основную речь или музыкальное выступление'] if
            plan.get('contentType')=='MUSIC_PERFORMANCE' or plan.get('contentType') in {'NARRATIVE','TALKING_HEAD','PODCAST'} and not replacement else []),([] if replacement else ['Исходный звук отключён'])
    if not features.get('complete'):warnings.append('Проверка звука не завершена')
    if not features.get('hasAudio'):
        return errors,([] if audio.get('role')=='NONE' and plan.get('contentType')!='MUSIC_PERFORMANCE' else ['В исходнике нет ожидаемого звука'])
    if mode=='SOURCE_BED':
        spans=[{'start':audio.get('sourceStart',0),'end':audio.get('sourceStart',0)+plan['duration']}]
    else:spans=plan.get('segments') or []
    for span in spans:
        for edge in (float(span['start']),float(span['end'])):
            if any(float(w['start'])+.025<edge<float(w['end'])-.025 for w in words):
                errors.append('Монтаж обрезает произнесённое слово')
    if audio.get('role') in {'MUSIC','MUSIC_WITH_VOCALS'}:
        from app.services.creative_audio_phrases import proof_matches
        heard=proof_matches(plan,features.get('sourceChecksum'))
        allowed=features.get('phraseBoundaries',[])
        if audio.get('role')=='MUSIC' and features.get('beatConfidence',0)>=.2:
            allowed=[*allowed,*features.get('instrumentalPhraseProposals',[])]
        for span in spans:
            if not heard and any(not any(abs(float(edge)-float(t))<=.12 for t in allowed) for edge in (span['start'],span['end'])):
                warnings.append(MUSIC_BOUNDARY_WARNING)
    if mode=='SCENE_SYNC' and features.get('rms'):
        levels=features['rms'];hop=features['hop']
        def db(at):
            index=min(len(levels)-1,max(0,int(at/hop)))
            return 20*math.log10(max(.00001,levels[index]))
        for first,second in zip(spans,spans[1:]):
            if abs(first['end']-second['start'])<.025:continue
            jump=abs(db(first['end']-.05)-db(second['start']+.05))
            if jump>9:warnings.append('На перестановке сцен возможен резкий скачок громкости')
            if audio.get('role') in {'MUSIC','MUSIC_WITH_VOCALS'}:
                warnings.append('Перестановка сцен нарушает исходную музыкальную последовательность')
    return list(dict.fromkeys(errors)),list(dict.fromkeys(warnings))
