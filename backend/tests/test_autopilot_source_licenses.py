"""An open license is provider evidence, never a keyword or blanket user grant."""
from datetime import timedelta
from uuid import UUID,uuid4
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock
import json,hashlib
import httpx,pytest
from app.db.models import CreativeCandidate,utcnow
from app.db.auto_creative_models import CreativeFlow,FlowItem
from app.db.base import SessionMaker
from app.core.config import settings
from app.core.errors import Invalid
from app.services.autopilot_config import state,update_state,configuration,strategy_hash
from app.services.autopilot_source_rights import apply_license,current_license,require_license,attribution
from app.services.creative_mining_provider import YouTubeProvider,ReferenceMetadata
from test_autopilot_contract import setup


def candidate(owner):
    return CreativeCandidate(user_id=owner,provider='youtube',provider_reference_id='a'*11,
        url='https://www.youtube.com/watch?v='+'a'*11,title='Observed sunset',channel_name='Source creator',
        channel_id='UC'+'a'*22,usage_type='REFERENCE_ONLY',metadata_json={
            'providerLicense':'creativeCommon','licenseCheckedAt':utcnow().isoformat()})


def enable_open(flow):
    value=state(flow)['configuration'];value['strategy']['sourcePolicy']='OPEN_LICENSES'
    update_state(flow,configuration=value)
    update_state(flow,confirmedStrategyHash=strategy_hash(configuration(flow)))


async def test_open_license_channel_filter_does_not_claim_user_owns_every_video(auth_client,monkeypatch):
    from app.services.autopilot_service import confirm
    from sqlalchemy import select,func
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,UUID(data['id']))
        value=state(flow)['configuration'];value['strategy'].update(sourcePolicy='OPEN_LICENSES',
            sourceChannelIds=['UC'+'a'*22],sourceRightsConfirmed=False)
        update_state(flow,configuration=value)
        digest=strategy_hash(configuration(flow))
        update_state(flow,interpretationHash=digest,interpretation={'clarification':[]})
        await confirm(s,flow,digest)
        assert state(flow)['confirmedStrategyHash']==digest
        assert not configuration(flow).strategy.source_rights_confirmed
        assert await s.scalar(select(func.count()).select_from(CreativeCandidate))==0


async def test_license_search_reuses_provider_and_requests_actual_video_license():
    requests=[]
    def handle(request):
        requests.append(request)
        if request.url.path.endswith('/search'):
            assert request.url.params['videoLicense']=='creativeCommon'
            return httpx.Response(200,json={'items':[{'id':{'videoId':'a'*11}}]})
        if request.url.path.endswith('/videos'):
            assert 'status' in request.url.params['part'].split(',')
            return httpx.Response(200,json={'items':[{'id':'a'*11,'snippet':{'title':'Source','channelTitle':'Author'},
                'status':{'license':'creativeCommon'}}]})
        return httpx.Response(200,json={'items':[]})
    rows=await YouTubeProvider('fixture-key',transport=httpx.MockTransport(handle)).search('sunset',video_license='creativeCommon')
    assert len(rows)==1 and rows[0].license_checked and rows[0].license=='creativeCommon'
    assert len(requests)==2


async def test_only_confirmed_open_strategy_and_real_fresh_provider_evidence_allow_reuse(auth_client,monkeypatch):
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,UUID(data['id']));row=candidate(flow.user_id)
        assert not apply_license(flow,row)
        enable_open(flow)
        assert apply_license(flow,row)
        assert row.metadata_json['rightsStatus']=='CREATIVE_COMMONS_VERIFIED'
        assert row.metadata_json['rightsVerificationMethod']=='PROVIDER_LICENSE_API'
        assert 'rightsConfirmedBy' not in row.metadata_json
        assert 'Source creator' in row.metadata_json['openLicenseProof']['attribution']
        assert 'Монтаж и оформление изменены' in attribution(row)
        row.metadata_json={**row.metadata_json,'providerLicense':'youtube','rightsStatus':'UNKNOWN'}
        assert not apply_license(flow,row)
        row.metadata_json={**row.metadata_json,'providerLicense':'creativeCommon','rightsStatus':'BLOCKED'}
        assert not apply_license(flow,row)


@pytest.mark.parametrize('bad',[{'provider':'manual'},{'provider_reference_id':'not-a-real-id'},{'channel_name':''}])
def test_wrong_or_incomplete_provider_identity_is_not_license_evidence(bad):
    row=candidate(uuid4())
    for key,value in bad.items():setattr(row,key,value)
    assert not current_license(row)


async def test_stale_license_is_refreshed_and_standard_license_is_blocked(monkeypatch):
    row=candidate(uuid4());row.metadata_json={**row.metadata_json,'licenseCheckedAt':(utcnow()-timedelta(hours=1)).isoformat()}
    source=ReferenceMetadata('youtube','a'*11,row.url,row.title,'',row.channel_id,row.channel_name,None,None,None,None,None,None,None,None,
        license='creativeCommon',license_checked=True)
    monkeypatch.setattr(settings,'youtube_api_key','fixture-key')
    fetch=AsyncMock(return_value=source);monkeypatch.setattr(YouTubeProvider,'get_details',fetch)
    await require_license(None,row);assert current_license(row) and fetch.await_count==1
    await require_license(None,row);assert fetch.await_count==1
    row.metadata_json={**row.metadata_json,'licenseCheckedAt':(utcnow()-timedelta(hours=1)).isoformat()}
    fetch.return_value=replace(source,license='youtube')
    with pytest.raises(Invalid) as exc:await require_license(None,row)
    assert exc.value.code=='SOURCE_LICENSE_UNAVAILABLE' and row.metadata_json['rightsStatus']=='UNKNOWN'


async def test_explicit_source_policy_keeps_existing_strategy_hash(auth_client,monkeypatch):
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,UUID(data['id']));cfg=configuration(flow)
        prior=cfg.strategy.model_dump(mode='json',by_alias=True);prior.pop('sourcePolicy');prior.pop('minViews');prior['campaignId']=str(cfg.campaign_id)
        assert strategy_hash(cfg)==hashlib.sha256(json.dumps(prior,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def test_attribution_survives_custom_caption_and_is_idempotent():
    from app.services.autopilot_actions import with_attribution
    credit=attribution(candidate(uuid4()))
    value=with_attribution('Custom final caption',credit)
    assert value.startswith('Custom final caption') and credit in value
    assert with_attribution(value,credit)==value
    with pytest.raises(Invalid):with_attribution('x'*2200,credit)


async def test_open_sources_do_not_require_per_video_manual_rights_confirmations(auth_client,monkeypatch):
    from app.services.autopilot_service import automatic_blockers
    _,data=await setup(auth_client,monkeypatch)
    monkeypatch.setattr(settings,'auto_creatives_v2_auto_enabled',True)
    monkeypatch.setattr(settings,'auto_creatives_v2_publishing_enabled',True)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,UUID(data['id']));enable_open(flow)
        update_state(flow,calibrationCompleted=10,trialOnly=False)
        assert not await automatic_blockers(s,flow,accounts=['ready'],ready=['ready'])
