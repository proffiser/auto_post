"""Deterministic creative planning and a server-side diversity gate.

Timestamps always refer to the original. Strategy labels and encoder settings
never count as evidence that two edits differ.
"""
from __future__ import annotations

import math
import re
from difflib import SequenceMatcher

HOOKS = ("REACTION_FIRST", "QUESTION", "RESULT_FIRST", "STORY", "FAST_ACTION",
         "CURIOSITY", "CHALLENGE", "CONFLICT")
STRUCTURES = ("REACTION_FIRST", "QUESTION_HOOK", "RESULT_FIRST", "STORY", "FAST_CUT")
ROLES = {"HOOK", "SETUP", "ACTION", "REACTION", "TENSION", "PAYOFF", "FAIL", "WIN", "ENDING", "CTA", "FILLER"}

NARRATIVE_VERSION = 'story-continuity-v3'
OPENING_VERSION = 'source-speech-v1'


def speech_units(words, catalog, duration):
    """Sentence boundaries, rather than shot boundaries, protect original narration."""
    if not words:
        return [{'id':i+1,'start':s['start'],'end':s['end'],'text':'',
                 'sceneIds':[s['scene_id']]} for i,s in enumerate(catalog)]
    ordered=sorted((w for w in words if 0<=float(w['start'])<float(w['end'])<=duration+.05),key=lambda w:w['start'])
    groups=[];current=[]
    for w in ordered:
        current.append(w)
        if re.search(r'[.!?…][»\"\u201d\u2019)]*$',str(w['word']).strip()):
            groups.append(current);current=[]
    if current:groups.append(current)
    if len(groups)<3 and len(ordered)<=6 and sum(float(w['end'])-float(w['start']) for w in ordered)<duration*.15:
        return [{'id':i+1,'start':s['start'],'end':s['end'],'text':' '.join(w['word'] for w in ordered if s['start']<=w['start']<s['end']),
                 'sceneIds':[s['scene_id']]} for i,s in enumerate(catalog)]
    units=[]
    for i,group in enumerate(groups):
        left=float(group[0]['start']);right=float(group[-1]['end'])
        previous=float(groups[i-1][-1]['end']) if i else 0
        following=float(groups[i+1][0]['start']) if i+1<len(groups) else duration
        start=max(0,left-min(.05,max(0,(left-previous)/2)))
        end=min(duration,right+min(.08,max(0,(following-right)/2)))
        text=' '.join(str(w['word']) for w in group)
        reference=bool(i and re.search(r'(^вместо этого\b|^после этого\b|\bоб этом\b|^из них\b|^instead\b|^after that\b|^that is why\b)',text,re.I))
        units.append({'id':i+1,'start':round(start,3),'end':round(end,3),
            'text':text,'requiresPrevious':i if reference else None,
            'sceneIds':[s['scene_id'] for s in catalog if s['start']<end and s['end']>start]})
    return units


def validate_narrative(narrative):
    units={u['id']:u for u in narrative['units']}
    groups=[narrative[k] for k in ('setup_unit_ids','action_unit_ids','outcome_unit_ids','essential_unit_ids','optional_unit_ids')]
    if any(set(ids)-units.keys() for ids in groups):raise ValueError('Сюжет ссылается на неизвестную фразу')
    essential=set(narrative['essential_unit_ids'])
    if any(not narrative[k] for k in ('setup_unit_ids','action_unit_ids','outcome_unit_ids')):
        raise ValueError('Для монтажа нужны завязка, действие и настоящая развязка')
    if not set().union(*[set(ids) for ids in groups[:3]])<=essential:
        raise ValueError('Ключевые части истории не отмечены обязательными')
    if set(narrative['optional_unit_ids']) & essential:raise ValueError('Обязательная фраза не может быть необязательной')
    if min(groups[0])>=min(groups[1]) or max(groups[1])>max(groups[2]):
        raise ValueError('Нарушена причинная последовательность истории')
    dependencies={d['unit_id']:set(d['requires']) for d in narrative.get('dependencies',[])}
    for uid in units:
        if units[uid].get('requiresPrevious'):
            dependencies.setdefault(uid,set()).add(units[uid]['requiresPrevious'])
        # Original narration with unresolved references is deliberately
        # conservative: retain neighbouring context rather than invent speech.
        if uid>1 and re.search(r'\b(она|он|они|её|ее|его|их|них|she|he|they|them|her|his)\b',units[uid]['text'],re.I):
            dependencies.setdefault(uid,set()).update(range(max(1,uid-2),uid))
    for uid,requires in dependencies.items():
        if uid not in units or set(requires)-units.keys() or any(r>=uid for r in requires):
            raise ValueError(f'Некорректный предшествующий контекст фразы {uid}: {sorted(requires)}')
    def closure(ids):
        result=set(ids)
        for _ in range(len(units)):
            before=len(result)
            for uid in list(result):result.update(dependencies.get(uid,set()))
            if len(result)==before:return result
        return result
    essential=closure(essential)
    allowed=closure(essential|set(narrative['optional_unit_ids']))
    narrative['essential_unit_ids']=sorted(essential)
    narrative['optional_unit_ids']=sorted(allowed-essential)
    narrative['dependencies']=[{'unit_id':uid,'requires':sorted(requires)} for uid,requires in sorted(dependencies.items()) if uid in allowed]
    if narrative.get('max_core_duration') is not None:
        core_length=sum(units[i]['end']-units[i]['start'] for i in essential)
        if core_length>narrative['max_core_duration']:
            raise ValueError(f'Обязательное ядро занимает {core_length:.1f} с при бюджете {narrative["max_core_duration"]:.1f} с; выберите один главный конфликт и его развязку, исключив повторный пересказ и CTA')
    return narrative


def assert_narrative(plan):
    narrative=plan.get('narrative')
    if not narrative:return
    validate_narrative(narrative)
    units={u['id']:u for u in narrative['units']};selected=[];last=-1
    for i,span in enumerate(plan['segments']):
        if span.get('teaser'):
            if i!=0:
                raise ValueError('Вступление должно находиться перед основной историей')
            allowed=set(narrative['essential_unit_ids'])|set(narrative['optional_unit_ids'])
            if span.get('openingNarration')=='VISUAL_SCENE':
                proof=plan.get('visualOpeningEvidence') or {}
                captions=proof.get('captionSamples') or []
                bounds=proof.get('sceneBounds',{}).get(str(span.get('sceneId')))
                if (span.get('originalAudioVolume')!=1 or not proof.get('speechChecked')
                    or any(str(u.get('text','')).strip() for u in units.values())
                    or plan.get('openingSpeechRequired') or not bounds
                    or not bounds[0]<=span['start']<span['end']<=bounds[1]
                    or not .7<=span['end']-span['start']<=3
                    or (plan.get('sourceHasBakedCaptions') and (not captions or len(set(captions))!=1 or not captions[0]
                        or proof.get('checkedFrames',0)<4 or proof.get('framePresence',0)<.2 or not proof.get('sourceChecksum')))):
                    raise ValueError('Визуальное вступление требует завершённой проверки речи и неизменного текста в кадре')
            elif span.get('originalAudioVolume')==1:
                ids=span.get('unitIds') or []
                if (not ids or set(ids)-allowed or ids!=list(range(ids[0],ids[-1]+1))
                    or abs(span['start']-units[ids[0]]['start'])>.002
                    or abs(span['end']-units[ids[-1]]['end'])>.002):
                    raise ValueError('Речь во вступлении должна сохраняться целой фразой вместе с субтитрами')
                if (plan.get('variationMode')!='AB_TEST' and len(plan['segments'])>1
                    and ids[0]==(plan['segments'][1].get('unitIds') or [None])[0]):
                    raise ValueError('Вступление повторяет начало основной речи')
            elif (span.get('originalAudioVolume')!=0 or not .7<=span['end']-span['start']<=2.51
                  or plan.get('sourceHasBakedCaptions') or plan.get('openingSpeechRequired')):
                raise ValueError('Нельзя выключать речь во вступлении с субтитрами; пересоздайте варианты')
            covered=sum(max(0,min(span['end'],units[uid]['end'])-max(span['start'],units[uid]['start'])) for uid in allowed)
            if covered<span['end']-span['start']-.25:raise ValueError('Тизер не относится к выбранной истории')
            continue
        ids=span.get('unitIds') or []
        if not ids or ids!=sorted(ids) or set(ids)-units.keys():raise ValueError('Фрагмент не связан с целыми фразами')
        if abs(span['start']-units[ids[0]]['start'])>.002 or abs(span['end']-units[ids[-1]]['end'])>.002:
            raise ValueError('Монтаж обрезает фразу')
        if ids!=list(range(ids[0],ids[-1]+1)) or span['start']<last-.002:
            raise ValueError('Основная история перемешана или повторяется')
        last=span['end'];selected.extend(ids)
    chosen=set(selected)
    if len(chosen)!=len(selected) or not set(narrative['essential_unit_ids'])<=chosen:
        raise ValueError('Монтаж потерял обязательный контекст или развязку')
    if chosen-set(narrative['essential_unit_ids'])-set(narrative['optional_unit_ids']):
        raise ValueError('В монтаж попала посторонняя часть исходника')
    for d in narrative.get('dependencies',[]):
        if d['unit_id'] in chosen and not set(d['requires'])<=chosen:raise ValueError('Фраза потеряла необходимое объяснение')


def plan_scene_ids(plan):
    return {sid for span in plan['segments'] for sid in span.get('sceneIds',[span['sceneId']])}


def scene_catalog(scenes: list[dict], words: list[dict], duration: float) -> list[dict]:
    """Split long uncut takes too; temporal windows are explicitly disclosed."""
    boundaries = sorted({0.0, duration, *(max(0, min(duration, float(s["start"]))) for s in scenes),
                         *(max(0, min(duration, float(s["end"]))) for s in scenes)})
    result = []
    for start, end in zip(boundaries, boundaries[1:]):
        pieces = max(1, math.ceil((end - start) / 4))
        for pos in range(pieces):
            a, b = start + (end-start)*pos/pieces, start + (end-start)*(pos+1)/pieces
            if b-a < 0.35:
                continue
            transcript = " ".join(str(w.get("word", "")) for w in words
                                  if a <= float(w.get("start", 0)) < b)
            result.append({"scene_id": len(result)+1, "start": round(a, 3), "end": round(b, 3),
                           "duration": round(b-a, 3), "preview": None, "transcript": transcript,
                           "shotStart": start, "shotEnd": end,
                           "ocr": "", "scene_type": "ACTION", "score": 0.5,
                           "classificationSource": "heuristic", "boundarySource": "temporal" if pieces > 1 else "cut"})
    if result:
        result[0]["scene_type"] = "SETUP"
        result[-1]["scene_type"] = "PAYOFF"
        for scene in result[1:-1]:
            if "!" in scene["transcript"]:
                scene["scene_type"] = "REACTION"
        # This is a proposal, never a claim that the last scene is a real payoff.
    return result


def _narrative_plans(catalog,words,duration,*,count,minimum,maximum,asset_id,mode,language,platform,
                     threshold,revision,strategies,banner_available,caption_style,narrative,source_has_captions,speech_checked=False,caption_evidence=None):
    """Vary the presentation of a complete event; never shuffle its spoken body."""
    from itertools import combinations
    from app.services.creative_factory import validate_plan
    validate_narrative(narrative)
    units={u['id']:u for u in narrative['units']};core=set(narrative['essential_unit_ids'])
    optional=sorted(narrative['optional_unit_ids'])[:10]
    def closure(ids):
        result=set(ids)
        for _ in range(len(units)):
            before=len(result)
            for d in narrative.get('dependencies',[]):
                if d['unit_id'] in result:result.update(d['requires'])
            if len(result)==before:break
        return tuple(sorted(result))
    choices={closure(core|set(extra)) for size in range(len(optional)+1) for extra in combinations(optional,size)}
    def body_spans(ids):
        spans=[]
        for uid in ids:
            unit=units[uid];role='PAYOFF' if uid in narrative['outcome_unit_ids'] else 'SETUP' if uid in narrative['setup_unit_ids'] else 'ACTION'
            if spans and role==spans[-1]['role'] and uid==spans[-1]['unitIds'][-1]+1 and unit['start']-spans[-1]['end']<=.25:
                spans[-1].update(end=unit['end'],unitIds=[*spans[-1]['unitIds'],uid],
                    sceneIds=sorted(set(spans[-1]['sceneIds'])|set(unit['sceneIds'])))
                if role=='PAYOFF':spans[-1]['role']='PAYOFF'
            else:spans.append({'sceneId':unit['sceneIds'][0],'sceneIds':unit['sceneIds'],'unitIds':[uid],
                'start':unit['start'],'end':unit['end'],'role':role,'cropX':.5})
        return spans
    choices=[(ids,body_spans(ids)) for ids in sorted(choices)]
    choices=[(ids,spans) for ids,spans in choices if len(spans)<=15]
    selected=strategies or list(STRUCTURES);plans=[];used_bodies=[]
    ru=language.lower().startswith('ru')
    templates=['Посмотрите на реакцию','Что произойдёт дальше?','Вот чем всё закончилось','Как это произошло','Главные моменты истории'] if ru else [
        'Watch the reaction','What happens next?','Here is the outcome','How it happened','The key moments']
    outcome=[units[i] for i in narrative['outcome_unit_ids']]
    essential_scenes={sid for uid in core|set(narrative['optional_unit_ids']) for sid in units[uid]['sceneIds']}
    observed=[s for s in catalog if s['scene_id'] in essential_scenes and s.get('classificationSource') in {'ai','manual'}]
    if not observed:raise ValueError('Нет подтверждённых кадров ключевого события')
    # Scene summaries can copy text from neighbouring frames. Use the complete
    # Video Gate's temporal overlay observations for captions, not scene prose.
    caption_evidence=caption_evidence or {}
    caption_samples=[' '.join(str(text).casefold().split()) for text in caption_evidence.get('captionSamples',[])]
    visual_openings=bool(speech_checked and not words and not any(str(u.get('text','')).strip() for u in units.values())
        and len(observed)>=4 and all(s.get('confidence',0)>=.75 for s in observed)
        and (not source_has_captions or (bool(caption_samples) and all(caption_samples) and len(set(caption_samples))==1
            and caption_evidence.get('checkedFrames',0)>=4 and caption_evidence.get('framePresence',0)>=.2
            and bool(caption_evidence.get('sourceChecksum')))))
    visual_evidence={'speechChecked':True,'captionSamples':caption_samples,
        'checkedFrames':caption_evidence.get('checkedFrames',0),'framePresence':caption_evidence.get('framePresence',0),
        'sourceChecksum':caption_evidence.get('sourceChecksum'),
        'sceneBounds':{str(s['scene_id']):[s['start'],s['end']] for s in observed}} if visual_openings else None
    spoken_openings=not visual_openings and (source_has_captions or len(words)>6
        or sum(float(w['end'])-float(w['start']) for w in words)>=duration*.15)
    def total_length(body,length,uid=None):
        # A chronological spoken hook is already the start of this story.
        # Count it once rather than replaying the same sentence immediately.
        leading=(mode!='AB_TEST' and uid is not None and body[0]['unitIds'][0]==uid)
        return sum(s['end']-s['start'] for s in body)+(0 if leading else length)
    def teaser_pool(strategy):
        def priority(s):
            if strategy=='RESULT_FIRST':return max(0,min(s['end'],outcome[-1]['end'])-max(s['start'],outcome[-1]['start']))
            if strategy=='REACTION_FIRST':return s.get('reaction_score',0)
            if strategy=='QUESTION_HOOK':return float(s['scene_id'] in {sid for uid in narrative['action_unit_ids'] for sid in units[uid]['sceneIds']})
            return s.get('motion_score',0)+s.get('hook_score',0)
        pool=sorted(observed,key=priority,reverse=True)
        if strategy=='RESULT_FIRST':pool=[s for s in pool if priority(s)>0]
        elif strategy=='REACTION_FIRST':
            pool=[s for s in pool if s.get('reaction_score',0)>=.5 and s.get('scene_type')=='REACTION']
            climax_reactions=[s for s in pool if s['scene_id'] in narrative.get('outcome_scene_ids',[])]
            if climax_reactions:pool=climax_reactions
        if not pool:raise ValueError('Для выбранного вступления нет подтверждённой реакции или результата')
        return pool
    for index in range(count):
        requested_strategy=selected[index%len(selected)];strategy=requested_strategy
        if visual_openings:
            if strategy=='REACTION_FIRST' and not any(s.get('scene_type')=='REACTION' and s.get('reaction_score',0)>=.5 for s in observed):strategy='QUESTION_HOOK'
            if strategy=='RESULT_FIRST' and not any(s.get('scene_type') in {'PAYOFF','WIN','FAIL'} and s.get('payoff_score',0)>=.5 for s in observed):strategy='FAST_CUT'
        hook_index=STRUCTURES.index(strategy)
        teaser_enabled=mode=='AB_TEST' or strategy!='STORY'
        teaser_length=1.5 if mode=='AB_TEST' else (1.35,1.7,2.05,0,1.1)[hook_index]
        if visual_openings and mode!='AB_TEST' and teaser_enabled:teaser_length=(1.05,1.35,2.4,1.7,2.65)[index%5]
        target=(minimum+maximum)/2 if mode=='AB_TEST' else minimum+(maximum-minimum)*(.55,.85,1.,.7,.25)[hook_index]
        if mode!='AB_TEST':target=min(maximum,target+(revision%3)*.65)
        opening=None
        pool=teaser_pool(strategy) if teaser_enabled else []
        if teaser_enabled and spoken_openings:
            # A moving baked caption cannot be separated from its spoken word.
            # Pick a complete utterance, not a muted arbitrary 1-3 second crop.
            candidates=[]
            for uid in sorted(core|set(narrative['optional_unit_ids'])):
                unit=units[uid];length=unit['end']-unit['start']
                if not str(unit.get('text','')).strip() or not .35<=length<=6:continue
                if any(abs(unit['start']-p['segments'][0]['start'])<.7 for p in plans):continue
                if mode=='AB_TEST' and plans and abs(length-plans[0]['teaserDuration'])>.002:continue
                matching=[(rank,s) for rank,s in enumerate(pool) if s['start']<unit['end'] and s['end']>unit['start']]
                if not matching:continue
                if strategy=='RESULT_FIRST' and uid not in narrative['outcome_unit_ids']:continue
                if strategy=='QUESTION_HOOK' and uid not in narrative['action_unit_ids']:continue
                rank,scene=min(matching,key=lambda pair:(pair[0],abs(unit['start']-pair[1]['start'])))
                fits=any(minimum+.15<=total_length(body,length,uid)<=maximum-.02 for _,body in choices)
                if not fits:continue
                reserve_result=int(strategy=='REACTION_FIRST' and uid in narrative['outcome_unit_ids'])
                candidates.append(((reserve_result,rank,abs(unit['start']-scene['start']),uid),unit,scene))
            if not candidates:
                raise ValueError('Недостаточно разных целых фраз для вступлений со звуком. Увеличьте длительность или выберите другой формат')
            _,unit,scene=min(candidates,key=lambda value:value[0]);teaser_length=unit['end']-unit['start']
            opening={'sceneId':scene['scene_id'],'sceneIds':list(unit['sceneIds']),'unitIds':[unit['id']],
                'start':unit['start'],'end':unit['end'],'role':'HOOK','cropX':.5,
                'teaser':True,'originalAudioVolume':1,'openingNarration':'SOURCE_SENTENCE'}
        opening_uid=opening['unitIds'][0] if opening else None
        eligible=[(ids,spans) for ids,spans in choices
            if minimum+.15<=total_length(spans,teaser_length,opening_uid)<=maximum-.02]
        if not eligible:raise ValueError('Сюжет не помещается целиком в заданную длительность. Увеличьте максимум; обязательные фразы не обрезаются')
        ids,body=min(eligible,key=lambda pair:abs(total_length(pair[1],teaser_length,opening_uid)-target)
            +(0 if mode=='AB_TEST' else used_bodies.count(pair[0])*5))
        used_bodies.append(ids);spans=[{**s,'unitIds':list(s['unitIds']),'sceneIds':list(s['sceneIds'])} for s in body]
        if teaser_enabled and not spoken_openings:
            for attempt in range(len(pool)*4):
                scene=pool[(attempt+revision)%len(pool)]
                base=scene['start']
                if strategy=='RESULT_FIRST':base=min(scene['end']-teaser_length,max(base,outcome[-1]['start']-.3))
                start=base+(.75*(attempt//len(pool)))
                end=min(scene['end'],start+teaser_length)
                if end-start<teaser_length-.001:continue
                if any(float(w['start'])<end and float(w['end'])>start for w in words):continue
                if any(abs(start-p['segments'][0]['start'])<.7 for p in plans):continue
                opening={'sceneId':scene['scene_id'],'sceneIds':[scene['scene_id']],
                    'start':round(start,3),'end':round(end,3),'role':'HOOK','cropX':.5,
                    'teaser':True,'originalAudioVolume':1 if visual_openings else 0,
                    **({'openingNarration':'VISUAL_SCENE'} if visual_openings else {})}
                break
            if opening is None:raise ValueError('Недостаточно разных осмысленных вступлений')
        if opening and mode!='AB_TEST' and opening_uid==spans[0]['unitIds'][0]:
            rest=spans[0]['unitIds'][1:]
            if rest:
                spans[0].update(start=units[rest[0]]['start'],unitIds=rest,
                    sceneId=units[rest[0]]['sceneIds'][0],
                    sceneIds=sorted({sid for uid in rest for sid in units[uid]['sceneIds']}))
            else:spans.pop(0)
            opening.pop('teaser')
        if opening:spans.insert(0,opening)
        else:spans[0]['role']='HOOK'
        actual=round(sum(s['end']-s['start'] for s in spans),3)
        captions=[];cursor=0
        for span in spans:
            length=span['end']-span['start']
            if not span.get('teaser') or span.get('originalAudioVolume')==1:
                speech=[w for w in words if span['start']<=float(w['start']) and float(w['end'])<=span['end']]
                if speech:captions.append({'start':cursor,'end':cursor+length,'text':' '.join(w['word'] for w in speech)})
            cursor+=length
        style=caption_style
        if mode=='MAX_DIVERSITY' and caption_style!='NONE':
            styles=list(dict.fromkeys([caption_style,'BOLD','MINIMAL','HIGHLIGHT','MEME','KARAOKE']))
            style=styles[index%len(styles)]
        teaser_duration=spans[0]['end']-spans[0]['start'] if spans[0].get('teaser') else 0
        hook_text=templates[hook_index]
        if visual_openings:
            visual_hooks=['Что вы замечаете первым?','Самые выразительные моменты','Какое настроение у этого момента?','Посмотрим с самого начала','Несколько кадров — целая атмосфера'] if ru else ['What catches your eye first?','The most striking moments','What mood does this moment create?','Let us start at the beginning','A few scenes, a whole atmosphere']
            hook_text=visual_hooks[index%len(visual_hooks)]
        plan={'index':index,'version':1,'assetId':asset_id,'strategy':strategy,'structure':strategy,
            'hookType':('REACTION_FIRST','QUESTION','RESULT_FIRST','STORY','FAST_ACTION')[hook_index],
            'hookText':hook_text,'hookOptions':[hook_text],'hookSource':'template',
            'variationMode':mode,'controlledVariable':'hook' if mode=='AB_TEST' else None,
            'pacing':'NORMAL' if mode=='AB_TEST' else 'SUSPENSE' if strategy=='STORY' else 'FAST',
            'platform':platform,'language':language,'analysisMethod':'speech' if words else 'visual',
            'segments':spans,'sceneSequence':[{'sceneId':s['sceneId'],'assetId':asset_id,
                'startMs':round(s['start']*1000),'endMs':round(s['end']*1000),'role':s['role']} for s in spans],
            'duration':actual,'durationTargetMs':round(actual*1000),'captionStyle':style,
            'subtitles':bool(captions) and style!='NONE' and not source_has_captions,'subtitleSegments':captions,
            'sourceSentences':[{'start':u['start'],'end':u['end'],'text':u['text']} for u in units.values()],
            'text':' '.join(units[i]['text'] for i in ids),'sourceStart':0,'sourceEnd':duration,
            'sourceScore':1,'fitMode':'contain','cropX':.5,'autoReframe':False,'audioStyle':'ORIGINAL',
            'bannerMode':'LATE_BANNER' if banner_available and mode!='AB_TEST' and index%2 else 'NO_BANNER',
            'bannerStart':4 if mode=='AB_TEST' else round(4+index,2),'ctaText':'','openingPreview':None,'similarityThreshold':threshold,
            'planningRevision':revision,'narrative':narrative,'narrativeVersion':NARRATIVE_VERSION,
            'selectedUnitIds':list(ids),'teaserDuration':round(teaser_duration,3),
            'sourceHasBakedCaptions':bool(source_has_captions),
            'requestedStrategy':requested_strategy,'strategyAdapted':strategy!=requested_strategy,
            'visualOpeningEvidence':visual_evidence,
            'openingSpeechRequired':bool(spoken_openings),
            'openingVersion':'visual-source-v1' if visual_openings else OPENING_VERSION,
            'leadingSpeechDeduplicated':bool(opening and not opening.get('teaser')),
            'reason':'Сохранён сюжет: '+narrative['story']+('. Основная визуальная история идёт по порядку; исходный звук сохранён.' if visual_openings else '. Основная речь идёт по порядку, целыми фразами.')}
        assert_narrative(plan);validate_plan(plan,duration,minimum,maximum);plans.append(plan)
    assess_diversity(plans,threshold)
    for plan in plans:assert_renderable(plan,plans,threshold)
    return plans


def _samples(plan: dict, *, opening: bool = False, count: int = 60) -> list[float]:
    spans = plan.get("segments") or []
    length = sum(float(s["end"])-float(s["start"]) for s in spans)
    sample_length = min(3, length) if opening else length
    result = []
    for index in range(count):
        cursor = sample_length * (index+0.5)/count
        for span in spans:
            size = float(span["end"])-float(span["start"])
            if cursor < size:
                result.append(float(span["start"])+cursor)
                break
            cursor -= size
    return result


def _coverage(plan: dict) -> list[tuple[float, float]]:
    merged: list[list[float]] = []
    for a, b in sorted((float(s["start"]), float(s["end"])) for s in plan.get("segments") or []):
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(b, merged[-1][1])
        else:
            merged.append([a, b])
    return merged


def pair_similarity(first: dict, second: dict) -> dict:
    def temporal(opening=False):
        a, b = _samples(first, opening=opening), _samples(second, opening=opening)
        return sum(abs(x-y) < 0.35 for x, y in zip(a, b))/max(1, len(a), len(b))
    left, right = _coverage(first), _coverage(second)
    overlap = sum(max(0, min(b,d)-max(a,c)) for a,b in left for c,d in right)
    total_left, total_right = sum(b-a for a,b in left), sum(b-a for a,b in right)
    scene = overlap/max(0.01, total_left+total_right-overlap)
    dl = sum(s["end"]-s["start"] for s in first.get("segments", []))
    dr = sum(s["end"]-s["start"] for s in second.get("segments", []))
    duration = min(dl,dr)/max(.01,dl,dr)
    text = SequenceMatcher(None, str(first.get("hookText", "")).casefold(),
                           str(second.get("hookText", "")).casefold()).ratio()
    audio = float(first.get("audioStyle", "ORIGINAL") == second.get("audioStyle", "ORIGINAL"))
    opening, timeline = temporal(True), temporal()
    score = .35*opening + .25*timeline + .15*scene + .1*duration + .1*text + .05*audio
    return {"opening_similarity": round(opening*100, 1), "timeline_similarity": round(timeline*100, 1),
            "scene_similarity": round(scene*100, 1), "duration_similarity": round(duration*100, 1),
            "text_similarity": round(text*100, 1), "audio_similarity": round(audio*100, 1),
            "creative_similarity": round(score*100, 1), "sameOpening": opening >= .95}


def assess_diversity(plans: list[dict], threshold: float = 75) -> None:
    for p in plans:
        p.update(similarityWarning=False, similarTo=[], similarityScores=[], maxSimilarity=0,
                 diversityStatus="PASS", diversityErrors=[])
    live = [p for p in plans if not p.get("rejected")]
    for i, first in enumerate(live):
        for second in live[i+1:]:
            metrics = pair_similarity(first, second)
            controlled = first.get("variationMode") == second.get("variationMode") == "AB_TEST"
            def body(p):
                return [(s["start"],s["end"]) for s in p.get("segments",[])[1:]]
            def duration(p):
                return sum(float(s["end"])-float(s["start"]) for s in p.get("segments",[]))
            differences = []
            if body(first) != body(second): differences.append("scene_sequence")
            body_scene_similarity = pair_similarity({"segments":first.get("segments",[])[1:]},{"segments":second.get("segments",[])[1:]})["scene_similarity"]
            # Rotating the same footage changes which scene is called the hook,
            # not the selected material. Keep the legacy hook-test contract.
            same_footage = (first.get('autopilotVersion') == second.get('autopilotVersion') == 2
                and metrics['scene_similarity'] >= 90)
            if body_scene_similarity < 90 and not same_footage:
                differences.append("scene_set")
            if abs(duration(first)-duration(second)) >= 1: differences.append("duration")
            # Labels and disabled layers do not count as rendered differences.
            for key in ("hookText","audioStyle","ctaText"):
                if first.get(key) != second.get(key): differences.append(key)
            if (first.get("subtitles") or second.get("subtitles")) and first.get("captionStyle") != second.get("captionStyle"):
                differences.append("captionStyle")
            if first.get("bannerMode","NO_BANNER") != "NO_BANNER" or second.get("bannerMode","NO_BANNER") != "NO_BANNER":
                for key in ("bannerMode","bannerStart"):
                    if first.get(key) != second.get(key): differences.append(key)
            metrics["creativeDifferences"] = differences
            # High body similarity is intentional only in a controlled hook test.
            too_close = metrics["sameOpening"] or metrics['opening_similarity']>85 or (not controlled and metrics["creative_similarity"] > threshold)
            for p, other in ((first,second),(second,first)):
                p["similarityScores"].append({"variantIndex": other["index"], **metrics})
                p["maxSimilarity"] = max(p["maxSimilarity"], metrics["creative_similarity"])
                if too_close:
                    p["similarityWarning"] = True
                    p["similarTo"].append(other["index"])
                    p["diversityStatus"] = "TOO_SIMILAR"
                if p.get("variationMode") and not controlled and len(differences) < 2:
                    p["diversityErrors"].append(f"V{other['index']+1}: нужны ещё минимум два содержательных изменения")
                if controlled and (body(first) != body(second) or abs(duration(first)-duration(second)) > .05 or any(first.get(k) != second.get(k) for k in ("pacing","captionStyle","audioStyle","ctaText","bannerMode","bannerStart","fitMode","cropX","autoReframe"))):
                    p["diversityErrors"].append("A/B TEST: основная часть и остальные параметры должны совпадать")
    for p in live:
        proposed_sport=(p.get('autopilotVersion')==2 and p.get('contentType')=='SPORTS_ACTION'
            and p.get('continuousSourceWindow') is True
            and (p.get('sourceWindowEvidence') or {}).get('hasObservedAction') is True)
        visual_hook=p.get('autopilotVersion')==2 and ((p.get('openingSceneEvidence') or {}).get('observed') or proposed_sport)
        if p.get("variationMode") and not str(p.get("hookText") or "").strip() and not visual_hook:
            p["diversityErrors"].append("Добавьте hook, соответствующий исходнику")
        continuous_sport=(p.get('autopilotVersion')==2 and p.get('contentType')=='SPORTS_ACTION'
            and p.get('continuousSourceWindow') is True
            and (p.get('audioPlan') or {}).get('mode')=='SOURCE_BED')
        if p.get("variationMode") and len(p.get("segments") or []) < 2 and not continuous_sport:
            p["diversityErrors"].append("Нужен монтаж из нескольких сцен")
        payoff_required=p.get('autopilotVersion')!=2 or p.get('contentType') in {'NARRATIVE','REACTION_GAMEPLAY','SATISFYING_LOOP','TALKING_HEAD','PODCAST'}
        if p.get("variationMode") and payoff_required and not any(s.get("role") == "PAYOFF" for s in p.get("segments") or []):
            p["diversityErrors"].append("В монтаже отсутствует payoff")
        if p["diversityErrors"]:
            p["diversityStatus"] = "INVALID"


def assert_renderable(plan: dict, plans: list[dict], threshold: float = 75) -> None:
    if plan.get('autopilotVersion')==2:
        from app.services.creative_timeline import require_timeline
        require_timeline(plan,float(plan['sourceEnd']),plan.get('sourceWords',[]))
    assert_narrative(plan)
    assess_diversity(plans, threshold)
    current = next((p for p in plans if p["index"] == plan["index"]), plan)
    if current.get("similarityWarning"):
        raise ValueError("TOO_SIMILAR: измените начало или пересоберите похожие варианты")
    if current.get("diversityErrors"):
        raise ValueError("; ".join(current["diversityErrors"]))


def _span(scene: dict, length: float, role: str, *, offset: float = 0) -> dict:
    a = min(float(scene["end"])-.3, float(scene["start"])+offset)
    b = min(float(scene["end"]), a+length)
    return {"sceneId": scene["scene_id"], "start": round(a,3), "end": round(b,3), "role": role}


def semantic_window(catalog, minimum, maximum):
    """Choose context around an observed outcome, not unrelated distant scenes."""
    observed = [s for s in catalog if s.get("classificationSource") == "ai"
        and s.get("confidence",0) >= .55 and s.get("scene_type") not in {"FILLER","ENDING","CTA"}]
    outcomes = [s for s in observed if s.get("scene_type") in {"PAYOFF","WIN","FAIL"} and s.get("payoff_score",0)>=.5]
    if not outcomes:
        raise ValueError("ИИ не нашёл подтверждённую развязку. Нужна ручная разметка или другой ролик")
    for anchor in sorted(outcomes,key=lambda s:s["payoff_score"]*s["confidence"],reverse=True):
        nearby = sorted([s for s in observed if anchor["start"]-max(30,maximum*2)<=s["start"]<=anchor["end"]+12],key=lambda s:s["start"])
        # Reject disconnected samples: they cannot establish one continuous event.
        group=[]
        for s in nearby:
            if group and s["start"]-group[-1]["end"]>8:
                if any(v["scene_id"]==anchor["scene_id"] for v in group):break
                group=[]
            group.append(s)
        if len(group)>=4 and sum(s["duration"] for s in group)>=minimum+4:
            return group,anchor
    raise ValueError("ИИ нашёл развязку, но недостаточно связанного контекста для разных монтажей")


def build_diverse_plans(catalog: list[dict], words: list[dict], duration: float, *, count: int,
                        minimum: float, maximum: float, asset_id: str, mode: str = "MAX_DIVERSITY",
                        language: str = "auto", platform: str = "tiktok", threshold: float = 75,
                        revision: int = 0, strategies: list[str] | None = None,
                        banner_available: bool = False, caption_style: str = "BOLD", semantic: bool = False,
                        narrative: dict | None = None, source_has_captions: bool = False,speech_checked: bool = False,
                        caption_evidence: dict | None = None) -> list[dict]:
    """Plan five distinct interpretations of one event, without random transforms."""
    if mode not in {"AB_TEST", "BALANCED", "MAX_DIVERSITY"} or not 5 <= count <= 20:
        raise ValueError("Неверный режим или количество вариантов")
    # A short teaser may precede the complete story, reusing source frames.
    # Segment bounds still stay inside the source; total length uses the request.
    maximum = min(maximum, duration) if narrative is None else maximum
    if minimum < 10 or maximum < minimum or len(catalog) < 4:
        raise ValueError("Для разных монтажей нужны минимум 4 сцены и 10 секунд исходника")
    if mode != "AB_TEST" and maximum-minimum < 2:
        raise ValueError("Расширьте диапазон длительности минимум на 2 секунды")
    if narrative is not None:
        return _narrative_plans(catalog,words,duration,count=count,minimum=minimum,maximum=maximum,
            asset_id=asset_id,mode=mode,language=language,platform=platform,threshold=threshold,
            revision=revision,strategies=strategies,banner_available=banner_available,
            caption_style=caption_style,narrative=narrative,source_has_captions=source_has_captions,speech_checked=speech_checked,
            caption_evidence=caption_evidence)
    semantic_anchor = None
    if semantic:
        catalog,semantic_anchor=semantic_window(catalog,minimum,maximum)
        maximum=min(maximum,sum(s["duration"] for s in catalog)-.5)
    selected = strategies or list(STRUCTURES)
    if len(set(selected)) < 3:
        raise ValueError("Выберите минимум три типа вступления")
    ru = language.lower().startswith("ru") or (language == "auto" and any(re.search(r"[А-Яа-я]", str(w.get("word",""))) for w in words))
    hooks = (["Посмотрите на реакцию", "Что вы заметили первым?", "Сначала результат. Теперь — как это было", "Посмотрим с самого начала", "Всё главное за несколько секунд",
              "Что происходит в этом моменте?", "Попробуйте заметить детали", "Посмотрите на это с другой стороны"] if ru else
             ["Watch the reaction", "What did you notice first?", "The result first. Now see how it happened", "Let's start at the beginning", "The key moments in seconds",
              "What happens in this moment?", "Can you spot the details?", "Look at this from another angle"])
    payoff = semantic_anchor or next((s for s in reversed(catalog) if s["scene_type"] in {"PAYOFF", "WIN", "FAIL"}), catalog[-1])
    reactions = [s for s in catalog if s["scene_type"]=="REACTION" and (not semantic or s.get("reaction_score",0)>=.5)]
    reaction = max(reactions,key=lambda s:s.get("reaction_score",s.get("score",0))) if reactions else catalog[max(1,len(catalog)//2)]
    result = []
    for index in range(count):
        strategy = selected[index % len(selected)]
        adapted = semantic and strategy == "REACTION_FIRST" and not reactions
        if adapted: strategy = "QUESTION_HOOK"
        hook_idx = STRUCTURES.index(strategy)
        opening_pool = sorted(catalog,key=lambda s:s.get("hook_score",0),reverse=True) if semantic else catalog
        opening_scene = reaction if strategy == "REACTION_FIRST" else payoff if strategy == "RESULT_FIRST" else opening_pool[(index+revision) % max(1,len(catalog)-1)]
        # Distinct source openings, including when semantic anchors coincide.
        for attempt in range(len(catalog)*5):
            offset = .8*((index//len(selected)+revision+attempt//len(catalog)) % 4)
            opening = _span(opening_scene, 1.4+(index%3)*.3, "HOOK", offset=offset)
            if all(abs(opening["start"]-p["segments"][0]["start"]) >= .7 for p in result):
                break
            opening_scene = catalog[(catalog.index(opening_scene)+1) % len(catalog)]
        # Never call an unverified scene an observed reaction.
        hook = hooks[hook_idx]
        if strategy == "REACTION_FIRST" and opening_scene.get("classificationSource") not in {"ai","manual"}:
            hook = "Начнём с этого момента" if ru else "Start with this moment"
        if strategy == "RESULT_FIRST" and opening_scene.get("classificationSource") not in {"ai","manual"}:
            hook = "Сначала финальный момент" if ru else "The final moment first"
        if index >= 5:
            hook = hooks[index % len(hooks)]
        target = (minimum+maximum)/2 if mode == "AB_TEST" else minimum+.9+(maximum-minimum-1)*((index*2+revision)%5)/4
        if mode == "BALANCED":
            pacing = "FAST" if index%2 == 0 else "NORMAL"
        else:
            pacing = ("FAST", "NORMAL", "FAST", "SUSPENSE", "FAST")[index%5]
        clip_size = {"FAST":2.5, "NORMAL":4.0, "SUSPENSE":5.0}[pacing]
        if mode == "AB_TEST":
            opening["end"] = round(opening["start"]+min(1.4,opening_scene["end"]-opening["start"]),3)
            clip_size, pacing = 4.0, "NORMAL"
        body_pool = list(catalog)
        if mode != "AB_TEST":
            if strategy == "REACTION_FIRST": body_pool = catalog[:max(2,len(catalog)-1)]
            elif strategy == "RESULT_FIRST": body_pool = catalog[:-1]
            elif strategy == "FAST_CUT": body_pool = catalog[::2]+catalog[1::2]
            elif strategy == "QUESTION_HOOK": body_pool = catalog[1::2]+catalog[::2]
        if semantic:
            if strategy in {"STORY","REACTION_FIRST","RESULT_FIRST"}:body_pool=sorted(catalog,key=lambda s:s["start"])
            elif strategy=="FAST_CUT":body_pool=sorted(catalog,key=lambda s:(s.get("hook_score",0)+s.get("motion_score",0)),reverse=True)
        spans = [opening]
        # Keep a final payoff; ensure the minimum survives the shared 50ms joins.
        target = min(maximum, max(target, minimum+.9))
        payoff_length = min(3.2, payoff["duration"])
        remaining = target-(opening["end"]-opening["start"])-payoff_length
        if mode == "AB_TEST":
            remaining = target-1.4-payoff_length
        cursor = 0
        used = set()
        while remaining > .25 and cursor < len(body_pool) and len(spans) < 15:
            s = body_pool[(cursor+(revision if mode != "AB_TEST" else 0)) % len(body_pool)]
            cursor += 1
            if s["scene_id"] in used:
                continue
            used.add(s["scene_id"])
            role = "TENSION" if pacing == "SUSPENSE" and cursor > 2 else "SETUP" if cursor == 1 else "ACTION"
            span = _span(s, min(clip_size,remaining), role)
            if span["end"]-span["start"] > .25:
                spans.append(span)
                remaining -= span["end"]-span["start"]
        # A short source may need longer shots. Extend existing shots instead of
        # looping the same source scenes or padding with duplicate footage.
        if remaining > .01:
            for span in spans[1:]:
                scene = next(s for s in catalog if s["scene_id"] == span["sceneId"])
                extra = min(remaining, scene["end"]-span["end"])
                span["end"] = round(span["end"]+extra,3)
                remaining -= extra
                if remaining <= .01: break
        spans.append(_span(payoff,payoff_length,"PAYOFF"))
        for span in spans:
            original = next(s for s in catalog if s["scene_id"] == span["sceneId"])
            span["cropX"] = float(original.get("focusX",.5))
        actual = round(sum(s["end"]-s["start"] for s in spans),3)
        captions = []
        timeline = 0.0
        for span in spans:
            speech = [w for w in words if span["start"] <= float(w.get("start",0)) and float(w.get("end",0)) <= span["end"]]
            if speech:
                captions.append({"start":timeline, "end":timeline+span["end"]-span["start"], "text":" ".join(w["word"] for w in speech)})
            timeline += span["end"]-span["start"]
        styles = list(dict.fromkeys([caption_style,"BOLD","MINIMAL","HIGHLIGHT","MEME","KARAOKE"]))
        style = caption_style if mode in {"AB_TEST","BALANCED"} or caption_style == "NONE" else styles[index % len(styles)]
        banner = "NO_BANNER" if not banner_available or mode == "AB_TEST" else ("NO_BANNER","LATE_BANNER","END_CARD","STATIC_TOP","DYNAMIC")[index%5]
        sequence = [{"sceneId":s["sceneId"], "assetId":asset_id, "startMs":round(s["start"]*1000),"endMs":round(s["end"]*1000),"role":s["role"]} for s in spans]
        result.append({"index":index,"version":1,"assetId":asset_id,"strategy":strategy,
                       "hookType":HOOKS[index%len(HOOKS)] if index>=5 else ("REACTION_FIRST","QUESTION","RESULT_FIRST","STORY","FAST_ACTION")[hook_idx],
                       "structure":"LINEAR" if mode == "AB_TEST" else strategy, "hookText":hook,"hookOptions":[hook],"hookSource":"template",
                       "variationMode":mode,"controlledVariable":"hook" if mode == "AB_TEST" else None,
                       "pacing":pacing,"platform":platform,"language":language,"analysisMethod":"speech" if words else "visual",
                       "segments":spans,"sceneSequence":sequence,"duration":actual,"durationTargetMs":round(actual*1000),
                       "captionStyle":style,"subtitles":bool(captions) and style != "NONE","subtitleSegments":captions,
                       "sourceSentences":[{"start":float(w["start"]),"end":float(w["end"]),"text":w["word"]} for w in words],
                       "text":" ".join(w["word"] for w in words)[:1000],"sourceStart":0,"sourceEnd":duration,
                       "sourceScore":opening_scene.get("score",.5),"fitMode":"contain","cropX":.5,"autoReframe":False,
                       "audioStyle":"ORIGINAL","bannerMode":banner,"bannerStart":3 if mode == "AB_TEST" else round(3+index*1.1,2),"ctaText":"",
                       "openingPreview":opening_scene.get("preview"),"similarityThreshold":threshold,
                       "planningRevision":revision,"reason":("ИИ: "+payoff.get("summary","")+". " if semantic else "")
                       + ("Реакция не подтверждена: выбран вопрос. " if adapted else "")
                       + f"{strategy}: начало из {opening['start']:.2f} сек; темп {pacing}; целевая длительность {target:.1f} сек. "
                       + (opening_scene.get("reason") or "Роли сцен предварительные; проверьте реакцию и развязку.")})
    assess_diversity(result,threshold)
    from app.services.creative_factory import validate_plan
    for plan in result:
        try:
            validate_plan(plan,duration,minimum,maximum)
        except ValueError as exc:
            raise ValueError("Не хватает материала для монтажей в указанном диапазоне. Уменьшите минимум или выберите более длинный исходник") from exc
    return result
