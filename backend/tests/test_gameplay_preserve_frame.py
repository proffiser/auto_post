"""Complete penalty action must survive framing without approving foreign overlays."""
from app.schemas.creative_search import SearchBrief
from app.services.video_suitability import apply_video_rules,output_framing
from app.services.creative_design import apply_design
from test_creative_search_gate import result,overlay


def test_full_frame_gameplay_preserves_goal_edges_and_scoreboard():
    brief=SearchBrief(genre_aware=True,desired_content_types=['GAMEPLAY'],overlay_policy='BLOCK_ALL_FOREIGN')
    framing={**output_framing(1280,720),'preserve_gameplay_frame':True,'fit_mode':'contain','full_frame_backdrop':True}
    observed=result().model_copy(update={'content_type':'GAMEPLAY','media_kind':'GAMEPLAY','croppability_score':40})
    checked=apply_video_rules(observed,brief,overlays=[],measurements=[],has_audio=True,framing=framing)
    assert checked.decision=='PASS'
    plan={'autopilotVersion':2,'contentType':'REACTION_GAMEPLAY','segments':[],'autoReframe':True}
    apply_design(plan,{**checked.model_dump(),'framing':framing},{})
    assert plan['fitMode']=='contain' and plan['fullFrameBackdrop'] and plan['autoReframe'] is False
    # Full-frame preservation never authorizes third-party publisher additions.
    for kind in ['FOREIGN_WATERMARK','AD_BANNER','PLATFORM_UI']:
        assert apply_video_rules(observed,brief,overlays=[overlay(kind)],measurements=[],has_audio=True,framing=framing).decision=='REJECT'
    # Nor can a model's fit score alone silently activate preservation.
    assert apply_video_rules(observed,brief,overlays=[],measurements=[],has_audio=True,
        framing=output_framing(1280,720)).decision=='REJECT'


def test_non_gameplay_does_not_inherit_gameplay_preservation():
    brief=SearchBrief(genre_aware=True,desired_content_types=['LIFESTYLE'])
    framing={**output_framing(1280,720),'preserve_gameplay_frame':True,'fit_mode':'contain'}
    observed=result().model_copy(update={'content_type':'LIFESTYLE','media_kind':'LIVE_ACTION','croppability_score':40})
    assert apply_video_rules(observed,brief,overlays=[],measurements=[],has_audio=True,framing=framing).decision=='REJECT'
