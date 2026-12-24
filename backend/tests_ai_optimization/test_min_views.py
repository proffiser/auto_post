"""Popularity constraints reject before paid ranking and preserve confirmed topics."""
import hashlib,json,uuid
from types import SimpleNamespace
import pytest
from app.schemas.autopilot import AutopilotInput,ContentStrategy,CampaignProfile
from app.schemas.creative_search import SearchBrief
from app.services.autopilot_config import legacy_settings,strategy_hash
from app.services.creative_search import brief_for,metadata_rejection
from app.services.discovery_local_filter import filter_and_rank

def draft(minimum=0):
    return AutopilotInput(name='Sport',campaign_id=uuid.UUID(int=1),
        strategy=ContentStrategy(topic_description='Tennis rallies',min_views=minimum))

def candidate(views):
    return SimpleNamespace(views=views,views_velocity=None,channel_id=None,channel_name='Court',
        duration_seconds=25,published_at=None,metadata_json={},title='Tennis rally',
        provider='youtube',provider_reference_id=str(views),url='https://youtu.be/'+str(views))

@pytest.mark.parametrize(('views','rejected'),[(325,True),(99999,True),(100000,False),(100001,False),(None,True)])
def test_boundary_and_unknown_views_are_filtered_before_semantic_ranking(views,rejected):
    brief=SearchBrief(topic_description='Tennis',min_views=100000)
    c=candidate(views);row=(SimpleNamespace(data_json={}),c)
    accepted,removed=filter_and_rank([row],brief)
    assert bool(removed)==rejected
    assert bool(accepted)!=rejected

def test_disabled_filter_accepts_unknown_and_small_counts():
    brief=SearchBrief(topic_description='Tennis',min_views=0)
    assert metadata_rejection(candidate(None),brief) is None
    assert metadata_rejection(candidate(325),brief) is None

@pytest.mark.parametrize('bad',[-1,1.5,True,'100000',1_000_000_000_001])
def test_invalid_threshold_rejected(bad):
    with pytest.raises(ValueError):ContentStrategy(topic_description='Sport',minViews=bad)

def test_filter_survives_contract_translation_and_saved_config_is_authoritative():
    value=draft(100000);settings=legacy_settings(value,CampaignProfile(name='Sport'))
    assert settings['searchBrief']['minViews']==100000
    settings['searchBrief']['minViews']=0  # Old serialized adapter must not bypass the saved v2 filter.
    flow=SimpleNamespace(settings_json=settings,name='Sport',campaign_id=None)
    assert brief_for(flow).min_views==100000

def test_local_threshold_does_not_repeat_ai_interpretation_or_reset_calibration():
    original=draft();fingerprint=strategy_hash(original)
    old=original.strategy.model_dump(mode='json',by_alias=True)
    old.pop('minViews');old.pop('sourcePolicy');old['campaignId']=str(original.campaign_id)
    assert fingerprint==hashlib.sha256(json.dumps(old,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    prior={'autopilot':{'confirmedStrategyHash':fingerprint,'calibrationCompleted':7,'calibrationApprovals':{'x':True}}}
    settings=legacy_settings(draft(500000),CampaignProfile(name='Sport'),prior)
    assert settings['autopilot']['confirmedStrategyHash']==fingerprint
    assert settings['autopilot']['calibrationCompleted']==7
    assert settings['autopilot']['calibrationApprovals']=={'x':True}

@pytest.mark.asyncio
async def test_save_threshold_preserves_existing_previews_and_calibration(monkeypatch):
    from app.services import autopilot_service as service,autopilot_accounts
    owner=uuid.uuid4();original=draft();fingerprint=strategy_hash(original)
    profile=CampaignProfile(name='Sport')
    saved=legacy_settings(original,profile,{'autopilot':{'confirmedStrategyHash':fingerprint,
        'calibrationCompleted':7,'calibrationApprovals':{'x':True}}})
    flow=SimpleNamespace(user_id=owner,name='Sport',status='PAUSED',settings_json=saved,id=uuid.uuid4())
    async def campaign(*a):return SimpleNamespace(settings_json=profile.model_dump(mode='json',by_alias=True))
    async def noop(*a):pass
    class Session:
        async def scalar(self,*a):return None
        async def flush(self):pass
        async def scalars(self,*a):raise AssertionError('Popularity-only edit must not supersede previews or cancel placements')
    monkeypatch.setattr(service,'require_enabled',lambda:None)
    monkeypatch.setattr(service,'own_campaign',campaign)
    monkeypatch.setattr(service,'validate_assets',noop)
    monkeypatch.setattr(service,'validate_examples',noop)
    monkeypatch.setattr(autopilot_accounts,'selected_accounts',noop)
    await service.save(Session(),owner,draft(100000),flow)
    assert flow.status=='PAUSED'
    assert flow.settings_json['autopilot']['calibrationCompleted']==7
    assert flow.settings_json['autopilot']['confirmedStrategyHash']==fingerprint
