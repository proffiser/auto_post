"""Selecting an existing licensed asset retains its channel identity and attribution."""
from uuid import UUID
import pytest
from sqlalchemy import select
from app.core.errors import Invalid
from app.db.base import SessionMaker
from app.db.models import CreativeCandidate,MediaAsset,utcnow
from app.db.auto_creative_models import CreativeFlow,FlowSource
from app.services.autopilot_config import state,update_state,configuration,strategy_hash
from app.services.autopilot_service import confirm
from test_autopilot_contract import setup


@pytest.mark.parametrize('changed',[False,True])
async def test_selected_import_preserves_binding_and_credit_or_blocks_changed_bytes(auth_client,monkeypatch,changed):
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,UUID(data['id']))
        asset=MediaAsset(user_id=flow.user_id,type='video',source_path='fixtures/licensed.mp4',filename='licensed.mp4',
            mime_type='video/mp4',size_bytes=1,duration_ms=48000,status='ready',
            metadata_json={'usageType':'REFERENCE_ONLY','videoGateChecksum':'original'})
        candidate=CreativeCandidate(user_id=flow.user_id,provider='youtube',provider_reference_id='a'*11,
            url='https://www.youtube.com/watch?v='+'a'*11,title='Original source',
            metadata_json={'rightsStatus':'CREATIVE_COMMONS_VERIFIED','openLicenseProof':{'attribution':'Original author credit'}})
        old=CreativeFlow(user_id=flow.user_id,name='Prior licensed import',status='PAUSED',settings_json={})
        s.add_all([asset,candidate,old]);await s.flush()
        prior=FlowSource(creative_flow_id=old.id,asset_id=asset.id,candidate_id=candidate.id,
            usage_type='CREATIVE_COMMONS_VERIFIED',rights_status='CREATIVE_COMMONS_VERIFIED',
            rights_confirmed=True,rights_confirmed_by=flow.user_id,rights_confirmed_at=utcnow(),
            origin='DISCOVERED_VIDEO',usage_mode='DIRECT_SOURCE',
            metadata_json={'candidateId':str(candidate.id),'checksum':'changed' if changed else 'original'})
        s.add(prior);await s.flush()
        cfg=state(flow)['configuration'];cfg['strategy'].update(sourceAssetIds=[str(asset.id)],sourceRightsConfirmed=True)
        update_state(flow,configuration=cfg)
        digest=strategy_hash(configuration(flow));update_state(flow,interpretationHash=digest,interpretation={'clarification':[]})
        if changed:
            with pytest.raises(Invalid) as exc:await confirm(s,flow,digest)
            assert exc.value.code=='SOURCE_PROVENANCE_CHANGED'
            assert not await s.scalar(select(FlowSource).where(FlowSource.creative_flow_id==flow.id))
        else:
            await confirm(s,flow,digest)
            chosen=await s.scalar(select(FlowSource).where(FlowSource.creative_flow_id==flow.id))
            assert chosen.asset_id==asset.id and chosen.candidate_id==candidate.id
            assert chosen.origin=='DISCOVERED_VIDEO' and chosen.rights_status=='CREATIVE_COMMONS_VERIFIED'
            assert chosen.metadata_json['sourceAttribution']=='Original author credit'
            assert chosen.metadata_json['autopilotSelectedAsset']
            await confirm(s,flow,digest)
            assert len(list(await s.scalars(select(FlowSource).where(FlowSource.creative_flow_id==flow.id))))==1
            candidate.metadata_json={'rightsStatus':'BLOCKED'};await s.flush();await s.refresh(asset)
            from app.services.auto_creatives import usable_source
            with pytest.raises(Invalid):await usable_source(s,flow)
