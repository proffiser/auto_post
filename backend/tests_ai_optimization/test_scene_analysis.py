from types import SimpleNamespace
from uuid import uuid4
import io
from PIL import Image
from app.services import scene_analysis_compact as compact,creative_understanding,creative_search,ai_cache,video_suitability
from app.services import ffmpeg


async def test_source_scene_analysis_is_one_request_and_reused_for_another_asset(ai_db,monkeypatch,tmp_path):
    monkeypatch.setattr(ai_cache,'SessionMaker',ai_db)
    path=tmp_path/'source.mp4';path.write_bytes(b'unchanged-video')
    calls=[]
    async def probe(_):return SimpleNamespace(duration=30,video_duration=30,fps=30)
    async def extent(*args,**kwargs):return 30,None
    async def last(*args):return 29.95
    async def thumbnails(*args,**kwargs):return []
    async def frames(path,times):
        value=io.BytesIO();Image.new('RGB',(480,854),'steelblue').save(value,format='PNG')
        return [value.getvalue() for _ in times]
    async def ask(model,name,content,instructions,**kwargs):
        import json
        data=json.loads(content[0]['text']);calls.append(data)
        return compact.SceneRows(scenes=[compact.SceneRow(i=s['scene_id'],k='ACTION',s='Наблюдаемое движение',
            e='спокойно',c=.9,v=[80,80,40,70],x=.5,t='') for s in data['scenes']])
    monkeypatch.setattr(ffmpeg,'probe',probe)
    monkeypatch.setattr(creative_understanding,'video_extent',extent);monkeypatch.setattr(creative_understanding,'_frames',thumbnails)
    monkeypatch.setattr(video_suitability,'last_video_frame_time',last)
    monkeypatch.setattr(compact,'extract_frames',frames);monkeypatch.setattr(creative_search,'ask_model',ask)
    owner=uuid4()
    def catalog():return [{'scene_id':i,'start':i*3.,'end':(i+1)*3.,'transcript':''} for i in range(10)]
    first,second=catalog(),catalog()
    await compact.understand(path,first,uuid4(),owner)
    await compact.understand(path,second,uuid4(),owner)
    assert len(calls)==1 and len(calls[0]['timestamps'])<=10
    assert any(s.get('classificationSource')=='ai' and s['semanticAnalysis']['cacheHit'] for s in second)
