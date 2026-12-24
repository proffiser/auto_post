from unittest.mock import AsyncMock
from sqlalchemy import select, func
from app.db.base import SessionMaker
from app.db.models import Account, Platform
from app.db.onboarding_models import AppInstance, AccountDeviceHistory, OnboardingDevice
from app.services import vmos_tiktok
from tests.test_tiktok_inventory import pool, Phone


async def test_discovered_copy_keeps_exact_existing_canonical_owner(auth_client, monkeypatch, pool):
    async with SessionMaker() as s:
        slot = await s.get(AppInstance, pool.assigned)
        await s.delete(slot)
        before = await s.scalar(select(func.count()).select_from(Account))
        await s.commit()
    phone = Phone()
    monkeypatch.setattr(vmos_tiktok, "client", lambda: phone)
    for _ in range(2):
        response = await auth_client.post(f"/tiktok-onboarding/devices/{pool.device}/inventory")
        assert response.status_code == 200, response.text
    async with SessionMaker() as s:
        slots = list(await s.scalars(select(AppInstance).where(AppInstance.assigned_account_id == pool.active)))
        assert len(slots) == 1 and slots[0].android_user_id == 14
        assert slots[0].role == "PRODUCTION" and slots[0].status == "ACTIVE"
        assert await s.scalar(select(func.count()).select_from(Account)) == before
        histories = list(await s.scalars(select(AccountDeviceHistory).where(AccountDeviceHistory.account_id == pool.active)))
        assert len(histories) == 1
        unknown = await s.scalar(select(AppInstance).where(AppInstance.android_user_id == 15))
        assert unknown.assigned_account_id is None and unknown.status == "DISCOVERED_UNMANAGED"


async def test_new_device_capacity_cannot_be_less_than_its_existing_accounts(auth_client, monkeypatch, pool):
    async with SessionMaker() as s:
        for i in range(6):
            s.add(Account(user_id=pool.owner, platform=Platform.tiktok, login=f"legacy_{i}",
                password_encrypted="synthetic", vmos_pad_code="legacy-capacity-pad", vmos_android_user_id=i+20))
        await s.commit()
    phone = Phone()
    phone.list_devices = AsyncMock(return_value=[{"padCode": "legacy-capacity-pad", "padName": "QA legacy",
                                                  "status": 1, "cvmStatus": 100}])
    monkeypatch.setattr(vmos_tiktok, "client", lambda: phone)
    response = await auth_client.post("/tiktok-onboarding/devices/sync")
    assert response.status_code == 200, response.text
    async with SessionMaker() as s:
        device = await s.scalar(select(OnboardingDevice).where(OnboardingDevice.provider_ref == "legacy-capacity-pad"))
        assert device.account_capacity == 6
