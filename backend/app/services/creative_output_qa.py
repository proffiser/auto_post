"""Actual output review for AUTO; never a substitute for a missing source gate."""
from app.services.creative_search import brief_for
from app.services.video_suitability import VideoSuitabilityAnalyzer
from app.services.storage import storage


async def analyze_output(session,flow,item,output,plan,job):
    from app.services.auto_creative_search import require_gate
    await require_gate(session,flow,item,auto=True)
    words=(job.result_json or {}).get('sourceWords',[])
    expected=' '.join([plan.get('hookText',''),plan.get('ctaText',''),*[str(w.get('word','')) for w in words]])
    # The analyzer sees every actual output frame sample. Source timestamps
    # cannot be used as output timestamps after scene rearrangement.
    brief=brief_for(flow).model_copy(update={'hd_only':False}) if output.kind=='preview' else brief_for(flow)
    from app.services.creative_banner_evidence import trusted_context
    banner_context=await trusted_context(session,flow.user_id,plan) if plan.get('bannerOverlay') else None
    return await VideoSuitabilityAnalyzer().analyze(storage.path(output.output_path),brief,
        owner=flow.user_id,flow_id=flow.id,scenes=[],words=(),render_context={
            '_campaignBanner':banner_context,'expectedText':expected[:18000],'hook':plan.get('hookText'),
            'structure':plan.get('strategy'),'cta':plan.get('ctaText'),
            'captionStyle':plan.get('captionStyle'),'sceneSequence':plan.get('sceneSequence')})
