import pytest
from uuid import uuid4
from app.schemas.creative_search import SearchBrief
from app.services import unified_video_gate as gate,creative_search
from test_unified_gate import decision,setup


@pytest.mark.parametrize('box,frames',[([100,200,30,40],[0]),([.1,.1,.2,.2],[10])])
async def test_invalid_overlay_evidence_stays_blocked(ai_db,monkeypatch,tmp_path,box,frames):
    reply=decision(overlays=[{'type':'FOREIGN_WATERMARK','text':'fixture','box':box,'frames':frames,'confidence':.9}])
    path,_=await setup(monkeypatch,ai_db,tmp_path,reply)
    async def ask(model,name,content,instructions,**kwargs):
        assert 'normalized [left,top,width,height]' in instructions
        kwargs['validate'](reply)
        return reply
    monkeypatch.setattr(creative_search,'ask_model',ask)
    with pytest.raises(ValueError,match='normalized.*Frame indices'):
        await gate.analyze(path,SearchBrief(topic_description='test',genre_aware=True),owner=uuid4(),flow_id=uuid4(),scenes=[])


async def test_valid_localized_watermark_is_rejected_by_source_policy(ai_db,monkeypatch,tmp_path):
    reply=decision(has_foreign_watermark=True,overlays=[{'type':'FOREIGN_WATERMARK','text':'fixture','box':[.1,.1,.2,.2],'frames':[0,9],'confidence':.9}])
    path,_=await setup(monkeypatch,ai_db,tmp_path,reply)
    async def ask(model,name,content,instructions,**kwargs):
        kwargs['validate'](reply)
        return reply
    monkeypatch.setattr(creative_search,'ask_model',ask)
    result=await gate.analyze(path,SearchBrief(topic_description='test',genre_aware=True,overlay_policy='BLOCK_ALL_FOREIGN'),owner=uuid4(),flow_id=uuid4(),scenes=[])
    assert result['decision']=='REJECT'
    assert result['overlays'][0]['bounding_box']==[.1,.1,.2,.2]
