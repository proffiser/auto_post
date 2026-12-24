import io
from types import SimpleNamespace
from uuid import uuid4
from PIL import Image
from app.schemas.creative_search import SearchBrief
from app.services import unified_video_gate as gate,creative_search,video_suitability,ai_cache


def decision(**changes):
    return gate.UnifiedVideoGateResult.model_validate({'decision':'PASS','content_type':'LIFESTYLE','media_kind':'LIVE_ACTION',
        'language':'any','topic_match_score':90,'format_match_score':90,'hook_score':80,'payoff_score':80,
        'quality_score':90,'croppability_score':95,'has_foreign_watermark':False,'has_ad_banner':False,
        'has_platform_ui':False,'has_baked_captions':False,'uncertain':False,'reason_codes':['VISUAL_FLOW'],'overlays':[],**changes})


async def setup(monkeypatch,ai_db,tmp_path,reply):
    monkeypatch.setattr(ai_cache,'SessionMaker',ai_db)
    path=tmp_path/'source.mp4';path.write_bytes(b'identical-source-bytes')
    async def probe(path):return SimpleNamespace(has_video=True,has_audio=True,duration=30,width=1080,height=1920,rotation=0)
    monkeypatch.setattr(gate.ff,'probe',probe)
    async def last_frame(path,duration):return duration-.05
    monkeypatch.setattr(video_suitability,'last_video_frame_time',last_frame)
    image=io.BytesIO();Image.new('RGB',(480,854),'steelblue').save(image,format='PNG')
    async def extract(path,times):return [image.getvalue() for _ in times]
    monkeypatch.setattr(gate,'extract_frames',extract)
    monkeypatch.setattr(video_suitability,'ocr_frame',lambda _:[])
    monkeypatch.setattr(video_suitability,'image_measurements',lambda _: {'brightness':120,'sharpness':100,'black_bars_ratio':0})
    calls=[]
    async def ask(model,name,content,instructions,**kwargs):
        calls.append((name,content));return reply
    monkeypatch.setattr(creative_search,'ask_model',ask)
    return path,calls


async def test_one_unified_request_and_same_source_reused_across_flows(ai_db,monkeypatch,tmp_path):
    path,calls=await setup(monkeypatch,ai_db,tmp_path,decision())
    owner=uuid4();brief=SearchBrief(topic_description='scenic walks',genre_aware=True,desired_content_types=['LIFESTYLE'],language='any')
    first=await gate.analyze(path,brief,owner=owner,flow_id=uuid4(),scenes=[])
    second=await gate.analyze(path,brief,owner=owner,flow_id=uuid4(),scenes=[])
    assert first['decision']==second['decision']=='PASS' and len(calls)==1
    assert first['frame_count']<=10 and len([t for t in first['frame_times'] if t<3])>=4
    assert len([c for c in calls[0][1] if c['type']=='input_image'])==3
    assert first['audio_evidence'] is None
    changed=brief.model_copy(update={'topic_description':'gaming reactions'})
    await gate.analyze(path,changed,owner=owner,flow_id=uuid4(),scenes=[])
    assert len(calls)==2,'A cached PASS must not bypass a different strategy'
    await gate.analyze(path,brief,owner=owner,flow_id=uuid4(),scenes=[],policy_context={'forbiddenClaims':['fixture forbidden promise']})
    assert len(calls)==3,'A cached PASS must not bypass different campaign compliance'


async def test_local_hard_gate_overrides_model_pass(ai_db,monkeypatch,tmp_path):
    path,calls=await setup(monkeypatch,ai_db,tmp_path,decision(topic_match_score=40))
    result=await gate.analyze(path,SearchBrief(topic_description='test',genre_aware=True),owner=uuid4(),flow_id=uuid4(),scenes=[])
    assert result['decision']=='REJECT' and result['rejection_reasons']


async def test_uncertainty_never_becomes_auto_pass(ai_db,monkeypatch,tmp_path):
    path,calls=await setup(monkeypatch,ai_db,tmp_path,decision(uncertain=True,reason_codes=['UNCERTAIN']))
    result=await gate.analyze(path,SearchBrief(topic_description='test',genre_aware=True),owner=uuid4(),flow_id=uuid4(),scenes=[])
    assert result['decision']=='WARN' and len(calls)==1
