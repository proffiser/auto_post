"""Place new design against measured source overlays; never blindly cover baked text."""
from copy import deepcopy

VERTICAL_CROP_MIN_SCORE=80
VERTICAL_FIT_POLICY='observed-center-v1'


def preserve_gameplay_frame(brief):
    return brief.genre_aware and set(brief.desired_content_types)=={'GAMEPLAY'}


def overlap(a,b):
    return max(0,min(a[0]+a[2],b[0]+b[2])-max(a[0],b[0]))*max(0,min(a[1]+a[3],b[1]+b[3])-max(a[1],b[1]))


def apply_design(plan,gate,design):
    plan['designProfile']=deepcopy(design)
    if plan.get('audioPlan') is not None:
        plan['audioPlan']={**plan['audioPlan'],'normalize':design.get('normalizeAudio',True),'enabled':design.get('preserveOriginalAudio',True)}
    boxes=[o['bounding_box'] for o in gate.get('overlays',[]) if o.get('bounding_box') and o.get('confidence',0)>=.65]
    boxes.extend(b for b in gate.get('main_subject_boxes',[]) if b is not None and len(b)==4 and b[2]*b[3]<=.5)
    source_width,source_height=(gate.get('framing') or {}).get('display_resolution',[1080,1920])
    if source_width and source_height:
        preserve_field=plan.get('autopilotVersion')==2 and (plan.get('contentType')=='SPORTS_ACTION'
            or gate.get('framing',{}).get('preserve_gameplay_frame') is True)
        if preserve_field:
            plan['fitMode']='contain'
            plan['fullFrameBackdrop']=True
            plan['autoReframe']=False
        elif plan.get('autopilotVersion')==2 and gate.get('croppability_score',0)>=VERTICAL_CROP_MIN_SCORE:
            plan['fitMode']='cover'
        cover=plan.get('fitMode')=='cover'
        scale=(max if cover else min)(1080/source_width,1920/source_height)
        w,h=source_width*scale/1080,source_height*scale/1920
        projected=[]
        crops={float(s.get('cropX',plan.get('cropX',.5))) for s in plan.get('segments',[])} if cover else {.5}
        for crop in crops or {.5}:
            for x,y,bw,bh in boxes:
                left=(1-w)*crop+x*w;top=(1-h)/2+y*h
                right=min(1,left+bw*w);bottom=min(1,top+bh*h);left=max(0,left);top=max(0,top)
                if right>left and bottom>top:projected.append([left,top,right-left,bottom-top])
        boxes=projected
    zones=[('top-center',[.08,.08,.84,.13]),('bottom-center',[.08,.72,.84,.13])]
    safe=[name for name,box in zones if not any(overlap(box,b)>.1*min(box[2]*box[3],b[2]*b[3]) for b in boxes)]
    warnings=plan.setdefault('creationWarnings',[])
    if not design.get('hookText',False):plan['hookText']='';plan['hookOptions']=[]
    elif safe:plan['hookZone']=safe[0]
    else:
        plan['hookText']='';plan['hookOptions']=[]
        warnings.append('Новый текст скрыт, чтобы не перекрывать текст исходника')
    if plan.get('sourceHasBakedCaptions') and plan.get('subtitles'):
        plan['subtitles']=False
        warnings.append('Дополнительные субтитры отключены: текст уже есть в исходнике')
    if plan.get('ctaText'):
        if safe:plan['ctaZone']=safe[-1]
        else:
            plan['ctaText']='';warnings.append('CTA не помещается без перекрытия исходного текста. Нужна проверка оформления')
    banner=deepcopy(design.get('banner'))
    if banner:
        bounds=[banner['xPct']/100,banner['yPct']/100,banner['widthPct']/100,banner['heightPct']/100]
        if any(overlap(bounds,b)>.1*min(bounds[2]*bounds[3],b[2]*b[3]) for b in boxes):
            plan['bannerOverlay']=None;plan['bannerMode']='NO_BANNER'
            warnings.append('Баннер перекрывает важную область исходника. Нужна другая позиция')
        else:
            plan['bannerOverlay']=banner;plan['bannerMode']=banner['mode'];plan['bannerStart']=banner['startSec']
    else:plan['bannerOverlay']=None;plan['bannerMode']='NO_BANNER'
    plan['recapText']=bool(design.get('recapText') and plan.get('editingStrategy') in {'RESULT_FIRST','REWIND','STORY_RECAP','RESULT_FIRST_REPLAY'})
    return plan
