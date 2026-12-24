"""Checks shared by every v2 strategy and again before rendering/scheduling."""
import math
from app.services.creative_audio import audio_cut_issues


def validate_timeline(plan,source_duration,words=(),features=None):
    spans=plan.get('segments') or [];errors=[];warnings=[]
    if not spans:return {'status':'FAIL','errors':['Монтаж не содержит кадров'],'warnings':[]}
    total=0.;coverage=[]
    for span in spans:
        a,b=float(span['start']),float(span['end'])
        if not all(math.isfinite(v) for v in (a,b,source_duration)) or not 0<=a<b<=source_duration+.025:errors.append('Граница монтажа выходит за пределы исходника')
        if b-a<.08:errors.append('Монтаж содержит слишком короткий фрагмент')
        total+=b-a;coverage.append((a,b,span.get('assetId') or plan.get('assetId')))
    replay=plan.get('editingStrategy')=='RESULT_FIRST_REPLAY' and (plan.get('designProfile') or {}).get('allowReplay') is True
    repeated=0.
    for i,(a,b,asset) in enumerate(coverage):
        for c,d,other in coverage[i+1:]:
            if asset!=other:continue
            overlap=max(0,min(b,d)-max(a,c))
            if overlap>.025:repeated+=overlap
    if repeated>.025 and not replay:errors.append('Один и тот же фрагмент повторяется во вступлении и основной части')
    if replay and repeated>2.51:warnings.append('Повтор результата слишком длинный — требуется проверка')
    if abs(total-float(plan.get('duration',total)))>.05:errors.append('Длительность плана не совпадает с последовательностью кадров')
    if not math.isfinite(float(plan.get('duration',total))):errors.append('Некорректная длительность монтажа')
    for first,second in zip(coverage,coverage[1:]):
        if first[2]==second[2] and abs(first[0]-second[0])<.025 and abs(first[1]-second[1])<.025:
            errors.append('Два одинаковых фрагмента стоят подряд')
    if plan.get('contentType') in {'TALKING_HEAD','PODCAST','NARRATIVE'} and not replay:
        if any(b[0]<a[1]-.025 for a,b in zip(coverage,coverage[1:])):errors.append('Нарушена последовательность основной речи')
    if features is not None or words:
        audio_errors,audio_warnings=audio_cut_issues(plan,words,features or {'complete':False,'hasAudio':True})
        errors.extend(audio_errors);warnings.extend(audio_warnings)
    elif plan.get('autopilotVersion')==2:warnings.append('Проверка непрерывности звука не завершена')
    errors=list(dict.fromkeys(errors));warnings=list(dict.fromkeys(warnings))
    return {'status':'FAIL' if errors else 'WARN' if warnings else 'PASS','errors':errors,'warnings':warnings,
        'repeatedSeconds':round(repeated,3),'duration':round(total,3)}


def require_timeline(plan,source_duration,words=(),features=None):
    result=validate_timeline(plan,source_duration,words,features)
    if result['errors']:raise ValueError('; '.join(result['errors']))
    return result
