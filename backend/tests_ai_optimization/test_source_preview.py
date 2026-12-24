"""Failed montage must retain playback without granting publication or cross-owner access."""
from types import SimpleNamespace as NS
import uuid
import pytest
from app.db.models import MediaAsset,StudioMediaJob
from app.db.auto_creative_models import FlowSource
from app.services.autopilot_views import source_preview
from app.services.storage import storage


@pytest.mark.parametrize('bad', ['none','foreign_asset','foreign_flow','missing_file','variant'])
async def test_original_playback_is_separate_and_owner_scoped(monkeypatch,tmp_path,bad):
    owner=uuid.uuid4();flow=NS(id=uuid.uuid4(),user_id=owner)
    item=NS(kind='VARIANT' if bad=='variant' else 'IDEA',source_id=uuid.uuid4(),analysis_job_id=None)
    asset=NS(id=uuid.uuid4(),user_id=uuid.uuid4() if bad=='foreign_asset' else owner,
        status='ready',source_path='source.mp4',duration_ms=39033)
    source=NS(creative_flow_id=uuid.uuid4() if bad=='foreign_flow' else flow.id,asset_id=asset.id)
    path=tmp_path/'source.mp4'
    if bad!='missing_file':path.write_bytes(b'local-fixture')
    monkeypatch.setattr(storage,'path',lambda key:path)
    async def get(model,ident):return {FlowSource:source,MediaAsset:asset}.get(model)
    url,duration=await source_preview(NS(get=get),flow,item)
    if bad=='none':
        assert url==f'/api/studio/assets/{asset.id}/file' and duration==39.033
    else:assert (url,duration)==(None,None)


async def test_analysis_job_fallback_cannot_expose_another_owners_file():
    flow=NS(id=uuid.uuid4(),user_id=uuid.uuid4())
    item=NS(kind='IDEA',source_id=None,analysis_job_id=uuid.uuid4())
    job=NS(user_id=uuid.uuid4(),asset_id=uuid.uuid4())
    async def get(model,ident):
        assert model is StudioMediaJob
        return job
    assert await source_preview(NS(get=get),flow,item)==(None,None)
