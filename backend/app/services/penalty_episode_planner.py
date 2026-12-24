"""Local penalty episodes from measured camera cuts and verified game controls.

No search, source analysis, audio AI or paid model calls. Uncertain speech
context stays a review warning; outcomes and the original game HUD are retained.
"""
import asyncio,io,re,math
from PIL import Image
from app.services.ai_cache import AnalysisCache,file_checksum
from app.services.creative_montage_strategies import _base,_spans,_audio
from app.services.creative_timeline import validate_timeline

VERSION='penalty-camera-episodes-v1'


def control_text(lines):
    text=re.sub(r'[^A-Z]','',(' '.join(str(row.get('text','')) for row in lines)).upper().replace('0','O'))
    return 'MOVEKEEPER' in text or 'GOALKEEPER' in text or 'SHOOT' in text and 'AIM' in text


def camera_shots(catalog,duration):
    shots=sorted({(float(s['shotStart']),float(s['shotEnd'])) for s in catalog if 'shotStart' in s and 'shotEnd' in s})
    return [(i,a,min(b,duration)) for i,(a,b) in enumerate(shots) if math.isfinite(a) and math.isfinite(b) and 0<=a<b<=duration+.05]


async def episodes(source,catalog,duration,gate,owner):
    from app.services.creative_overlay_evidence import capture_frame
    from app.services.video_suitability import ocr_frame,valid_box
    panels=[p['region'] for p in gate.get('gameplay_overlay_evidence',[]) if p.get('editorialDetectionRemoved')
        and (p.get('verdict') or {}).get('kind')=='GAME_HUD' and (p.get('verdict') or {}).get('reason')=='GAME_CONTROLS'
        and (p.get('verdict') or {}).get('confidence',0)>=.9]
    panel=next((p for p in panels if valid_box(p.get('bounding_box'))),None)
    if not panel:return []
    shots=camera_shots(catalog,duration)
    checksum=await file_checksum(source)
    if checksum!=gate.get('checksum'):raise ValueError('Game episode source evidence changed')
    key={'checksum':checksum,'shots':shots,'panel':panel['bounding_box']}
    cache=AnalysisCache('source_local_facts',VERSION,owner=owner)
    cached=await cache.get(key)
    if isinstance(cached,dict) and cached.get('checksum')==checksum:return cached['episodes']
    found=[]
    for index,a,b in shots[:40]:
        # A long camera interval can include replays/reactions; do not pretend
        # that its last seconds prove a completed kick.
        if not 6<=b-a<=12:continue
        at=(a+b)/2;raw=await capture_frame(source,at)
        with Image.open(io.BytesIO(raw)) as im:
            width,height=im.size;x,y,w,h=panel['bounding_box']
            crop=im.crop((int(x*width),int(y*height),min(width,int((x+w)*width)),min(height,int((y+h)*height)))).convert('RGB')
            crop=crop.resize((crop.width*3,crop.height*3));buf=io.BytesIO();crop.save(buf,format='PNG')
        lines=await asyncio.to_thread(ocr_frame,buf.getvalue())
        if control_text(lines):found.append({'shotIndex':index,'start':a,'end':b,'controlsSeenAt':at,
            'evidence':'MEASURED_CAMERA_CUTS_AND_LOCAL_GAME_CONTROLS'})
    await cache.put(key,{'checksum':checksum,'episodes':found})
    return found


def safe_word_edges(a,b,low,high,words):
    # ASR words can overlap. Moving from one word to the previous one in a
    # fixed three-pass loop can oscillate and still leave a cut inside speech.
    intervals=[]
    for left,right in sorted((float(w['start'])+.025,float(w['end'])-.025) for w in words):
        if right<=left:continue
        if intervals and left<intervals[-1][1]:intervals[-1][1]=max(intervals[-1][1],right)
        else:intervals.append([left,right])
    for left,right in intervals:
        if left<a<right:a=left-.005 if left-.005>=low else right+.005
        if left<b<right:b=right+.005 if right+.005<=high else left-.005
    return round(max(low,a),3),round(min(high,b),3)


def build(episodes,catalog,words,duration,classification,features,*,count,minimum,maximum,asset_id,language,platform,design,diagnostics=None):
    groups=[episodes[i:i+3] for i in range(len(episodes)-2)
        if [e['shotIndex'] for e in episodes[i:i+3]]==list(range(episodes[i]['shotIndex'],episodes[i]['shotIndex']+3))]
    ordered=[];used=set()
    while groups:
        group=max(groups,key=lambda g:sum(e['shotIndex'] not in used for e in g))
        groups.remove(group);ordered.append(group);used.update(e['shotIndex'] for e in group)
    plans=[]
    for group in ordered:
        tail=5.4+.4*(len(plans)%3);spans=[];ranges=[]
        for episode in group:
            low,high=episode['start']+.12,episode['end']-.08
            a=min(max(low,high-tail),episode['controlsSeenAt']-.08)
            a,b=safe_word_edges(a,high,low,high,words)
            if not low<=a<episode['controlsSeenAt']<b<=high:
                if diagnostics is not None:diagnostics.append({'shots':[e['shotIndex'] for e in group],'reason':'UNSAFE_EDGES','edges':[low,a,episode['controlsSeenAt'],b,high]})
                break
            part=_spans(catalog,a,b)
            if not part:break
            # Analysis windows are not edit cuts. Keep the whole observed kick
            # continuous, including speech crossing an artificial scene edge.
            spans.append({**part[0],'start':a,'end':b,'role':'ACTION',
                'sceneIds':list(dict.fromkeys(s['sceneId'] for s in part))})
            ranges.append({**episode,'shotStart':episode['start'],'shotEnd':episode['end'],'start':a,'end':b})
        if len(ranges)!=3:continue
        total=sum(s['end']-s['start'] for s in spans)
        if not minimum<=total<=maximum:
            if diagnostics is not None:diagnostics.append({'shots':[e['shotIndex'] for e in group],'reason':'DURATION','duration':total})
            continue
        spans[0]['role']='HOOK';spans[-1]['role']='PAYOFF'
        audio=_audio(classification);audio.update(crossfadeMs=180,edgeFadeMs=80,volume=.6)
        plan=_base(spans,asset_id=str(asset_id),kind='REACTION_GAMEPLAY',strategy='REACTION_CONTEXT',language=language,
            platform=platform,design=design,words=words,audio=audio,source_duration=duration,index=len(plans))
        plan.update(classification=classification.model_dump(mode='json'),penaltyEpisodes=ranges,
            localEpisodePlanner=VERSION,episodeSequence='THREE_CONSECUTIVE_KICKS',sourceHasBakedCaptions=True)
        plan['openingSceneEvidence']={'observed':True,'confidence':.9,'summary':'Игровой пенальти: подготовка, удар и результат'}
        plan['creationWarnings'].append('Границы игровых эпизодов определены локально. Проверьте все три удара и результаты.')
        if classification.speech_essential:plan['creationWarnings'].append('Комментарий сокращён вместе с игровыми эпизодами. Проверьте смысл и звук.')
        report=validate_timeline(plan,duration,words,features)
        if report['errors']:
            if diagnostics is not None:diagnostics.append({'shots':[e['shotIndex'] for e in group],'reason':'TIMELINE','errors':report['errors'],'segments':spans})
            continue
        plan['timelineQA']=report;plans.append(plan)
        if len(plans)>=count*3:break
    return plans


async def plan(source,catalog,words,duration,classification,features,context,*,owner,**settings):
    gate=context.get('sourceGate') or {};strategy=context.get('contentStrategy') or {}
    topic=str(strategy.get('topicDescription',strategy.get('topic_description','')))
    if (classification.content_type.value!='REACTION_GAMEPLAY' or gate.get('content_type')!='GAMEPLAY'
            or gate.get('media_kind') not in {'GAMEPLAY','MIXED'} or not gate.get('sampling_complete')
            or not re.search(r'penalt|пенальт',topic,re.I)):return None
    found=await episodes(source,catalog,duration,gate,owner)
    if len(found)<3:return None
    plans=build(found,catalog,words,duration,classification,features,**settings)
    return plans or None
