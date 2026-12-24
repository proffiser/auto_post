"""Deterministic fallback plans over observed source evidence; no AI or acquisition."""
import math,re
from app.services.creative_montage_strategies import _base,_audio,plan_genre,MontagePlanningError
from app.schemas.autopilot import ContentType
from app.services.creative_timeline import validate_timeline

VERSION='cached-montage-v1'
SPEECH={'NARRATIVE','TALKING_HEAD','PODCAST'}


def sports_classification(classification,catalog,*,source_gate=None):
    if classification.content_type.value!='REACTION_GAMEPLAY':return classification
    if source_gate and source_gate.get('video_analyzed') and source_gate.get('sampling_complete'):
        if source_gate.get('content_type')=='GAMEPLAY' and source_gate.get('media_kind') in {'GAMEPLAY','MIXED'}:return classification
        if source_gate.get('content_type')=='SPORTS_ACTION' and source_gate.get('media_kind')=='LIVE_ACTION':
            return classification.model_copy(update={'content_type':ContentType.SPORTS_ACTION})
    if re.search(r'gameplay|videogame|game.world|HUD|симулятор|игров\w*|видеоигр',classification.explanation,re.I):return classification
    observed=' '.join(s.get('summary','') for s in catalog if s.get('classificationSource') in {'ai','manual'})
    if re.search(r'футбол|теннис|футбольн|вратар|football|soccer|tennis',observed,re.I):
        return classification.model_copy(update={'content_type':ContentType.SPORTS_ACTION})
    return classification


def _strength(scene):
    values=[float(scene.get(k) or 0) for k in ('hook_score','payoff_score','reaction_score','motionScore','score')]
    return max(values,default=0)


def _window(at,duration,minimum,maximum):
    target=min(maximum,max(minimum,min(25,20)))
    start=max(0,min(duration-target,at-8))
    return round(start,3),round(min(duration,start+target),3)


def sports_shot_window(catalog,a,b,minimum,maximum):
    """Use measured camera cuts, not the artificial four-second analysis pieces."""
    starts={float(s['shotStart']) for s in catalog if 'shotStart' in s}
    ends={float(s['shotEnd']) for s in catalog if 'shotEnd' in s}
    before=[v for v in starts if v<=a+.001]
    if not before or not ends:return a,b
    start=max(before)
    observed_end=max([start,*[float(s['end']) for s in catalog
        if s.get('classificationSource') in {'ai','manual'} and a-.001<=float(s['start'])<b]])
    options=[v for v in ends if minimum<=v-start<=maximum and v>=observed_end-.001]
    if not options:return (a,b) if len(ends)==1 else None
    return round(start,3),round(min(options,key=lambda v:(abs(v-b),v<b)),3)


class SportsActionPlanner:
    name='SPORTS_ACTION'
    def windows(self,catalog,classification,features,duration,minimum,maximum):
        if classification.content_type.value!='SPORTS_ACTION':return []
        observed=[s for s in catalog if s.get('classificationSource') in {'ai','manual'} and float(s.get('confidence',0))>=.7]
        results=[]
        for end in sorted(observed,key=_strength,reverse=True):
            if end.get('scene_type') not in {'REACTION','PAYOFF','WIN','FAIL'}:continue
            actions=[s for s in observed if s.get('scene_type') in {'ACTION','TENSION','SETUP'} and s['start']<end['start'] and end['end']-s['start']<=maximum]
            if not actions:continue
            first=min(actions,key=lambda s:s['start'])
            a,b=float(first['start']),float(end['end'])
            if b-a<minimum:b=min(duration,a+minimum)
            if minimum<=b-a<=maximum:results.append((a,b))
        return results


class EventWindowPlanner:
    name='EVENT_WINDOW'
    def windows(self,catalog,classification,features,duration,minimum,maximum):
        events=[s for s in catalog if _strength(s)>=.5]
        windows=[]
        for scene in sorted(events,key=_strength,reverse=True):
            windows.append(_window((float(scene['start'])+float(scene['end']))/2,duration,minimum,maximum))
            if (classification.content_type.value=='SPORTS_ACTION'
                    and scene.get('classificationSource') in {'ai','manual'}):
                # Sparse representative analysis does not label every preceding
                # shot. Also try an opening at the actually observed scene.
                a=float(scene['start']);b=min(duration,a+min(maximum,max(minimum,20)))
                if b-a>=minimum:windows.append((a,b))
        return windows


class VisualFlowPlanner:
    name='VISUAL_FLOW'
    def windows(self,catalog,classification,features,duration,minimum,maximum):
        # A continuous interval preserves event order, image and source-audio continuity.
        spans=[]
        for first in sorted(catalog,key=_strength,reverse=True):
            for last in catalog:
                a,b=float(first['start']),float(last['end'])
                if minimum<=b-a<=maximum:spans.append((a,b))
        return spans


class FixedWindowFallback:
    name='FIXED_WINDOW'
    def windows(self,catalog,classification,features,duration,minimum,maximum):
        if duration<minimum:return []
        anchors=sorted(catalog,key=_strength,reverse=True)
        return [_window(float(s['start']),duration,minimum,maximum) for s in anchors] or [_window(duration/2,duration,minimum,maximum)]


def recover_plan(catalog,classification,features,words,duration,*,asset_id,minimum,maximum,
                 language='ru',platform='instagram',strategy='AUTO',previous_plans=()):
    if not math.isfinite(duration) or not 0<minimum<=maximum or duration<minimum:raise ValueError('Недостаточная длительность исходника')
    classification=sports_classification(classification,catalog)
    kind=classification.content_type.value
    # Speech and performance cannot be made safe by replacing semantic/phrase proof with a score.
    restricted=classification.speech_essential or kind in SPEECH|{'MUSIC_PERFORMANCE'}
    design={'captionStyle':'NONE','normalizeAudio':True,'preserveOriginalAudio':True,'previewHeight':960,
            'hookText':False,'cta':'','allowReplay':False,'auto_recap_text':False}
    attempts=[]
    chain=[EventWindowPlanner(),VisualFlowPlanner(),FixedWindowFallback()]
    if kind=='SPORTS_ACTION':chain.insert(0,SportsActionPlanner())
    elif strategy=='AUTO':
        # Reuse the existing content-specific local planner when its cached
        # phrase/episode evidence is sufficient, before trying generic windows.
        try:
            primary=plan_genre(catalog,words,duration,classification=classification,features=features,
                count=1,minimum=minimum,maximum=maximum,asset_id=str(asset_id),language=language,
                platform=platform,design=design,speech_checked=True)
        except ValueError:
            attempts.append({'strategy':kind,'status':'NO_VALID_WINDOW'})
        else:
            from app.services.creative_audio import MUSIC_BOUNDARY_WARNING
            for plan in primary:
                qa=validate_timeline(plan,duration,words,features)
                if qa['errors'] or kind=='MUSIC_PERFORMANCE' and MUSIC_BOUNDARY_WARNING in qa['warnings']:continue
                plan.update(recoveryFromCache=True,allow_paid_ai_calls=False,auto_recap_text=False,recapText=False,
                    captionStyle='NONE',subtitles=False,classification=classification.model_dump(mode='json'))
                plan['timelineQA']=qa
                plan['creationWarnings']=list(dict.fromkeys([*plan.get('creationWarnings',[]),*qa['warnings'],
                    'Восстановлено локально. Итоговый ролик требует проверки перед публикацией.']))
                attempts.append({'strategy':kind,'status':'PLAN_CREATED'})
                return plan,{'version':VERSION,'attempts':attempts,'geometry':'PASSED','audio':qa['status']}
            attempts.append({'strategy':kind,'status':'NO_VALID_WINDOW'})
    if strategy!='AUTO':chain=[p for p in chain if p.name==strategy]
    for planner in chain:
        if restricted:
            attempts.append({'strategy':planner.name,'status':'UNSAFE_WITHOUT_PHRASE_EVIDENCE'});continue
        for a,b in planner.windows(catalog,classification,features,duration,minimum,maximum):
            if kind=='SPORTS_ACTION':
                window=sports_shot_window(catalog,a,b,minimum,maximum)
                if window is None:continue
                a,b=window
            if not all(math.isfinite(v) for v in (a,b)) or not 0<=a<b<=duration or not minimum<=b-a<=maximum:continue
            # Keep source word boundaries intact; do not infer missing transcript.
            if any(float(w['start'])+.025<edge<float(w['end'])-.025 for w in words for edge in (a,b)):continue
            scene=next((s for s in catalog if s['start']<=a<s['end']),catalog[0])
            audio=_audio(classification,continuous=True,start=a)
            audio.update(edgeFadeMs=250,volume=.35)
            spans=[{'sceneId':scene['scene_id'],'sceneIds':[s['scene_id'] for s in catalog if s['start']<b and s['end']>a],
                    'start':round(a,3),'end':round(b,3),'role':'HOOK','cropX':.5}]
            plan=_base(spans,asset_id=str(asset_id),kind=kind,strategy=planner.name,language=language,
                platform=platform,design=design,words=words,audio=audio,source_duration=duration,index=0)
            plan.update(recoveryFromCache=True,allow_paid_ai_calls=False,auto_recap_text=False,recapText=False,
                hookSource='cached_scene_evidence',variationMode='BALANCED',captionStyle='NONE',subtitles=False,
                classification=classification.model_dump(mode='json'),sourceHasBakedCaptions=True)
            plan['continuousSourceWindow']=True
            observed=[s for s in catalog if s.get('classificationSource') in {'ai','manual'}
                and float(s.get('confidence',0))>=.7 and float(s['start'])<b and float(s['end'])>a]
            plan['sourceWindowEvidence']={'hasObservedAction':bool(observed),
                'observedSceneIds':[s['scene_id'] for s in observed],
                'startAtMeasuredCut':any(abs(float(s.get('shotStart',-1))-a)<.002 for s in catalog),
                'endAtMeasuredCut':any(abs(float(s.get('shotEnd',-1))-b)<.002 for s in catalog)}
            plan['openingSceneEvidence']={'observed':scene.get('classificationSource') in {'ai','manual'}
                and float(scene.get('confidence',0))>=.7,
                'confidence':scene.get('confidence',0),'summary':scene.get('summary','')}
            if previous_plans:
                from app.services.creative_diversity import pair_similarity
                if kind=='SPORTS_ACTION' and any(
                        max(0,min(b,float(old['segments'][-1]['end']))-max(a,float(old['segments'][0]['start'])))
                        >.25*min(b-a,float(old['duration'])) for old in previous_plans):continue
                if any((score:=pair_similarity(plan,old))['opening_similarity']>85
                       or score['creative_similarity']>75 for old in previous_plans):continue
            local=validate_timeline(plan,duration,words,features)
            if local['errors']:continue
            if kind=='SPORTS_ACTION':
                from app.services.creative_diversity import assess_diversity
                assess_diversity([plan],75)
                if plan.get('diversityErrors'):continue
            plan['timelineQA']=local
            plan['creationWarnings']=list(dict.fromkeys([*local['warnings'],
                'Восстановлено локально. Итоговый ролик требует проверки перед публикацией.']))
            attempts.append({'strategy':planner.name,'status':'PLAN_CREATED'})
            return plan,{'version':VERSION,'attempts':attempts,'geometry':'PASSED','audio':local['status']}
        attempts.append({'strategy':planner.name,'status':'NO_VALID_WINDOW'})
    error=MontagePlanningError(kind=kind,candidates=len(attempts),minimum=minimum,maximum=maximum,
        rejections={attempt['strategy']+': '+attempt['status']:1 for attempt in attempts})
    error.recovery_attempts=attempts
    raise error


def genre_with_fallback(catalog,words,duration,**kwargs):
    classification=sports_classification(kwargs['classification'],catalog)
    kwargs={**kwargs,'classification':classification}
    if classification.content_type.value!='SPORTS_ACTION':
        try:return plan_genre(catalog,words,duration,**kwargs)
        except ValueError:pass
    plans=[]
    for _ in range(kwargs['count']):
        try:
            plan,_=recover_plan(catalog,classification,kwargs['features'],words,duration,
                asset_id=kwargs['asset_id'],minimum=kwargs['minimum'],maximum=kwargs['maximum'],
                language=kwargs['language'],platform=kwargs['platform'],previous_plans=plans)
        except ValueError:
            if not plans:raise
            break
        # Keep the continuous audio/video range, while retaining real scene
        # boundaries for comparison of the selected material between variants.
        from app.services.creative_montage_strategies import _spans
        spans=_spans(catalog,plan['segments'][0]['start'],plan['segments'][-1]['end'])
        plan['segments']=spans
        plan['sceneSequence']=[{'sceneId':s['sceneId'],'assetId':str(kwargs['asset_id']),
            'startMs':round(s['start']*1000),'endMs':round(s['end']*1000),'role':s['role']} for s in spans]
        plan['index']=len(plans);plans.append(plan)
    return plans
