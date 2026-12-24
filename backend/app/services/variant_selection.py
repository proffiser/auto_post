"""Local plan scoring selects which previews receive semantic QA; untested is never PASS."""
from app.services.creative_timeline import validate_timeline


def variant_score(plan,source_duration,words=(),features=None):
    check=validate_timeline(plan,source_duration,words,features)
    if check['errors']:return -10000
    segments=plan.get('segments') or []
    if not segments:return -10000
    quality=sum(float(s.get('confidence',.5)) for s in segments)/len(segments)
    opening=plan.get('openingSceneEvidence') or {}
    return (50*float(opening.get('confidence',0))+20*quality
        +15*any(s.get('role')=='PAYOFF' for s in segments)+10*bool((plan.get('audioPlan') or {}).get('continuous'))-5*len(check['warnings']))


def selected_variants(plans,limit,source_duration,words=(),features=None):
    scored=sorted(enumerate(plans),key=lambda p:(-variant_score(p[1],source_duration,words,features),p[0]))
    return {str(p.get('variantId')) for _,p in scored[:limit] if variant_score(p,source_duration,words,features)>-10000}


def ai_qa_required(plan,plans,*,limit,source_duration,words=(),features=None,explicitly_selected=False,local_warnings=False,output_kind='preview'):
    return bool(explicitly_selected or local_warnings or output_kind!='preview' or
        str(plan.get('variantId')) in selected_variants(plans,limit,source_duration,words,features))
