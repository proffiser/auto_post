"""Genre-specific planners inside the existing Uniqueizer; output is its shared plan contract."""
from copy import deepcopy
from collections import Counter
from itertools import permutations
from app.services.creative_content_type import STRATEGIES
from app.services.creative_timeline import validate_timeline
from app.services.creative_audio import project_words,measured_silence

SPEECH_TYPES={'NARRATIVE','TALKING_HEAD','PODCAST'}


class MontagePlanningError(ValueError):
    def __init__(self, *, kind, candidates, rejections, minimum, maximum):
        super().__init__('Недостаточно материала для выбранной длительности без обрыва речи, музыки или действия')
        self.montage_diagnostics = {
            'contentType': kind, 'candidateCount': candidates,
            'minimumSeconds': minimum, 'maximumSeconds': maximum,
            'timelineRejections': dict(rejections),
            'reason': 'TIMELINE_REJECTED' if candidates else 'NO_COMPLETE_WINDOW',
        }


def speech_strategy(classification):
    if classification.content_type.value=='MUSIC_PERFORMANCE':return False
    return classification.speech_essential or classification.content_type.value in SPEECH_TYPES


def _spans(catalog,start,end):
    spans=[]
    for scene in catalog:
        a,b=max(start,float(scene['start'])),min(end,float(scene['end']))
        if b-a>.05:
            spans.append({'sceneId':scene['scene_id'],'sceneIds':[scene['scene_id']],
                'start':round(a,3),'end':round(b,3),'role':'ACTION','cropX':float(scene.get('focusX',.5))})
    if spans:spans[0]['role']='HOOK';spans[-1]['role']='ENDING' if len(spans)>1 else 'HOOK'
    return spans


def _base(spans,*,asset_id,kind,strategy,language,platform,design,words,audio,source_duration,index):
    audio={**audio,'normalize':design.get('normalizeAudio',True),'enabled':design.get('preserveOriginalAudio',True)}
    duration=round(sum(s['end']-s['start'] for s in spans),3)
    plan={'index':index,'version':1,'assetId':asset_id,'strategy':'STORY','structure':strategy,
        'hookType':'SPOKEN_THOUGHT' if kind in SPEECH_TYPES else 'VISUAL_OPENING',
        'hookText':'','hookOptions':[],'hookSource':'pending_scene_ai','variationMode':'BALANCED',
        'pacing':'NORMAL','platform':platform,'language':language,'analysisMethod':'visual',
        'segments':spans,'sceneSequence':[{'sceneId':s['sceneId'],'assetId':asset_id,
            'startMs':round(s['start']*1000),'endMs':round(s['end']*1000),'role':s['role']} for s in spans],
        'duration':duration,'durationTargetMs':round(duration*1000),'captionStyle':design['captionStyle'],
        'subtitles':design['captionStyle']!='NONE' and bool(words),'subtitleSegments':[],
        'sourceWords':list(words),'sourceSentences':[{'start':w['start'],'end':w['end'],'text':w['word']} for w in words],
        'text':'','sourceStart':0,'sourceEnd':source_duration,'sourceScore':1,'fitMode':'contain','cropX':.5,
        'autoReframe':False,'audioStyle':'CONTINUOUS_ORIGINAL_BED' if audio['mode']=='SOURCE_BED' else 'ORIGINAL',
        'audioPlan':audio,'bannerMode':'NO_BANNER','bannerStart':4,'ctaText':design.get('cta',''),
        'planningRevision':0,'reason':'Монтаж выбран по типу исходника: '+strategy,
        'autopilotVersion':2,'contentType':kind,'editingStrategy':strategy,'designProfile':deepcopy(design),
        'creationWarnings':[]}
    timings=project_words(words,plan)
    plan['text']=' '.join(w['word'] for w in timings)
    # The legacy field remains readable, but new renderers consume exact words.
    plan['subtitleSegments']=[{'start':w['start'],'end':w['end'],'text':w['word']} for w in timings]
    return plan


def _audio(classification,*,continuous=False,start=0):
    return {'mode':'SOURCE_BED' if continuous else 'SCENE_SYNC','role':classification.audio_role,
        'sourceStart':round(start,3),'normalize':True,'preserveAmbience':True,'crossfadeMs':20,
        'edgeFadeMs':120 if classification.audio_role=='AMBIENCE' else 0,
        'confidence':classification.audio_role_confidence}


def _episode_windows(catalog,classification,duration,minimum,maximum):
    """Use complete observed episodes, never arbitrary slices to fit the duration."""
    bounds=[(0.,duration)] if minimum<=duration<=maximum else []
    for group in classification.episode_groups:
        scenes=[s for s in catalog if s['scene_id'] in group and s.get('classificationSource') in {'ai','manual'}]
        if not scenes or {s['scene_id'] for s in scenes}!=set(group):continue
        a,b=min(float(s['start']) for s in scenes),max(float(s['end']) for s in scenes)
        if 0<=a<b<=duration and minimum<=b-a<=maximum:bounds.append((a,b))
    return list(dict.fromkeys(bounds))


def plan_genre(catalog,words,duration,*,classification,features,count,minimum,maximum,asset_id,language,platform,design,
               narrative=None,source_has_captions=False,speech_checked=False):
    kind=classification.content_type.value
    if classification.confidence<.7:kind='UNKNOWN'
    if features.get('hasAudio') and not speech_checked:
        raise ValueError('Проверка речи не завершена. Монтаж остановлен, чтобы не обрезать звук')
    if speech_strategy(classification) and kind!='REACTION_GAMEPLAY':
        if narrative is None:raise ValueError('Для разговорного видео требуется проверка смыслового контекста')
        from app.services.creative_diversity import _narrative_plans
        last_error=None
        for requested in range(count,0,-1):
            try:
                plans=_narrative_plans(catalog,words,duration,count=requested,minimum=minimum,maximum=maximum,
                    asset_id=asset_id,mode='BALANCED',language=language,platform=platform,threshold=75,revision=0,
                    strategies=['STORY'],banner_available=False,caption_style=design['captionStyle'],narrative=deepcopy(narrative),
                    source_has_captions=source_has_captions,speech_checked=speech_checked)
                for p in plans:
                    p.update(autopilotVersion=2,contentType=kind,editingStrategy=STRATEGIES.get(kind,'SPEECH_CONTEXT'),
                        audioPlan=_audio(classification),designProfile=deepcopy(design),sourceWords=list(words),creationWarnings=[])
                    p['audioPlan'].update(normalize=design.get('normalizeAudio',True),enabled=design.get('preserveOriginalAudio',True))
                    first=next((s for s in catalog if s['scene_id']==p['segments'][0]['sceneId']),{})
                    p['openingSceneEvidence']={'observed':first.get('classificationSource') in {'ai','manual'},
                        'confidence':first.get('confidence',0),'summary':first.get('summary','')}
                return plans
            except ValueError as exc:last_error=exc
        raise ValueError('Не удалось сохранить законченную мысль в выбранной длительности: '+str(last_error))
    if kind=='UNKNOWN':
        if words or features.get('hasAudio') and classification.audio_role in {'DIALOGUE','MIXED','UNKNOWN'}:
            raise ValueError('Не удалось определить безопасную стратегию для речи или музыки. Нужна проверка')
        if not minimum<=duration<=maximum:raise ValueError('Тип видео не определён. Нужна ручная проверка границ')
        p=_base(_spans(catalog,0,duration),asset_id=asset_id,kind=kind,strategy='SAFE_VISUAL',language=language,
            platform=platform,design=design,words=words,audio=_audio(classification,continuous=True),source_duration=duration,index=0)
        p['creationWarnings'].append('Тип видео определён неуверенно. Сохранена исходная последовательность — проверьте результат')
        return [p]
    candidates=[]
    if kind in {'MUSIC_PERFORMANCE','LIFESTYLE_AESTHETIC','UGC'}:
        boundaries=sorted({0.,duration,*[float(t) for t in features.get('quietBoundaries',[]) if 0<t<duration]})
        if kind=='MUSIC_PERFORMANCE' or classification.audio_role in {'MUSIC','MUSIC_WITH_VOCALS'}:
            boundaries=sorted({*boundaries,*[float(t) for t in features.get('musicBoundaryProposals',[]) if 0<t<duration]})
        if classification.audio_role=='MUSIC' and features.get('beatConfidence',0)>=.2:
            boundaries=sorted({*boundaries,*features.get('instrumentalPhraseProposals',[])})
        if not features.get('hasAudio') or measured_silence(features):
            boundaries=sorted({*boundaries,*[s['start'] for s in catalog],*[s['end'] for s in catalog]})
        elif kind in {'LIFESTYLE_AESTHETIC','UGC'} and not classification.speech_essential and not words and classification.audio_role=='AMBIENCE' and classification.audio_role_confidence>=.75:
            # Wind/water/room ambience has no spoken or musical phrase to
            # complete. Use actual visual boundaries and preserve one audio bed.
            boundaries=sorted({*boundaries,*[s['start'] for s in catalog],*[s['end'] for s in catalog]})
        windows=[(a,b) for a in boundaries for b in boundaries if minimum<=b-a<=maximum+.01]
        from app.services.creative_music_boundaries import balanced_windows, interleave_window_candidates
        windows=balanced_windows(windows,duration,(minimum+maximum)/2,max(20,count*3))
        for a,b in windows:
            spans=_spans(catalog,a,b)
            audio=_audio(classification,continuous=True,start=a)
            candidates.append((spans,audio))
            # Only genuinely independent imagery can be reordered. A long
            # continuous take split into analysis windows is not independent.
            reorder=(kind=='LIFESTYLE_AESTHETIC' and classification.independent_scenes and len(spans)>=4
                and classification.audio_role in {'MUSIC','MUSIC_WITH_VOCALS','NONE'}
                and classification.audio_role_confidence>=.75 and not source_has_captions)
            if reorder:
                for shift in range(1,len(spans)):
                    rotated=deepcopy(spans[shift:]+spans[:shift])
                    for span in rotated:span['role']='ACTION'
                    rotated[0]['role']='HOOK';rotated[-1]['role']='ENDING'
                    candidates.append((rotated,dict(audio)))
        candidates=interleave_window_candidates(candidates)
    elif kind=='SATISFYING_LOOP':
        important=[s for s in catalog if s['scene_id'] in classification.important_scene_ids]
        left=min(s['start'] for s in important);right=max(s['end'] for s in important)
        # Preserve the whole observed action and its ending; only surrounding
        # setup/aftermath may be shortened.
        bounds=[*_episode_windows(catalog,classification,duration,minimum,maximum),
            (left,right),(max(0,left-1.5),min(duration,right+1.5))]
        for a,b in bounds:
            if minimum<=b-a<=maximum:
                spans=_spans(catalog,a,b);spans[-1]['role']='PAYOFF'
                candidates.append((spans,_audio(classification,continuous=True,start=a)))
    elif kind=='COMPILATION':
        if not classification.independent_scenes or not classification.episode_groups:
            raise ValueError('Не подтверждены законченные самостоятельные эпизоды для подборки')
        groups=[]
        for ids in classification.episode_groups:
            scenes=[s for s in catalog if s['scene_id'] in ids]
            if scenes:groups.append(_spans(catalog,min(s['start'] for s in scenes),max(s['end'] for s in scenes)))
        for order in permutations(range(len(groups)),min(len(groups),3)):
            spans=[deepcopy(s) for i in order for s in groups[i]]
            if minimum<=sum(s['end']-s['start'] for s in spans)<=maximum:
                spans[0]['role']='HOOK';spans[-1]['role']='ENDING';candidates.append((spans,_audio(classification)))
            if len(candidates)>=count*3:break
    elif kind=='REACTION_GAMEPLAY':
        # Keep cause/action/outcome once. A distinct reaction may open the edit,
        # but its exact interval is removed from the chronological body.
        for start,end in _episode_windows(catalog,classification,duration,minimum,maximum):
            original=_spans(catalog,start,end);original[-1]['role']='PAYOFF'
            episode=[s for s in catalog if float(s['start'])>=start and float(s['end'])<=end]
            reactions=[s for s in episode if s.get('scene_type')=='REACTION' and s.get('reaction_score',0)>=.5]
            outcomes=[s for s in episode if s.get('scene_type') in {'PAYOFF','WIN','FAIL'} and s.get('payoff_score',0)>=.5]
            for reaction in reactions:
                if any(float(w['start'])<reaction['end'] and float(w['end'])>reaction['start'] for w in words):continue
                if not any(o['scene_id']!=reaction['scene_id'] for o in outcomes):continue
                hook_end=min(reaction['end'],reaction['start']+2.5)
                body=[]
                for span in original:
                    if span['sceneId']!=reaction['scene_id']:body.append(deepcopy(span))
                    elif span['end']-hook_end>.1:body.append({**deepcopy(span),'start':hook_end})
                outcome_ids={o['scene_id'] for o in outcomes}
                for span in body:
                    span['role']='PAYOFF' if span['sceneId'] in outcome_ids else 'ACTION'
                hook={'sceneId':reaction['scene_id'],'sceneIds':[reaction['scene_id']],'start':reaction['start'],'end':hook_end,'role':'HOOK','cropX':.5}
                candidates.append(([hook,*body],_audio(classification)))
            candidates.append((original,_audio(classification,continuous=True,start=start)))
    else:raise ValueError('Для этого типа видео пока не подтверждена безопасная монтажная стратегия')
    plans=[];seen=set();rejections=Counter()
    for spans,audio in candidates:
        signature=tuple((s['start'],s['end']) for s in spans)
        if signature in seen:continue
        seen.add(signature)
        p=_base(spans,asset_id=asset_id,kind=kind,strategy=STRATEGIES[kind],language=language,platform=platform,
            design=design,words=words,audio=audio,source_duration=duration,index=len(plans))
        report=validate_timeline(p,duration,words,features)
        if report['errors']:
            rejections.update(report['errors']);continue
        p['timelineQA']=report;p['creationWarnings'].extend(report['warnings'])
        opening=next((s for s in catalog if s['scene_id']==spans[0]['sceneId']),{})
        if opening.get('scene_type') in {'REACTION','PAYOFF','WIN','FAIL'}:p['hookType']=opening['scene_type']
        p['openingSceneEvidence']={'observed':opening.get('classificationSource') in {'ai','manual'},
            'confidence':opening.get('confidence',0),'summary':opening.get('summary','')}
        p['classification']=classification.model_dump(mode='json');p['sourceHasBakedCaptions']=source_has_captions
        plans.append(p)
        if len(plans)>=min(20,max(count*3,3)):break
    if not plans:
        raise MontagePlanningError(kind=kind,candidates=len(seen),rejections=rejections,
                                   minimum=minimum,maximum=maximum)
    return plans


def finalize_genre_plans(plans,*,requested,duration,words,features,previous=(),minimum=None,maximum=None):
    """Keep verified diverse results rather than force low-quality copies to reach a count."""
    from app.services.creative_diversity import assess_diversity
    from app.services.creative_audio_phrases import proof_matches
    # Preferences order equally safe edits. A verified complete audio phrase
    # must not lose the bounded render slots to an earlier uncertain proposal.
    # Matching the measured source and exact range also rejects stale proof.
    if features.get('sourceChecksum'):
        plans=sorted(plans,key=lambda plan:not proof_matches(plan,features['sourceChecksum']))
    accepted=[];rejections=Counter()
    for plan in plans:
        errors=validate_timeline(plan,duration,words,features)['errors']
        if errors:
            rejections.update(errors);continue
        from app.services.creative_diversity import pair_similarity
        history_scores=[pair_similarity(plan,old) for old in previous if old.get('segments')]
        if any(s['opening_similarity']>85 or s['creative_similarity']>75 for s in history_scores):
            rejections.update(['План повторяет ранее созданный вариант']);continue
        candidates=[*deepcopy(accepted),plan];assess_diversity(candidates,75)
        if plan.get('similarityWarning') or plan.get('diversityErrors'):
            rejections.update(plan.get('diversityErrors') or ['Варианты слишком похожи']);continue
        accepted.append(plan)
        if len(accepted)>=requested:break
    if not accepted:
        raise MontagePlanningError(kind=plans[0].get('contentType','UNKNOWN') if plans else 'UNKNOWN',
            candidates=len(plans),rejections=rejections,
            minimum=minimum if minimum is not None else 0,
            maximum=maximum if maximum is not None else duration)
    for index,plan in enumerate(accepted):
        plan['index']=index;plan['requestedVariants']=requested;plan['actualVariants']=len(accepted)
        plan['timelineQA']=validate_timeline(plan,duration,words,features)
        if len(accepted)<requested:
            plan['creationWarnings'].append(f'Недостаточно материала для {requested} достаточно разных вариантов. Подготовлено: {len(accepted)}')
    assess_diversity(accepted,75)
    return accepted
