"""Check the actual v2 output, retaining source warnings and genre/audio evidence."""
import re
from app.db.models import StudioMediaJob,MediaAsset,utcnow
from app.db.auto_creative_models import FlowSource
from app.services import ffmpeg as ff
from app.services.storage import storage
from app.services.creative_timeline import validate_timeline


async def check(session,flow,item,output):
    from app.services import auto_creatives as auto
    from app.services.auto_creative_search import require_gate
    from app.services.autopilot_config import configuration
    cfg=configuration(flow);errors=[];warnings=[];components={};analysis=None;source_result={}
    job=await session.get(StudioMediaJob,item.analysis_job_id)
    result=(job.result_json or {}) if job else {}
    plan=next((p for p in result.get('plans',[]) if p.get('variantId')==str(item.variant_id)),None)
    if not plan or plan.get('autopilotVersion')!=2:
        return {'status':'FAILED','errors':['Не найден актуальный монтажный план'],'warnings':[],'outputId':output.id}
    identity=auto.render_identity(plan)
    if identity!=auto.render_identity((output.metadata_json or {}).get('creative',{})):
        errors.append('Ролик не соответствует актуальным настройкам монтажа')
    banner_context=None
    if plan.get('bannerOverlay'):
        try:
            from app.services.creative_banner_evidence import trusted_context
            banner_context=await trusted_context(session,flow.user_id,plan)
        except Exception:errors.append('Баннер недоступен или право на его использование не подтверждено')
    source=await session.get(FlowSource,item.source_id)
    asset=await session.get(MediaAsset,source.asset_id) if source else None
    try:
        await auto.usable_source(session,flow,item)
        gate=await require_gate(session,flow,item,auto=False)
        source_result=gate.result_json or {}
        from app.services.autopilot_accounts import language_code
        spoken=(plan.get('classification') or {}).get('speech_essential')
        target=(flow.settings_json or {}).get('autopilot',{}).get('campaignSnapshot',{}).get('language')
        if spoken and source_result.get('language') not in {None,'any','auto','unknown'} and language_code(source_result['language'])!=language_code(target) and not (plan.get('localization') or {}).get('translated'):
            warnings.append('Речь не на языке кампании. Включите перевод и озвучку или проверьте допустимость такого ролика')
        if gate.status=='WARN':warnings.extend(source_result.get('warning_reasons',source_result.get('reasons')) or ['Исходник требует проверки'])
        components['source']={'status':'WARN' if gate.status=='WARN' else 'PASS','reasons':source_result.get('reasons',[])}
    except Exception:
        errors.append('Права или проверка исходника не подтверждены')
        components['source']={'status':'FAIL'}
    timeline=validate_timeline(plan,(asset.duration_ms or 0)/1000 if asset else 0,
        result.get('sourceWords',[]),result.get('audioFeatures'))
    errors.extend(timeline['errors']);warnings.extend(timeline['warnings']);components['timeline']=timeline
    warnings.extend(plan.get('creationWarnings',[]))
    from app.services.creative_audio_phrases import MUSIC,proof_matches
    original_muted=(plan.get('flowAudio') or {}).get('voiceoverEnabled') and float((plan.get('flowAudio') or {}).get('originalVolume',.15))<=.001
    if (plan.get('audioPlan') or {}).get('role') in MUSIC and (plan.get('audioPlan') or {}).get('enabled',True) and not original_muted:
        if not proof_matches(plan,(asset.metadata_json or {}).get('videoGateChecksum') if asset else None):
            warnings.append('Не подтверждено завершение музыкальных фраз. Требуется проверка звука')
    if (plan.get('contentType')=='MUSIC_PERFORMANCE' and (plan.get('flowAudio') or {}).get('voiceoverEnabled')
            and float((plan.get('flowAudio') or {}).get('originalVolume',.15))<=.001):
        warnings.append('Музыкальное исполнение заменено озвучкой. Требуется проверка звука')
    expected=(540,960) if output.kind=='preview' else (1080,1920)
    design=plan.get('designProfile') or {}
    if output.kind=='preview' and design.get('previewHeight')==1280:expected=(720,1280)
    technical_errors=[]
    try:
        path=storage.path(output.output_path);media=await ff.probe(path)
        if not media.has_video or (media.width,media.height)!=expected:technical_errors.append('Неверный формат готового ролика')
        if abs(media.duration-float(plan['duration']))>max(.25,len(plan['segments'])*.05):technical_errors.append('Длительность готового файла не соответствует монтажу')
        audio=plan.get('audioPlan') or {}
        flow_audio=plan.get('flowAudio') or {}
        from app.services.creative_audio import source_audio_expected
        features=result.get('audioFeatures') or {}
        essential_audio=plan.get('contentType') in {'MUSIC_PERFORMANCE','TALKING_HEAD','PODCAST'} or bool((plan.get('classification') or {}).get('speech_essential'))
        needs_audio=bool((source_audio_expected(features) or essential_audio) and audio.get('enabled',True)
            or flow_audio.get('musicAssetId') or flow_audio.get('voiceoverEnabled'))
        if needs_audio and not media.has_audio:technical_errors.append('В готовом ролике отсутствует ожидаемый звук')
        args=[ff.ffmpeg_bin(),'-v','info','-xerror','-err_detect','explode','-i',str(path),'-vf','blackdetect=d=0.4:pix_th=0.10']
        if media.has_audio:args+=['-af','silencedetect=n=-50dB:d=0.5']
        log=await ff.run([*args,'-f','null','-'],timeout=180,what='проверка готового ролика')
        if any(float(v)>=.4 for v in re.findall(r'black_duration:\s*([\d.]+)',log)):technical_errors.append('Обнаружены длинные чёрные кадры')
        if needs_audio and max([0,*map(float,re.findall(r'silence_duration:\s*([\d.]+)',log))])>=media.duration-.5:
            technical_errors.append('Звуковая дорожка содержит только тишину')
    except Exception:technical_errors.append('Готовый файл не удалось полностью декодировать и проверить')
    errors.extend(technical_errors);components['technical']={'status':'FAIL' if technical_errors else 'PASS','reasons':technical_errors}
    visual=None
    if not technical_errors:
        try:
            from app.services.autopilot_visual_qa import signature,opening_similarity,frozen_tail
            from sqlalchemy import select
            from app.db.auto_creative_models import FlowItem
            visual=await signature(path,media.duration)
            previous=list(await session.scalars(select(FlowItem).where(FlowItem.creative_flow_id==flow.id,
                FlowItem.id!=item.id,FlowItem.kind=='VARIANT',FlowItem.stage.in_(['REVIEW','READY_TO_PUBLISH','SCHEDULED','PUBLISHED','WINNERS']))
                .order_by(FlowItem.created_at.desc()).limit(50)))
            for other in previous:
                if other.data_json.get('autopilotLegacy'):continue
                score=opening_similarity(visual,other.qa_json.get('visualSignature') or {})
                if score is not None and score>.85:
                    warnings.append('Первые кадры визуально похожи на уже созданный ролик. Требуется сравнение')
                    components['diversity']={'status':'WARN','openingSimilarity':round(score,3),'comparedItem':str(other.id)}
                    break
            if frozen_tail(visual) and asset:
                # Still scenery is valid. Only an introduced frozen ending is
                # an error; compare against the expected final source interval.
                last=plan['segments'][-1];source_tail=await signature(storage.path(asset.source_path),float(last['end']))
                if not frozen_tail(source_tail):errors.append('В конце готового ролика завис кадр, которого нет в исходнике')
        except Exception:
            warnings.append('Не удалось проверить отличие первых кадров и окончание ролика')
    audio_check=None
    if not technical_errors and needs_audio and asset:
        try:
            from app.services.creative_audio import check_rendered_audio
            flow_audio=plan.get('flowAudio') or {};background=None;voiceover=False
            if flow_audio.get('musicAssetId'):
                import uuid
                music=await session.get(MediaAsset,uuid.UUID(flow_audio['musicAssetId']))
                if not music or music.user_id!=flow.user_id:raise ValueError('Music unavailable')
                background=storage.path(music.source_path)
            if flow_audio.get('voiceoverEnabled'):
                import uuid
                voice=await session.get(MediaAsset,uuid.UUID(flow_audio['voiceoverAssetId'])) if flow_audio.get('voiceoverAssetId') else None
                if not voice or voice.user_id!=flow.user_id or voice.type!='voiceover':raise ValueError('Voice unavailable')
                voiceover=storage.path(voice.source_path)
            audio_check=await check_rendered_audio(storage.path(asset.source_path),path,plan,
                (output.metadata_json or {}).get('renderTimeline') or [],
                voiceover=voiceover,background=background)
            if audio_check['status']=='FAIL':errors.append(audio_check['reason'])
            elif audio_check['status']=='WARN':warnings.append(audio_check['reason'])
        except Exception:
            audio_check={'status':'WARN','reason':'Не удалось проверить соответствие звука готовому монтажу'}
            warnings.append(audio_check['reason'])
    from app.services.variant_selection import ai_qa_required
    from app.services.autopilot_optimization import profile
    from app.services.production_operations import enabled as resource_control
    qa_limit=1 if resource_control() else profile(flow)['ai_final_qa_variants']
    needs_ai=ai_qa_required(plan,result.get('plans',[]),limit=qa_limit,
        source_duration=(asset.duration_ms or 0)/1000 if asset else 0,words=result.get('sourceWords',[]),
        features=result.get('audioFeatures'),explicitly_selected=bool(item.data_json.get('forceAiQa')),
        local_warnings=bool(warnings),output_kind=output.kind)
    from app.services.production_operations import enabled as resource_control
    from app.services.autopilot_config import effective_approval_mode
    operation_assisted=resource_control() and (effective_approval_mode(flow) not in {'AUTO','WARNINGS_ONLY'}
        or item.data_json.get('approvalOrigin')=='OPERATOR' or item.data_json.get('cachedPreviewRestored'))
    if operation_assisted and not item.data_json.get('forceAiQa'):needs_ai=False
    if resource_control() and not operation_assisted and not item.data_json.get('forceAiQa'):
        from app.services.variant_selection import selected_variants
        # A warning is retained for review; it must not buy QA for every sibling.
        needs_ai=str(plan.get('variantId')) in selected_variants(result.get('plans',[]),1,
            source_duration=(asset.duration_ms or 0)/1000 if asset else 0,words=result.get('sourceWords',[]),features=result.get('audioFeatures'))
    if not technical_errors and needs_ai:
        try:
            from app.services.video_suitability import VideoSuitabilityAnalyzer
            from app.services.auto_creative_search import brief_for
            from app.services.creative_audio import project_words
            brief=brief_for(flow)
            # The output has its own clock; never pass uncut source timestamps.
            projected=project_words(result.get('sourceWords',[]),plan,(output.metadata_json or {}).get('renderTimeline'))
            from app.services.ai_cache import AnalysisCache,file_checksum
            from app.services.creative_search import brief_hash
            from app.services.autopilot_optimization import gate_policy
            from app.services.ai_policy import digest
            qa_cache=AnalysisCache('variant_qa','final-qa-resource-v2' if resource_control() else 'final-qa-v1',owner=flow.user_id)
            source_checksum=await file_checksum(storage.path(asset.source_path))
            qa_key={'timeline_and_design':identity,'source_checksum':source_checksum,'policy':digest({'brief':brief_hash(brief),'compliance':gate_policy(flow)}),
                'render_checksum':await file_checksum(path)}
            if resource_control():qa_key.pop('render_checksum')
            def validate_cached(value):
                if value.get('decision')!='PASS':raise ValueError('Only completed PASS evidence can be reused')
                return value
            analysis=await qa_cache.get(qa_key,validate=validate_cached)
            if analysis is None:
                analysis=await VideoSuitabilityAnalyzer().analyze(path,brief,owner=flow.user_id,flow_id=flow.id,
                    scenes=[{'start':0,'end':media.duration}],words=projected,policy_context=gate_policy(flow),
                    render_context={'_campaignBanner':banner_context,'contentType':plan.get('contentType'),'editingStrategy':plan.get('editingStrategy'),
                        **({'captionTask':{'language':cfg.publishing.caption_language or (flow.settings_json or {}).get('language','ru'),'mode':cfg.publishing.caption_mode,
                            'platforms':cfg.publishing.platforms}} if resource_control() and cfg.publishing.auto_description and not cfg.publishing.caption.strip() else {}),
                        'expectedText':' '.join(str(plan.get(k,'')) for k in ('hookText','ctaText','text')),
                        'plan':{k:plan.get(k) for k in ('duration','contentType','editingStrategy','openingSceneEvidence','designProfile')}})
                if analysis['decision']=='PASS':await qa_cache.put(qa_key,analysis)
            if source_result and asset:
                from app.services.gameplay_render_evidence import reconcile
                analysis=await reconcile(storage.path(asset.source_path),path,source_result,plan,
                    (output.metadata_json or {}).get('renderTimeline') or [],analysis,brief,owner=flow.user_id,flow_id=flow.id)
            if analysis['decision']=='REJECT':errors.extend(analysis.get('rejection_reasons',analysis['reasons']))
            elif analysis['decision']!='PASS':warnings.extend(analysis.get('warning_reasons',analysis['reasons']))
            components['creative']={'status':{'REJECT':'FAIL','WARN':'WARN','PASS':'PASS'}[analysis['decision']], 'reasons':analysis['reasons']}
        except Exception as exc:
            from app.services.ai_policy import AIControlError
            if isinstance(exc,AIControlError):raise
            warnings.append('Проверка содержимого готового ролика не завершена. Требуется просмотр')
            components['creative']={'status':'WARN','reasons':[warnings[-1]],'errorCode':getattr(exc,'code','QA_CHECK_INCOMPLETE')}
            from app.services.creative_understanding import provider_failure
            if details:=provider_failure(exc):components['creative']['providerFailure']=details
            if getattr(exc,'validation_failure',None):components['creative']['validationFailure']=exc.validation_failure
    elif not technical_errors:
        warnings.append('Локальные проверки пройдены. Просмотрите preview перед публикацией.' if operation_assisted else
            'Предварительная проверка пройдена. Полная AI-проверка будет выполнена при выборе ролика')
        components['creative']={'status':'LOCAL_REVIEW' if operation_assisted else 'NOT_SELECTED','reasons':[warnings[-1]]}
    audio_warnings=[w for w in [*timeline['warnings'],*warnings] if any(s in w.casefold() for s in ('звук','музык','фраз','громк'))]
    components['audio']={'status':'FAIL' if timeline['errors'] or audio_check and audio_check['status']=='FAIL' else 'WARN' if audio_warnings or audio_check and audio_check['status']=='WARN' else 'PASS','reasons':audio_warnings,
        'waveform':audio_check,'basis':'Границы слов, измерения исходника и сравнение звука готового файла с монтажом'}
    # The local planner's pending-review notice describes a check still to be
    # performed. Once ALL actual checks passed it must not create an endless
    # operator-review loop. Concrete source/audio/design warnings remain.
    if not errors and all((components.get(kind) or {}).get('status')=='PASS'
                         for kind in ('source','technical','creative','audio','timeline')):
        warnings=[w for w in warnings if w!='Восстановлено локально. Итоговый ролик требует проверки перед публикацией.']
    errors=list(dict.fromkeys(errors));warnings=list(dict.fromkeys(warnings))
    return {'status':'FAILED' if errors else 'WARNINGS' if warnings else 'PASSED','errors':errors,'warnings':warnings,
        'components':components,'videoAnalysis':analysis,'checkedAt':utcnow().isoformat(),'outputId':output.id,
        'renderHash':identity,'visualSignature':visual,'requiredChecks':sorted(auto.REVIEW_CHECKS)}
