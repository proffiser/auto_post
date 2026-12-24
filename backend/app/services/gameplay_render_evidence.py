"""Measured single-source provenance resolves a photorealistic-game type conflict.

This never approves an advertising mark. Those require independent region
verification, and corrected content remains WARN for operator review.
"""
import io
import numpy as np
from PIL import Image
from app.services.ai_cache import AnalysisCache,file_checksum

VERSION='gameplay-render-provenance-v2'
TYPE_ERRORS={'Не подходит выбранный тип контента','Вместо игрового процесса в исходнике снято реальное событие'}


def compare(source,output):
    with Image.open(io.BytesIO(source)) as im,Image.open(io.BytesIO(output)) as rendered:
        width,height=rendered.size;ratio=im.width/im.height
        foreground_height=round(width/ratio/2)*2
        if foreground_height>=height:return None
        top=(height-foreground_height)//2
        actual=rendered.crop((0,top,width,top+foreground_height)).convert('RGB').resize((160,90))
        expected=im.convert('RGB').resize((160,90))
        a,b=np.asarray(actual,dtype=float)/255,np.asarray(expected,dtype=float)/255
    error=float(np.mean(np.abs(a-b)))
    correlation=float(np.corrcoef(a.ravel(),b.ravel())[0,1])
    return {'error':round(error,5),'correlation':round(correlation,5),
        'matches':bool(np.isfinite(correlation) and correlation>=.96 and error<=.035)}


async def provenance(source,output,gate,plan,timeline,*,owner):
    if (gate.get('content_type')!='GAMEPLAY' or gate.get('media_kind')!='GAMEPLAY' or not gate.get('sampling_complete')
            or not gate.get('video_analyzed') or plan.get('fitMode')!='contain' or not plan.get('fullFrameBackdrop')
            or plan.get('autoReframe') or len(timeline)!=len(plan.get('segments',[]))):return None
    if await file_checksum(source)!=gate.get('checksum'):return None
    for actual,expected in zip(timeline,plan['segments']):
        if any(abs(float(actual[k])-float(expected[k]))>.002 for k in ['start','end']):return None
        if actual.get('assetId',plan['assetId'])!=plan['assetId']:return None
        if not 0<float(actual.get('renderDuration',0))<=float(actual['end'])-float(actual['start'])+.05:return None
        if abs(float(actual['renderDuration'])-(float(actual['end'])-float(actual['start'])))>.1:return None
    checksum=await file_checksum(output)
    key={'source':gate['checksum'],'output':checksum,'timeline':timeline}
    cache=AnalysisCache('source_local_facts',VERSION,owner=owner)
    cached=await cache.get(key)
    if cached is not None:return cached if cached.get('matched') else None
    previous=await AnalysisCache('source_local_facts','gameplay-render-provenance-v1',owner=owner).get(key)
    if previous and previous.get('matched'):
        proof={**previous,'version':VERSION};await cache.put(key,proof);return proof
    from app.services.creative_overlay_evidence import capture_frame
    samples=[]
    for span in timeline:
        length=float(span['renderDuration'])
        for offset in [.2,length/2,length-.2]:
            source_time=float(span['start'])+offset;output_time=float(span['timelineStart'])+offset
            rendered=await capture_frame(output,output_time)
            measured=compare(await capture_frame(source,source_time),rendered)
            if not measured or not measured['matches']:
                # CFR frame selection can differ by one frame from accurate
                # source seeking. Do not lower the image-match threshold.
                for shift in [-1/30,1/30]:
                    alternative=compare(await capture_frame(source,source_time+shift),rendered)
                    if alternative and alternative['matches']:
                        measured={**alternative,'sourceFrameOffset':round(shift,5)};break
            samples.append({'sourceTime':round(source_time,3),'outputTime':round(output_time,3),**(measured or {'matches':False})})
    proof={'version':VERSION,'sourceChecksum':gate['checksum'],'outputChecksum':checksum,
        'matched':bool(samples and all(p['matches'] for p in samples)),'samples':samples}
    await cache.put(key,proof)
    return proof if proof['matched'] else None


def correct_type(value,proof):
    if not proof or proof.get('version')!=VERSION or not proof.get('matched') or proof.get('outputChecksum')!=value.get('checksum'):return value
    if value.get('content_type') not in {'GAMEPLAY','SPORTS_ACTION'} or value.get('media_kind') not in {'GAMEPLAY','LIVE_ACTION'}:return value
    errors=[r for r in value.get('rejection_reasons',[]) if r not in TYPE_ERRORS]
    warning='Изображение совпадает с проверенным игровым исходником. Итоговый монтаж требует просмотра.'
    reasons=[r for r in value.get('reasons',[]) if r not in TYPE_ERRORS]
    return {**value,'content_type':'GAMEPLAY','media_kind':'GAMEPLAY','gameplay_render_provenance':proof,
        'decision':'REJECT' if errors else 'WARN','rejection_reasons':errors,
        'warning_reasons':list(dict.fromkeys([*value.get('warning_reasons',[]),warning])),
        'reasons':list(dict.fromkeys([*reasons,warning])),'recommended_action':'MANUAL_REVIEW'}


async def reconcile(source,output,gate,plan,timeline,value,brief,*,owner,flow_id):
    proof=await provenance(source,output,gate,plan,timeline,owner=owner)
    corrected=correct_type(value,proof)
    if corrected==value:return value
    from app.services.gameplay_overlay_evidence import verify
    return await verify(output,brief,corrected,owner=owner,flow_id=flow_id)
