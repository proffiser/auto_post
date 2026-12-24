"""Restore a continuous original take as a revision, never as extra variants."""
from copy import deepcopy
from sqlalchemy import select
from app.core.errors import Invalid,Conflict
from app.db.models import StudioMediaJob,utcnow
from app.db.auto_creative_models import CreativeFlowJob
from app.services.creative_audio import project_words,source_audio_expected
from app.services.creative_timeline import validate_timeline


def continuous_revision(plan,result):
    audio=plan.get('audioPlan') or {};design=plan.get('designProfile') or {}
    loc=design.get('localization') or {}
    if (audio.get('mode')!='SCENE_SYNC' or not audio.get('enabled',True) or plan.get('hookText')
            or loc.get('translate') or loc.get('voiceover') or (plan.get('flowAudio') or {}).get('voiceoverEnabled')
            or plan.get('studioEditorSettings') or (plan.get('localization') or {}).get('translated')
            or plan.get('editingStrategy')=='RESULT_FIRST_REPLAY'):return None
    spans=sorted(deepcopy(plan.get('segments') or []),key=lambda s:float(s['start']))
    if len(spans)<2 or any(s.get('assetId',plan.get('assetId'))!=plan.get('assetId') for s in spans):return None
    if any(float(s.get('originalAudioVolume',1))!=1 for s in spans):return None
    if any(abs(float(a['end'])-float(b['start']))>.001 for a,b in zip(spans,spans[1:])):return None
    if abs(float(spans[-1]['end'])-float(spans[0]['start'])-float(plan['duration']))>.025:return None
    revised=deepcopy(plan)
    for span in spans:
        if span.get('role')=='HOOK':span['role']='ACTION'
    spans[0]['role']='HOOK'
    revised.update(segments=spans,sceneSequence=[{'sceneId':s['sceneId'],'assetId':plan['assetId'],
        'startMs':round(s['start']*1000),'endMs':round(s['end']*1000),'role':s['role']} for s in spans],
        audioPlan={**audio,'mode':'SOURCE_BED','sourceStart':float(spans[0]['start'])},
        audioStyle='CONTINUOUS_ORIGINAL_BED',flowPrepared=False,version=int(plan.get('version',1))+1,
        hookType='VISUAL_OPENING',hookOptions=[],hookSource='visual',
        reason='Восстановлена исходная последовательность для непрерывного звука')
    revised.pop('audioPhraseQA',None)
    original_localization=revised.pop('sourceLocalization',None)
    if original_localization:revised['language']=original_localization.get('language',revised.get('language','auto'))
    catalog={s['scene_id']:s for s in result.get('scenes',[])};opening=catalog.get(spans[0]['sceneId'])
    if not opening or opening.get('classificationSource') not in {'ai','manual'}:return None
    revised['openingSceneEvidence']={'observed':True,'confidence':opening.get('confidence',0),'summary':opening.get('summary','')}
    words=result.get('sourceWords',[]);revised['sourceWords']=words
    projected=project_words(words,revised)
    revised['subtitleSegments']=[{'start':w['start'],'end':w['end'],'text':w['word']} for w in projected]
    revised['text']=' '.join(w['word'] for w in projected)
    timeline=validate_timeline(revised,float(plan['sourceEnd']),words,result.get('audioFeatures'))
    if timeline['errors']:return None
    obsolete=set((plan.get('timelineQA') or {}).get('warnings',[]))-set(timeline['warnings'])
    revised['creationWarnings']=[w for w in plan.get('creationWarnings',[]) if w not in obsolete]
    revised['timelineQA']=timeline
    return revised


async def fix(session,flow,item):
    from app.services import auto_creatives as auto
    from app.services.autopilot_actions import _unplaced,store_revised_plan
    marker=(item.data_json.get('plan') or {}).get('audioRepair') or {}
    if marker and item.stage=='CREATING':return True
    if item.kind!='VARIANT' or item.stage not in {'REVIEW','READY_TO_PUBLISH','NEEDS_ATTENTION'}:return False
    await session.refresh(item,with_for_update=True)
    if (item.data_json.get('plan') or {}).get('audioRepair') and item.stage=='CREATING':return True
    job=await session.get(StudioMediaJob,item.analysis_job_id,with_for_update=True) if item.analysis_job_id else None
    if not job or job.status!='ready':return False
    plans=(job.result_json or {}).get('plans',[])
    plan=next((p for p in plans if p.get('variantId')==str(item.variant_id)),None)
    if not plan:return False
    marker=plan.get('audioRepair') or {}
    if marker and marker.get('status')=='PENDING' and item.stage=='NEEDS_ATTENTION':
        failed=await session.scalar(select(CreativeFlowJob).where(CreativeFlowJob.entity_id==item.id,
            CreativeFlowJob.stage=='ADVANCE',CreativeFlowJob.status=='FAILED').order_by(CreativeFlowJob.created_at.desc()).limit(1))
        if marker.get('attempt',1)>=2 or failed and failed.error_code=='AUDIO_REPAIR_UNVERIFIED':
            raise Invalid('Не удалось безопасно исправить звук. Выберите другой монтаж или пропустите ролик','AUDIO_REPAIR_EXHAUSTED')
        await _unplaced(session,item)
        revised=deepcopy(plan);revised['audioRepair']={**marker,'attempt':2}
        await store_revised_plan(session,flow,item,job,plans,revised)
        await auto.queue_job(session,flow,'ADVANCE',item=item,key=f'audio-repair:{item.id}:{revised["version"]}:retry2')
        return True
    component=(item.qa_json.get('components') or {}).get('audio') or {}
    if marker and component.get('status') in {'FAIL','WARN'} and (plan.get('audioPlan') or {}).get('mode')=='SOURCE_BED':
        raise Invalid('После исправления звук всё ещё требует просмотра. Проверьте ролик или выберите другой монтаж','AUDIO_REPAIR_REVIEW_REQUIRED')
    if component.get('status') not in {'FAIL','WARN'} or (plan.get('audioPlan') or {}).get('mode')!='SCENE_SYNC':return False
    if not source_audio_expected((job.result_json or {}).get('audioFeatures') or {}):return False
    revised=continuous_revision(plan,job.result_json)
    if revised is None:
        raise Invalid('Не удалось восстановить непрерывный звук без изменения смысла. Пересоздайте или пропустите ролик','AUDIO_REPAIR_UNAVAILABLE')
    from app.services.creative_diversity import pair_similarity
    if any(p.get('variantId')!=str(item.variant_id) and (pair_similarity(revised,p)['opening_similarity']>85
            or pair_similarity(revised,p)['creative_similarity']>75) for p in plans if p.get('segments')):
        raise Invalid('Похожий непрерывный монтаж уже есть среди вариантов. Используйте его или пересоздайте ролик','AUDIO_REPAIR_DUPLICATE')
    await _unplaced(session,item)
    from app.services.auto_creative_search import require_gate
    gate=await require_gate(session,flow,item)
    _,asset=await auto.usable_source(session,flow,item)
    checksum=((job.payload_json or {}).get('autopilot',{}).get('sourceGate') or {}).get('checksum')
    if not checksum or checksum!=gate.result_json.get('checksum') or checksum!=(asset.metadata_json or {}).get('videoGateChecksum'):
        raise Conflict('Исходник изменился. Повторно проверьте материал','SOURCE_PROVENANCE_CHANGED')
    revised['audioRepair']={'status':'PENDING','attempt':1,'sourceChecksum':checksum,
        'previousPreviewOutputId':item.preview_output_id,'requestedAt':utcnow().isoformat()}
    await store_revised_plan(session,flow,item,job,plans,revised)
    await auto.queue_job(session,flow,'ADVANCE',item=item,key=f'audio-repair:{item.id}:{revised["version"]}')
    from app.services.autopilot_orchestrator import event
    event(flow,'Восстанавливаем непрерывный звук и готовим новое превью',item=item)
    return True


async def verify(session,flow,item,job,plan):
    marker=plan.get('audioRepair') or {}
    from app.services import auto_creatives as auto
    from app.services.creative_audio_phrases import verify_music_plans,audio_range
    from app.services.storage import storage
    _,asset=await auto.usable_source(session,flow,item)
    if (asset.metadata_json or {}).get('videoGateChecksum')!=marker.get('sourceChecksum'):
        raise Conflict('Исходник изменился. Повторно проверьте материал','SOURCE_PROVENANCE_CHANGED')
    proof=plan.get('audioPhraseQA') or {};span=audio_range(plan)
    if (marker.get('status') in {'PASS','WARN'} and span and proof.get('sourceRange')==list(span)
            and proof.get('sourceChecksum')==marker.get('sourceChecksum')):return
    accepted,_=await verify_music_plans(storage.path(asset.source_path),[plan],float(plan['sourceEnd']),
        owner=flow.user_id,flow_id=flow.id,asset_id=asset.id,
        audible=source_audio_expected((job.result_json or {}).get('audioFeatures') or {}))
    if not accepted:raise Invalid('Не удалось подтвердить плавный звук после исправления','AUDIO_REPAIR_UNVERIFIED')
    proof=plan.get('audioPhraseQA') or {}
    if proof.get('sourceChecksum')!=marker.get('sourceChecksum'):
        raise Conflict('Исходник изменился. Повторно проверьте материал','SOURCE_PROVENANCE_CHANGED')
    plan['audioRepair']={**marker,'status':proof.get('status','WARN')}
