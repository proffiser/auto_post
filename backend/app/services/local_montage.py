"""Local type-specific plans from an already verified source. No AI transport is reachable."""
from app.schemas.autopilot import ContentType
from app.services.creative_content_type import ContentClassification
from app.services.cached_montage_planners import genre_with_fallback
from app.services.creative_audio import analyze_audio
from app.services.creative_timeline import validate_timeline
from app.services.ai_cache import AnalysisCache,file_checksum

TYPES={'REACTION':'REACTION_GAMEPLAY','GAMEPLAY':'REACTION_GAMEPLAY','SPORTS_ACTION':'SPORTS_ACTION',
 'LIFESTYLE':'LIFESTYLE_AESTHETIC','MUSIC':'MUSIC_PERFORMANCE','SATISFYING':'SATISFYING_LOOP',
 'STORY':'NARRATIVE','PODCAST':'PODCAST','UGC':'UGC','COMPILATION':'COMPILATION'}


async def generate(source,catalog,words,duration,asset_id,owner,payload,*,speech_checked,has_audio,step):
    from app.services.ai_policy import scoped_context
    from app.services.creative_design import apply_design
    from app.services.creative_montage_strategies import finalize_genre_plans
    context=payload['autopilot'];gate=context.get('sourceGate') or {};checksum=await file_checksum(source)
    if not gate.get('video_analyzed') or gate.get('checksum')!=checksum:
        raise ValueError('Не найдена сохранённая проверка этого исходника. Повторный платный анализ не запускается.')
    from app.services.ai_policy import digest
    plan_cache=AnalysisCache('local_variant_plans','local-plan-v1',owner=owner)
    plan_key={'checksum':checksum,'gate_version':gate.get('analysis_version'),
        'gate_policy':{k:gate.get(k) for k in ('content_type','media_kind','has_payoff','framing','overlays','main_subject_boxes','scene_observations')},
        'settings':{k:payload.get(k) for k in ('count','minSeconds','maxSeconds','language','platform','sourceHasBakedCaptions')},
        'design':context.get('design'),'previous':context.get('previousPlans',[]),'campaign':payload.get('campaignRules')}
    saved=await plan_cache.get(plan_key)
    if saved:
        for plan in saved['plans']:
            plan['productionOperationId']=payload.get('productionOperationId');plan['assetId']=str(asset_id)
            for scene in plan.get('sceneSequence',[]):scene['assetId']=str(asset_id)
            for span in plan.get('segments',[]):
                if 'assetId' in span:span['assetId']=str(asset_id)
        return saved['plans'],saved['facts']
    from app.services.resource_processing import claim
    planning_event,admitted=await claim(payload.get('productionOperationId'),'LOCAL_ANALYSIS',{'planner_attempts':1},
        key='local-plan:'+digest(plan_key))
    if not admitted:raise ValueError('Этот подбор монтажа уже запускался. Повтор остановлен до проверки результата.')
    cache=AnalysisCache('source_local_facts','local-audio-facts-v1',owner=owner)
    key={'source_checksum':checksum,'analysis_version':'local-audio-v1'}
    features=await cache.get(key)
    if features is None:
        features=await analyze_audio(source,words,duration,has_audio)
        await cache.put(key,features)
    kind=TYPES.get(gate.get('content_type'),'UNKNOWN')
    if not catalog:raise ValueError('Не сохранены границы сцен для локального монтажа.')
    for evidence in gate.get('scene_observations',[]):
        scene=next((s for s in catalog if s['start']<=evidence['timestamp']<s['end']),None)
        if scene and evidence['confidence']>=.7:
            scene.update(scene_type=evidence['scene_type'],confidence=evidence['confidence'],classificationSource='ai',
                summary='Наблюдение сохранённого Video Gate',hook_score=gate.get('hook_score',0)/100,
                payoff_score=1. if evidence['scene_type']=='PAYOFF' else 0.)
    groups=[]
    for ending in catalog:
        if ending.get('classificationSource') not in {'ai','manual'} or ending.get('scene_type') not in {'PAYOFF','WIN','FAIL'}:continue
        starts=[s for s in catalog if s.get('classificationSource') in {'ai','manual'} and s.get('scene_type') in {'SETUP','ACTION','TENSION'}
            and s['start']<ending['start'] and float(payload['minSeconds'])<=ending['end']-s['start']<=float(payload['maxSeconds'])]
        if starts:
            first=min(starts,key=lambda s:s['start'])
            groups.append([s['scene_id'] for s in catalog if s.get('classificationSource') in {'ai','manual'}
                and first['start']<=s['start']<=ending['start']])
    classification=ContentClassification(content_type=ContentType(kind),confidence=.8 if kind!='UNKNOWN' else .4,
        audio_role='DIALOGUE' if words and kind in {'NARRATIVE','PODCAST','TALKING_HEAD','UGC'} else 'AMBIENCE' if has_audio else 'NONE',
        audio_role_confidence=.6,speech_essential=bool(words and kind in {'NARRATIVE','PODCAST','TALKING_HEAD','UGC'}),
        independent_scenes=False,important_scene_ids=[int(s['scene_id']) for s in catalog[:100]],episode_groups=groups,
        explanation='Тип из сохранённой проверки видео; монтаж по сохранённым границам и локальным сигналам.',
        warnings=[] if kind!='UNKNOWN' else ['Тип исходника требует проверки.'])
    count=min(3,int(payload['count']));minimum=float(payload['minSeconds']);maximum=float(payload['maxSeconds'])
    design=dict(context['design']);design['recapText']=False
    await step('LOCAL_VARIANT_PLANNING')
    with scoped_context(allow_paid_ai_calls=False):
        plans=genre_with_fallback(catalog,words,duration,classification=classification,features=features,count=count,
            minimum=minimum,maximum=maximum,asset_id=str(asset_id),language=payload.get('language','ru'),
            platform=payload.get('platform','instagram'),design=design,speech_checked=speech_checked,
            source_has_captions=payload.get('sourceHasBakedCaptions',False))
    for plan in plans:
        observed_payoffs={s['scene_id'] for s in catalog if s.get('classificationSource') in {'ai','manual'}
            and s.get('scene_type') in {'PAYOFF','WIN','FAIL'} and float(s.get('confidence',0))>=.7}
        for span in plan.get('segments',[]):
            if span.get('sceneId') in observed_payoffs and span.get('role')!='HOOK':span['role']='PAYOFF'
        plan['classification']=classification.model_dump(mode='json')
        plan['semanticAnalysis']={'status':'COMPLETED','method':'SAVED_VIDEO_GATE','checksum':checksum,'requestsUsed':0}
        plan['localMontage']=True;plan['sourceHasBakedCaptions']=payload.get('sourceHasBakedCaptions',False)
        plan['productionOperationId']=payload.get('productionOperationId')
        plan['sourceAttribution']=context.get('sourceAttribution','')
        apply_design(plan,gate,design)
        validation=validate_timeline(plan,duration,words,features)
        if validation['errors']:raise ValueError('Локальный план не прошёл проверку timeline.')
        plan['timelineQA']=validation
    plans=finalize_genre_plans(plans,requested=count,duration=duration,words=words,features=features,
        previous=context.get('previousPlans',[]),minimum=minimum,maximum=maximum)
    facts={'contentClassification':classification.model_dump(mode='json'),'audioFeatures':features,
        'audioPhraseChecks':[],'narrative':None,'requestedVariants':count,'actualVariants':len(plans),'paidPlannerCalls':0}
    await plan_cache.put(plan_key,{'plans':plans,'facts':facts})
    from app.services.resource_ledger import settle
    await settle(planning_event)
    return plans,facts
