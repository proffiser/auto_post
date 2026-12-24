"""Autopilot rejects confirmed foreign promotion before the editing queue."""
from uuid import UUID
import pytest
from app.db.base import SessionMaker
from app.db.auto_creative_models import CreativeFlow
from app.schemas.creative_search import SearchBrief
from app.services.creative_search import brief_for,brief_hash
from app.services.video_suitability import apply_video_rules,configured_render_cta
from test_creative_search_gate import result,overlay
from test_autopilot_contract import setup


@pytest.mark.parametrize('kind',['FOREIGN_WATERMARK','PLATFORM_WATERMARK','CHANNEL_LOGO','PROMO_TEXT',
    'AD_BANNER','PLATFORM_UI','SCREEN_RECORDING_UI'])
def test_strict_gate_rejects_even_brief_small_confirmed_foreign_overlays(kind):
    brief=SearchBrief(overlay_policy='BLOCK_ALL_FOREIGN',allow_small_logos=True)
    detected=overlay(kind,frame_presence_ratio=.04,duration_ratio=.04,area_ratio=.003)
    checked=apply_video_rules(result(),brief,overlays=[detected],measurements=[],has_audio=True)
    assert checked.decision=='REJECT'


def test_strict_gate_keeps_uncertainty_and_small_captions_in_review():
    brief=SearchBrief(overlay_policy='BLOCK_ALL_FOREIGN')
    for detected in [overlay('PROMO_TEXT',confidence=.5,frame_presence_ratio=.04,duration_ratio=.04),
        overlay('UNKNOWN_OVERLAY'),overlay('BAKED_CAPTIONS',area_ratio=.04)]:
        assert apply_video_rules(result(),brief,overlays=[detected],measurements=[],has_audio=True).decision=='WARN'


def test_strict_gate_honors_scoped_approved_campaign_branding():
    brief=SearchBrief(overlay_policy='BLOCK_ALL_FOREIGN',
        overlay_allowlist=[{'overlayType':'CHANNEL_LOGO','allowedTextPatterns':['@campaign'],
            'allowedPositions':['top_right']}])
    detected=overlay('CHANNEL_LOGO',text='@campaign')
    checked=apply_video_rules(result(),brief,overlays=[detected],measurements=[],has_audio=True)
    assert checked.decision=='PASS' and checked.overlays[0].type=='APPROVED_LOGO'


def test_own_render_cta_requires_exact_plan_text_and_safe_position():
    detected=overlay('PROMO_TEXT',text='Перейти в профиль')
    context={'plan':{'designProfile':{'cta':'Перейти в профиль'}}}
    assert configured_render_cta(detected,context)
    assert not configured_render_cta(detected,None),'A source has no trusted render plan'
    assert not configured_render_cta(detected,{'cta':'Другое предложение'})
    assert not configured_render_cta(detected.model_copy(update={'text':'Перейти в профиль @foreign'}),context)
    assert not configured_render_cta(detected.model_copy(update={'bounding_box':[0,.93,.8,.06]}),context)
    assert not configured_render_cta(detected.model_copy(update={'type':'CHANNEL_LOGO'}),context)


async def test_existing_autopilot_requires_fresh_strict_gate_without_rewriting_history(auth_client,monkeypatch):
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,UUID(data['id']))
        assert flow.settings_json['searchBrief']['overlayPolicy']=='BLOCK_ALL_FOREIGN'
        flow.settings_json={**flow.settings_json,'searchBrief':{
            **flow.settings_json['searchBrief'],'overlayPolicy':'ALLOW_APPROVED_ONLY'}}
        original=SearchBrief.model_validate(flow.settings_json['searchBrief'])
        current=brief_for(flow)
        assert current.overlay_policy=='BLOCK_ALL_FOREIGN' and brief_hash(current)!=brief_hash(original)
        assert flow.settings_json['searchBrief']['overlayPolicy']=='ALLOW_APPROVED_ONLY'
        flow.settings_json={**flow.settings_json,'autopilot':{}}
        assert brief_for(flow).overlay_policy=='ALLOW_APPROVED_ONLY'
