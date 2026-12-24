import io
from uuid import uuid4
import pytest
from PIL import Image
from app.schemas.creative_search import SearchBrief,VideoSuitabilityResult,OverlayDetection
from app.services import gameplay_overlay_evidence as evidence,ai_cache,creative_search,creative_overlay_evidence
from app.services.ai_cache import file_checksum
from app.services.video_suitability import output_framing


def result():
    return VideoSuitabilityResult(decision='PASS',topic_match_score=90,format_match_score=90,
        quality_score=90,croppability_score=90,content_type='GAMEPLAY',media_kind='GAMEPLAY',language='en',summary='',
        has_hook=True,has_payoff=True,has_foreign_watermark=False,has_ad_banner=False,has_baked_captions=False,
        has_platform_ui=False,has_black_bars=False,overlays=[],reasons=['Fixture observation'],recommended_action='NONE')


def overlay(kind,*,text):
    return OverlayDetection(type=kind,text=text,bounding_box=[.7,.1,.2,.1],position='top_right',
        first_seen_at=5,last_seen_at=10,duration_ratio=.5,frame_presence_ratio=.5,area_ratio=.02,confidence=.95)


async def setup_case(tmp_path,monkeypatch,ai_db,verdicts):
    monkeypatch.setattr(ai_cache,'SessionMaker',ai_db)
    path=tmp_path/'game.mp4';path.write_bytes(b'cached-game-source')
    buf=io.BytesIO();Image.new('RGB',(1280,720),'green').save(buf,format='PNG')
    async def capture(*args):return buf.getvalue()
    monkeypatch.setattr(creative_overlay_evidence,'capture_frame',capture)
    calls=[]
    async def ask(model,name,content,instructions,**kwargs):
        assert name=='autocreative_gameplay_overlay_evidence'
        assert all(row['detail']=='high' for row in content if row['type']=='input_image')
        batch=model(items=verdicts);kwargs['validate'](batch);calls.append(name);return batch
    monkeypatch.setattr(creative_search,'ask_model',ask)
    items=[overlay('PLATFORM_UI',text='AIM SHOOT GOALKEEPER DIVE'),overlay('FOREIGN_WATERMARK',text='©')]
    value=result().model_copy(update={'decision':'REJECT','content_type':'GAMEPLAY','media_kind':'GAMEPLAY',
        'has_platform_ui':True,'has_foreign_watermark':True,'overlays':items}).model_dump()
    value.update(checksum=await file_checksum(path),has_audio=True,measurements=[],reason_codes=['TOPIC_MATCH','WATERMARK','PLATFORM_UI'],
        framing={**output_framing(1280,720),'preserve_gameplay_frame':True,'fit_mode':'contain'})
    brief=SearchBrief(genre_aware=True,desired_content_types=['GAMEPLAY'],overlay_policy='BLOCK_ALL_FOREIGN')
    return path,brief,value,calls


def verdict(index,kind,reason,confidence=.99):return {'id':index,'kind':kind,'reason':reason,'confidence':confidence}


async def test_proven_game_regions_are_reviewable_and_verification_is_cached(ai_db,monkeypatch,tmp_path):
    path,brief,value,calls=await setup_case(tmp_path,monkeypatch,ai_db,[
        verdict(0,'GAME_HUD','GAME_CONTROLS'),verdict(1,'IN_SCENE_BRANDING','VIRTUAL_AD_BOARD')])
    owner=uuid4()
    for _ in range(2):
        checked=await evidence.verify(path,brief,value,owner=owner,flow_id=uuid4())
        assert checked['decision']=='WARN' and not checked['has_foreign_watermark'] and not checked['has_platform_ui']
        assert len(checked['gameplay_overlay_evidence'])==2 and all(r['editorialDetectionRemoved'] for r in checked['gameplay_overlay_evidence'])
    assert len(calls)==1


@pytest.mark.parametrize('kind,reason,confidence',[
    ('EDITORIAL_OVERLAY','SOCIAL_HANDLE',.99),('UNCERTAIN','UNCERTAIN',.5),('GAME_HUD','GAME_CONTROLS',.89)])
async def test_a_real_or_unconfirmed_editorial_mark_stays_blocking(ai_db,monkeypatch,tmp_path,kind,reason,confidence):
    path,brief,value,calls=await setup_case(tmp_path,monkeypatch,ai_db,[
        verdict(0,'GAME_HUD','GAME_CONTROLS'),verdict(1,kind,reason,confidence)])
    value['overlays'][1]['text']='@publisher'
    checked=await evidence.verify(path,brief,value,owner=uuid4(),flow_id=uuid4())
    assert checked['decision']=='REJECT' and checked['has_foreign_watermark']


async def test_positive_hud_evidence_cannot_erase_a_compliance_rejection(ai_db,monkeypatch,tmp_path):
    path,brief,value,calls=await setup_case(tmp_path,monkeypatch,ai_db,[
        verdict(0,'GAME_HUD','GAME_CONTROLS'),verdict(1,'GAME_HUD','SCOREBOARD')])
    value['reason_codes'].append('FORBIDDEN_CLAIM')
    checked=await evidence.verify(path,brief,value,owner=uuid4(),flow_id=uuid4())
    assert checked['decision']=='REJECT'


async def test_contradictory_added_mark_reason_cannot_approve_an_overlay(ai_db,monkeypatch,tmp_path):
    path,brief,value,calls=await setup_case(tmp_path,monkeypatch,ai_db,[
        verdict(0,'GAME_HUD','GAME_CONTROLS'),verdict(1,'IN_SCENE_BRANDING','ADDED_MARK')])
    with pytest.raises(ValueError,match='conflicts'):
        await evidence.verify(path,brief,value,owner=uuid4(),flow_id=uuid4())
    assert value['has_foreign_watermark'] and value['decision']=='REJECT'


@pytest.mark.parametrize('reason,expected', [('NOISY_OCR','WARN'),('UNCERTAIN','REJECT')])
async def test_ocr_explanation_is_not_an_invalid_json_but_uncertainty_stays_blocking(ai_db,monkeypatch,tmp_path,reason,expected):
    path,brief,value,calls=await setup_case(tmp_path,monkeypatch,ai_db,[
        verdict(0,'GAME_HUD','GAME_CONTROLS'),verdict(1,'GAME_HUD',reason)])
    if reason=='UNCERTAIN':value['overlays'][1]['text']='@publisher'
    checked=await evidence.verify(path,brief,value,owner=uuid4(),flow_id=uuid4())
    assert checked['decision']==expected and len(calls)==1


async def test_a_changed_file_or_exhausted_escalation_cannot_trigger_another_call(ai_db,monkeypatch,tmp_path):
    path,brief,value,calls=await setup_case(tmp_path,monkeypatch,ai_db,[])
    exhausted={**value,'gate_escalation_performed':True}
    assert await evidence.verify(path,brief,exhausted,owner=uuid4(),flow_id=uuid4())==exhausted
    path.write_bytes(b'a different file')
    with pytest.raises(ValueError,match='checksum'):
        await evidence.verify(path,brief,value,owner=uuid4(),flow_id=uuid4())
    assert not calls


async def test_region_evidence_uses_the_high_detail_escalation_route(monkeypatch):
    from app.services import ai_gateway,creative_understanding
    from app.services.ai_policy import AIModelRouter
    seen=[]
    async def request(name,payload,**kwargs):
        seen.append(kwargs['escalation']);return {'output':[{'content':[{'type':'output_text','text':'{}'}]}]}
    monkeypatch.setattr(ai_gateway,'request',request)
    await creative_understanding._response('autocreative_gameplay_overlay_evidence',{},[],'fixture')
    route=AIModelRouter().route('autocreative_gameplay_overlay_evidence',escalation=seen[0])
    assert seen==[True] and route.operation=='VIDEO_GATE_ESCALATION' and route.image_detail=='high'


async def test_corrective_version_reuses_prior_gate_without_another_full_analysis(ai_db,monkeypatch,tmp_path):
    from app.services import unified_video_gate as gate
    from app.services.ai_policy import AIModelRouter,digest
    path,brief,value,calls=await setup_case(tmp_path,monkeypatch,ai_db,[
        verdict(0,'GAME_HUD','GAME_CONTROLS'),verdict(1,'GAME_HUD','SCOREBOARD')])
    owner=uuid4();model=AIModelRouter().route('VIDEO_GATE').primary_model
    version='unified-gate-v3-gameplay-context'
    value.update(analysis_version=version,video_analyzed=True,sampling_complete=True,frame_count=10)
    policy=digest({'brief':brief.model_dump(mode='json',exclude={'max_candidates','max_ai_checks','query_count'}),
        'render':None,'compliance':None,'model':model,'version':version})
    cache=ai_cache.AnalysisCache('video_suitability',version,owner=owner,model_family=model)
    await cache.put({'source_checksum':value['checksum'],'policy':policy},value)
    async def forbidden(*args,**kwargs):raise AssertionError('Previous full video analysis must be reused')
    monkeypatch.setattr(gate,'extract_frames',forbidden)
    for _ in range(2):
        checked=await gate.analyze(path,brief,owner=owner,flow_id=uuid4(),scenes=[])
        assert checked['decision']=='WARN' and checked['reused_gate_version']==version
    assert len(calls)==1,'Only one localized verification, then a complete cache hit'


@pytest.mark.parametrize('text,box,at,expected',[
    ('©',[.784,.484,.137,.025],7,'WARN'),
    ('© publisher',[.784,.484,.137,.025],7,'REJECT'),
    ('@publisher',[.784,.484,.137,.025],7,'REJECT'),
    ('©',[.1,.1,.1,.1],7,'REJECT'),
    ('©',[.784,.484,.137,.025],25,'REJECT'),
])
def test_only_glyph_inside_verified_control_panel_is_reviewable(text,box,at,expected):
    o=overlay('FOREIGN_WATERMARK',text=text).model_copy(update={'bounding_box':box,'first_seen_at':at,'last_seen_at':at}).model_dump()
    panel=overlay('PLATFORM_UI',text='AIM SHOOT MOVE KEEPER').model_copy(update={
        'bounding_box':[.76,.4,.24,.2],'first_seen_at':5,'last_seen_at':20}).model_dump()
    value=result().model_copy(update={'decision':'REJECT','has_foreign_watermark':True,
        'overlays':[OverlayDetection.model_validate(o)]}).model_dump()
    value.update(has_audio=True,measurements=[],reason_codes=['TOPIC_MATCH','WATERMARK','PLATFORM_UI'],
        framing={**output_framing(1280,720),'preserve_gameplay_frame':True,'fit_mode':'contain'},
        gameplay_overlay_evidence=[{'region':panel,'verdict':verdict(0,'GAME_HUD','GAME_CONTROLS'),'editorialDetectionRemoved':True}])
    brief=SearchBrief(genre_aware=True,desired_content_types=['GAMEPLAY'],overlay_policy='BLOCK_ALL_FOREIGN')
    checked=evidence.review_control_glyph_conflicts(brief,value)
    assert checked['decision']==expected
    if expected=='WARN':
        assert checked['overlays'][0]['type']=='UNKNOWN_OVERLAY' and checked['control_glyph_conflicts']
        assert checked['has_foreign_watermark'],'Uncertainty is retained for review, not cleared for AUTO'


async def test_cached_control_conflict_is_reviewed_with_paid_calls_forbidden(ai_db,monkeypatch,tmp_path):
    from app.services import unified_video_gate as gate
    from app.services.ai_policy import AIModelRouter,digest,scoped_context
    path,brief,value,calls=await setup_case(tmp_path,monkeypatch,ai_db,[])
    owner=uuid4();model=AIModelRouter().route('VIDEO_GATE').primary_model
    panel=value['overlays'][0]
    value['overlays']=value['overlays'][1:];value['has_platform_ui']=False
    value.update(analysis_version=gate.VERSION,video_analyzed=True,sampling_complete=True,frame_count=10,
        gameplay_overlay_evidence=[{'region':panel,'verdict':verdict(0,'GAME_HUD','GAME_CONTROLS'),'editorialDetectionRemoved':True}])
    policy=digest({'brief':brief.model_dump(mode='json',exclude={'max_candidates','max_ai_checks','query_count'}),
        'render':None,'compliance':None,'model':model,'version':gate.VERSION})
    cache=ai_cache.AnalysisCache('video_suitability',gate.VERSION,owner=owner,model_family=model)
    await cache.put({'source_checksum':value['checksum'],'policy':policy},value)
    async def forbidden(*args,**kwargs):raise AssertionError('No new analysis allowed')
    monkeypatch.setattr(creative_search,'ask_model',forbidden);monkeypatch.setattr(gate,'extract_frames',forbidden)
    with scoped_context(allow_paid_ai_calls=False):
        checked=await gate.analyze(path,brief,owner=owner,flow_id=uuid4(),scenes=[])
    assert checked['decision']=='WARN' and checked['control_glyph_conflicts'] and not calls
