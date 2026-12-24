"""An active autopilot refreshes stale phone inventory without opening the app."""
from datetime import timedelta
from unittest.mock import AsyncMock
import pytest
from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import Account,PublishVia,utcnow
from app.db.onboarding_models import OnboardingDevice
from app.db.auto_creative_models import CreativeFlow
from app.services.autopilot_accounts import refresh_selected_devices,account_pool
from app.services import instagram_onboarding,vmos_tasks
from test_autopilot_publishing import publication_fixture


async def device_fixture(client,monkeypatch,*,age=7):
    data=await publication_fixture(client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow']);a=await s.get(Account,data['account'])
        a.publish_via=PublishVia.vmos;a.vmos_pad_code='autopilot-device-fixture'
        device=OnboardingDevice(user_id=flow.user_id,provider='VMOS',provider_ref=a.vmos_pad_code,
            device_name='Fixture',status='ONLINE',health_status='HEALTHY',last_seen_at=utcnow()-timedelta(hours=age),
            observed_environment={'existingGeoEvidence':True})
        other=OnboardingDevice(user_id=flow.user_id,provider='VMOS',provider_ref='unselected-device',device_name='Other',status='OFFLINE')
        s.add_all([device,other]);await s.commit()
        return {**data,'device':device.id,'other':other.id}


async def test_selected_stale_device_is_refreshed_and_becomes_ready(auth_client,monkeypatch):
    data=await device_fixture(auth_client,monkeypatch)
    monkeypatch.setattr(settings,'vmos_publishing_enabled',True)
    monkeypatch.setattr(vmos_tasks,'has_current_login',AsyncMock(return_value=True))
    async def probe(session,device):
        assert device.id==data['device']
        device.status='ONLINE';device.health_status='HEALTHY';device.last_seen_at=utcnow()
    mocked=AsyncMock(side_effect=probe);monkeypatch.setattr(instagram_onboarding,'refresh_device',mocked)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow'])
        assert not (await account_pool(s,flow))[1]
        assert await refresh_selected_devices(s,flow)==1
        assert len((await account_pool(s,flow))[1])==1
        assert (await s.get(OnboardingDevice,data['device'])).observed_environment['existingGeoEvidence']
        assert (await s.get(OnboardingDevice,data['other'])).status=='OFFLINE'
        assert mocked.await_count==1


async def test_fresh_inventory_does_not_make_provider_calls(auth_client,monkeypatch):
    data=await device_fixture(auth_client,monkeypatch,age=1)
    mocked=AsyncMock();monkeypatch.setattr(instagram_onboarding,'refresh_device',mocked)
    async with SessionMaker() as s:
        assert await refresh_selected_devices(s,await s.get(CreativeFlow,data['flow']))==0
    mocked.assert_not_awaited()


async def test_provider_outage_is_bounded_and_does_not_overwrite_device_evidence(auth_client,monkeypatch):
    data=await device_fixture(auth_client,monkeypatch)
    mocked=AsyncMock(side_effect=RuntimeError('private-provider-error'))
    monkeypatch.setattr(instagram_onboarding,'refresh_device',mocked)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow']);now=utcnow()
        assert await refresh_selected_devices(s,flow,now=now)==1
        assert await refresh_selected_devices(s,flow,now=now+timedelta(minutes=1))==0
        assert await refresh_selected_devices(s,flow,now=now+timedelta(minutes=6))==1
        device=await s.get(OnboardingDevice,data['device'])
        assert device.observed_environment['existingGeoEvidence']
        assert device.observed_environment['autopilotReadinessProbe']['errorType']=='RuntimeError'
        assert 'private-provider-error' not in str(device.observed_environment)
        assert mocked.await_count==2


async def test_start_refreshes_the_selected_phone_before_automatic_readiness_check(auth_client,monkeypatch):
    data=await device_fixture(auth_client,monkeypatch)
    monkeypatch.setattr(settings,'vmos_publishing_enabled',True)
    monkeypatch.setattr(vmos_tasks,'has_current_login',AsyncMock(return_value=True))
    async def probe(session,device):device.last_seen_at=utcnow();device.status='ONLINE'
    mocked=AsyncMock(side_effect=probe);monkeypatch.setattr(instagram_onboarding,'refresh_device',mocked)
    from app.services.autopilot_service import start
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow']);flow.status='PAUSED'
        await start(s,flow)
        assert flow.status=='ACTIVE' and len((await account_pool(s,flow))[1])==1
        mocked.assert_awaited_once()
