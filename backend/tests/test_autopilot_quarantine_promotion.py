"""A selected, permitted cached file crosses quarantine only after its own gate."""
import pytest
from app.core.errors import Invalid
from app.db.base import SessionMaker
from app.db.models import MediaAsset
from app.db.auto_creative_models import CreativeFlow,FlowItem,FlowSource,VideoSuitabilityAnalysis
from app.services import auto_creatives as auto
from test_autopilot_retained_source import retained_fixture


@pytest.mark.parametrize('status',['PASS','WARN'])
async def test_checked_permitted_cached_file_reaches_existing_studio(auth_client,monkeypatch,status):
    from app.api.routes import studio
    from app.schemas.studio import StudioProjectCreate
    from types import SimpleNamespace
    fid,iid,_,gid,_,aid=await retained_fixture(auth_client,monkeypatch,'ready')
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,fid);item=await session.get(FlowItem,iid)
        gate=await session.get(VideoSuitabilityAnalysis,gid);gate.status=status
        source=FlowSource(creative_flow_id=fid,candidate_id=item.candidate_id,asset_id=aid,
            usage_type='LICENSED',rights_status='LICENSED',rights_confirmed=True,usage_mode='DIRECT_SOURCE')
        session.add(source);await session.flush();item.source_id=source.id
        _,asset=await auto.usable_source(session,flow,item)
        assert asset.id==aid and asset.metadata_json['quarantine'] is False
        assert asset.metadata_json['videoGateApprovedForFlow']==str(fid)
        project=await studio.create_project(StudioProjectCreate(name='Checked cached source',asset_ids=[str(aid)]),
            SimpleNamespace(id=flow.user_id),session)
        assert project.asset_ids==[str(aid)]


@pytest.mark.parametrize('problem,code',[
    ('changed','SOURCE_FILE_CHANGED'),('reject','VIDEO_GATE_REQUIRED'),
    ('incomplete','VIDEO_GATE_INCOMPLETE'),('wrong_flow','VIDEO_GATE_REQUIRED'),
    ('expired','SOURCE_FILE_INVALID'),('rights','NO_USABLE_SOURCE'),
])
async def test_quarantine_cannot_be_cleared_by_stale_gate_or_missing_rights(auth_client,monkeypatch,problem,code):
    fid,iid,_,gid,_,aid=await retained_fixture(auth_client,monkeypatch,'ready')
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,fid);item=await session.get(FlowItem,iid)
        gate=await session.get(VideoSuitabilityAnalysis,gid);asset=await session.get(MediaAsset,aid)
        source=FlowSource(creative_flow_id=fid,candidate_id=item.candidate_id,asset_id=aid,
            usage_type='LICENSED',rights_status='LICENSED',rights_confirmed=problem!='rights',usage_mode='DIRECT_SOURCE')
        session.add(source);await session.flush();item.source_id=source.id
        if problem=='changed':gate.result_json={**gate.result_json,'checksum':'different'}
        if problem=='reject':gate.status='REJECT'
        if problem=='incomplete':gate.result_json={**gate.result_json,'sampling_complete':False}
        if problem=='wrong_flow':
            other=CreativeFlow(user_id=flow.user_id,name='Other flow',settings_json=flow.settings_json)
            session.add(other);await session.flush();gate.creative_flow_id=other.id
        if problem=='expired':asset.metadata_json={**asset.metadata_json,'quarantineExpired':True}
        await session.flush()
        with pytest.raises(Invalid) as exc:await auto.usable_source(session,flow,item)
        assert exc.value.code==code
        assert asset.metadata_json['quarantine'] is True
