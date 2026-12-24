from uuid import uuid4
from sqlalchemy import select
from app.db.ai_models import AIUsageEvent
from app.services.ai_cache import AnalysisCache,file_checksum


async def test_source_cache_reused_between_flows_versioned_and_isolated(ai_db,monkeypatch):
    import app.services.ai_cache as module
    monkeypatch.setattr(module,'SessionMaker',ai_db)
    owner=uuid4();key={'source_checksum':'same-bytes','analysis_version':'v1'}
    cache=AnalysisCache('source_analysis','v1',owner=owner)
    assert await cache.get(key) is None
    await cache.put(key,{'transcript':'known','ocr':[]})
    assert (await AnalysisCache('source_analysis','v1',owner=owner).get(key))['transcript']=='known'
    assert await AnalysisCache('source_analysis','v2',owner=owner).get(key) is None
    assert await AnalysisCache('source_analysis','v1',owner=uuid4()).get(key) is None
    async with ai_db() as s:
        row=await s.scalar(select(AIUsageEvent))
        assert row.cache_hit and row.estimated_cost_usd==0 and row.input_tokens==0


async def test_file_identity_changes_only_with_bytes(tmp_path):
    a=tmp_path/'one.mp4';b=tmp_path/'two.mp4'
    a.write_bytes(b'content');b.write_bytes(a.read_bytes())
    assert await file_checksum(a)==await file_checksum(b)
    b.write_bytes(b'changed')
    assert await file_checksum(a)!=await file_checksum(b)


async def test_local_ocr_reuse_does_not_inflate_ai_request_cache_hits(ai_db,monkeypatch):
    import app.services.ai_cache as module
    monkeypatch.setattr(module,'SessionMaker',ai_db)
    cache=AnalysisCache('source_frames','v1',owner=uuid4())
    await cache.put({'checksum':'sample'},{'ocr':[]})
    assert await cache.get({'checksum':'sample'})=={'ocr':[]}
    async with ai_db() as s:assert await s.scalar(select(AIUsageEvent.id)) is None
