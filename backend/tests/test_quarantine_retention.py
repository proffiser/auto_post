from datetime import datetime,UTC,timedelta
from uuid import uuid4
import pytest
from app.db.base import SessionMaker
from app.db.models import MediaAsset,Video,CreativeSource
from app.db.auto_creative_models import VideoSuitabilityAnalysis,FlowSource
from app.services.auto_creative_search import cleanup_quarantine
from app.services.storage import storage
from test_creative_search_gate import strict_flow

async def asset_gate(s,fid,cid,owner,*,quarantine=True,status='REJECT',expiry=None):
    key='studio/quarantine/'+uuid4().hex+'.mp4'
    path=storage.path(key);path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(b'cached-download')
    asset=MediaAsset(user_id=owner,type='video',status='ready',source_path=key,filename='cache.mp4',mime_type='video/mp4',size_bytes=15,metadata_json={'quarantine':quarantine})
    s.add(asset);await s.flush()
    gate=VideoSuitabilityAnalysis(creative_flow_id=fid,candidate_id=cid,asset_id=asset.id,brief_hash=uuid4().hex,status=status,expires_at=expiry or datetime.now(UTC)-timedelta(days=2))
    s.add(gate);await s.flush();return asset,gate,path

async def test_previously_cleared_rows_do_not_starve_expired_files(auth_client,monkeypatch):
    fid,cid,iid,owner=await strict_flow(auth_client,monkeypatch)
    async with SessionMaker() as s:
        for i in range(25):
            s.add(VideoSuitabilityAnalysis(creative_flow_id=fid,candidate_id=cid,brief_hash=uuid4().hex,status='REJECT',expires_at=datetime.now(UTC)-timedelta(days=3)))
        asset,gate,path=await asset_gate(s,fid,cid,owner);await s.commit()
        await cleanup_quarantine(s)
        assert not path.exists() and gate.asset_id is None and asset.metadata_json['quarantineExpired'] is True

async def test_protected_files_do_not_starve_later_expired_downloads(auth_client,monkeypatch):
    fid,cid,iid,owner=await strict_flow(auth_client,monkeypatch)
    async with SessionMaker() as s:
        protected=[]
        for i in range(25):
            asset,gate,path=await asset_gate(s,fid,cid,owner)
            s.add(Video(user_id=owner,source_path=asset.source_path));protected.append(path)
        asset,gate,path=await asset_gate(s,fid,cid,owner,expiry=datetime.now(UTC)-timedelta(days=1));await s.commit()
        await cleanup_quarantine(s)
        assert not path.exists() and all(p.exists() for p in protected)

@pytest.mark.parametrize('kind',['promoted','flow_source','creative_source','other_pass','running_analysis','unexpired','shared_file'])
async def test_reusable_or_active_media_is_never_deleted(auth_client,monkeypatch,kind):
    fid,cid,iid,owner=await strict_flow(auth_client,monkeypatch)
    async with SessionMaker() as s:
        asset,gate,path=await asset_gate(s,fid,cid,owner,quarantine=kind!='promoted',expiry=datetime.now(UTC)+timedelta(days=1) if kind=='unexpired' else None)
        if kind=='flow_source':s.add(FlowSource(creative_flow_id=fid,asset_id=asset.id))
        if kind=='creative_source':s.add(CreativeSource(user_id=owner,asset_id=asset.id))
        if kind in ('other_pass','running_analysis'):
            s.add(VideoSuitabilityAnalysis(creative_flow_id=fid,candidate_id=cid,asset_id=asset.id,brief_hash=uuid4().hex,status='PASS' if kind=='other_pass' else 'ANALYZING',expires_at=datetime.now(UTC)-timedelta(days=1)))
        if kind=='shared_file':s.add(MediaAsset(user_id=owner,type='video',status='ready',source_path=asset.source_path,filename='shared.mp4',mime_type='video/mp4',size_bytes=15,metadata_json={}))
        await s.commit();await cleanup_quarantine(s)
        assert path.exists() and gate.asset_id==asset.id and asset.status=='ready'
