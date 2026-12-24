"""Phone evidence must replace stale login claims in the account list."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from app.db.base import SessionMaker
from app.db.models import Account, AccountStatus, Platform, PublishVia, VmosTask
from app.core.config import settings
from app.services import monitoring, vmos_tasks, vmos_tiktok
from app.services.vmos_profile_phone import TikTokAccountMissing


class PhoneClient:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None


@pytest.fixture(autouse=True)
def phone_publishing_enabled(monkeypatch):
    monkeypatch.setattr(settings, "vmos_publishing_enabled", True)


async def create_phone_account(auth_client, handle="session_sync"):
    created = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": handle, "password": "test-password",
        "vmosPadCode": "PAD-SYNC", "publishVia": "vmos",
    })
    assert created.status_code == 201, created.text
    account_id = UUID(created.json()["id"])
    confirmed = await auth_client.post(
        f"/accounts/{account_id}/vmos/manual-login-confirmed")
    assert confirmed.status_code == 200, confirmed.text
    return account_id


@pytest.mark.asyncio
async def test_background_phone_check_is_not_reported_as_password_login(auth_client):
    account_id = await create_phone_account(auth_client, "checking_status")
    async with SessionMaker() as session:
        task = VmosTask(id=-814001, account_id=account_id, pad_code="PAD-SYNC",
                        operation="session_check", status="processing",
                        created_at=datetime.now(UTC))
        session.add(task)
        await session.commit()
    response = await auth_client.get("/accounts")
    assert response.json()["items"][0]["vmosLoginState"] == "checking"
    async with SessionMaker() as session:
        task = await session.get(VmosTask, -814001)
        task.status = "success"
        task.finished_at = datetime.now(UTC)
        await session.commit()
    response = await auth_client.get("/accounts")
    assert response.json()["items"][0]["vmosLoginState"] == "success"
    async with SessionMaker() as session:
        session.add(VmosTask(id=-814002, account_id=account_id, pad_code="PAD-SYNC",
                             operation="login_prepare", status="processing",
                             created_at=datetime.now(UTC)))
        await session.commit()
    response = await auth_client.get("/accounts")
    assert response.json()["items"][0]["vmosLoginState"] == "processing"


@pytest.mark.asyncio
async def test_missing_phone_account_invalidates_old_login_and_stops_warmup(auth_client, monkeypatch):
    account_id = await create_phone_account(auth_client)

    class MissingPhone:
        def __init__(self, *_args):
            pass

        async def verify_account(self):
            raise TikTokAccountMissing("Нужный TikTok-аккаунт не найден на телефоне")

    monkeypatch.setattr(vmos_tiktok, "client", lambda: PhoneClient())
    monkeypatch.setattr(vmos_tasks, "TikTokPhone", MissingPhone)
    checked = await auth_client.post(f"/accounts/{account_id}/check")
    assert checked.status_code == 200, checked.text
    assert checked.json()["vmosLoginState"] == "required"
    assert checked.json()["hasVmosManualLogin"] is False
    assert "не найден" in checked.json()["vmosLoginError"]

    listed = await auth_client.get("/accounts")
    assert listed.json()["items"][0]["vmosLoginState"] == "required"
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        assert account.vmos_manual_login_verified_at is None
        assert await vmos_tasks.has_current_login(session, account) is False


@pytest.mark.asyncio
async def test_phone_check_failure_keeps_prior_login_proof(auth_client, monkeypatch):
    account_id = await create_phone_account(auth_client, "review_sync")

    class UnavailablePhone:
        def __init__(self, *_args):
            pass

        async def verify_account(self):
            raise RuntimeError("temporary VMOS error")

    monkeypatch.setattr(vmos_tiktok, "client", lambda: PhoneClient())
    monkeypatch.setattr(vmos_tasks, "TikTokPhone", UnavailablePhone)
    checked = await auth_client.post(f"/accounts/{account_id}/check")
    assert checked.status_code == 200, checked.text
    assert checked.json()["status"] != "banned"
    assert checked.json()["vmosLoginState"] == "success"
    assert "temporary VMOS error" not in checked.json()["vmosLoginError"]
    listed = await auth_client.get("/accounts")
    assert listed.json()["items"][0]["vmosLoginState"] == "success"
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        assert await vmos_tasks.has_current_login(session, account) is True


@pytest.mark.asyncio
async def test_transport_failure_cannot_restore_an_account_with_security_challenge(auth_client, monkeypatch):
    account_id=await create_phone_account(auth_client,'challenge_then_outage')
    async with SessionMaker() as session:
        account=await session.get(Account,account_id)
        account.vmos_manual_login_verified_at=None
        now=datetime.now(UTC)
        session.add_all([
            VmosTask(id=-834001,account_id=account_id,pad_code='PAD-SYNC',operation='session_check',
                     status='success',created_at=now-timedelta(minutes=4),finished_at=now-timedelta(minutes=3)),
            VmosTask(id=-834002,account_id=account_id,pad_code='PAD-SYNC',operation='session_check',
                     status='failed',error_code='SECURITY_CHALLENGE',error_message='Phone verification required',
                     created_at=now-timedelta(minutes=2),finished_at=now-timedelta(minutes=1)),
        ])
        await session.commit()
    class UnavailablePhone:
        def __init__(self,*_args):pass
        async def verify_account(self):raise RuntimeError('temporary VMOS error')
    monkeypatch.setattr(vmos_tiktok,'client',lambda:PhoneClient())
    monkeypatch.setattr(vmos_tasks,'TikTokPhone',UnavailablePhone)
    checked=await auth_client.post(f'/accounts/{account_id}/check')
    assert checked.status_code==200
    assert checked.json()['vmosLoginState']=='needs_review'
    assert checked.json()['hasVmosLogin'] is False
    listed=await auth_client.get('/accounts')
    assert listed.json()['items'][0]['vmosLoginState']=='needs_review'
    async with SessionMaker() as session:
        assert not await vmos_tasks.has_current_login(session,await session.get(Account,account_id))


@pytest.mark.asyncio
async def test_phone_security_challenge_invalidates_verification(auth_client,monkeypatch):
    from app.services.vmos_phone_instagram import InstagramSecurityChallenge
    account_id=await create_phone_account(auth_client,'security_check')
    class ChallengePhone:
        def __init__(self,*_args):pass
        async def verify_account(self):raise InstagramSecurityChallenge('Phone verification required')
    monkeypatch.setattr(vmos_tiktok,'client',lambda:PhoneClient())
    monkeypatch.setattr(vmos_tasks,'TikTokPhone',ChallengePhone)
    checked=await auth_client.post(f'/accounts/{account_id}/check')
    assert checked.status_code==200 and checked.json()['vmosLoginState']=='needs_review'
    assert not checked.json()['hasVmosManualLogin']


@pytest.mark.asyncio
async def test_phone_check_ocr_outage_keeps_previous_phone_verification(auth_client, monkeypatch):
    account_id = await create_phone_account(auth_client, "ocr_sync")
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        account.vmos_manual_login_verified_at = None
        session.add(VmosTask(
            id=-123459, account_id=account_id, pad_code="PAD-SYNC",
            operation="session_check", status="success",
            created_at=datetime.now(UTC) - timedelta(minutes=2),
            finished_at=datetime.now(UTC) - timedelta(minutes=1),
        ))
        await session.commit()

    class UnavailablePhone:
        def __init__(self, *_args):
            pass

        async def verify_account(self):
            raise RuntimeError("temporary OCR error")

    monkeypatch.setattr(vmos_tiktok, "client", lambda: PhoneClient())
    monkeypatch.setattr(vmos_tasks, "TikTokPhone", UnavailablePhone)
    checked = await auth_client.post(f"/accounts/{account_id}/check")
    assert checked.status_code == 200, checked.text
    assert checked.json()["vmosLoginState"] == "success"
    listed = await auth_client.get("/accounts")
    assert listed.json()["items"][0]["vmosLoginState"] == "success"
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        assert await vmos_tasks.has_current_login(session, account) is True


@pytest.mark.asyncio
async def test_successful_phone_check_restores_site_state(auth_client, monkeypatch):
    account_id = await create_phone_account(auth_client, "restored_sync")
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        account.vmos_manual_login_verified_at = None
        session.add(VmosTask(
            id=-123456, account_id=account_id, pad_code="PAD-SYNC",
            operation="session_check", status="failed",
            error_code="ACCOUNT_NOT_ON_DEVICE",
            created_at=datetime.now(UTC) - timedelta(minutes=2),
        ))
        await session.commit()

    class VerifiedPhone:
        def __init__(self, *_args):
            pass

        async def verify_account(self):
            return False

    monkeypatch.setattr(vmos_tiktok, "client", lambda: PhoneClient())
    monkeypatch.setattr(vmos_tasks, "TikTokPhone", VerifiedPhone)
    checked = await auth_client.post(f"/accounts/{account_id}/check")
    assert checked.status_code == 200, checked.text
    assert checked.json()["vmosLoginState"] == "success"
    assert checked.json()["vmosLoginCheckedAt"] is not None
    listed = await auth_client.get("/accounts")
    assert listed.json()["items"][0]["hasVmosLogin"] is True


@pytest.mark.asyncio
async def test_instagram_phone_login_state_follows_phone_evidence(auth_client, monkeypatch):
    created = await auth_client.post("/accounts", json={
        "platform": "instagram", "username": "instagram_phone",
        "password": "test-password", "publishVia": "browser",
    })
    assert created.status_code == 201, created.text
    account_id = UUID(created.json()["id"])
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        account.publish_via = PublishVia.vmos
        account.vmos_pad_code = "PAD-SYNC"
        account.status = AccountStatus.paused
        await session.commit()

    listed = await auth_client.get("/accounts")
    assert listed.status_code == 200
    item = listed.json()["items"][0]
    assert item["status"] == "paused"
    assert item["vmosLoginState"] == "required"
    assert item["vmosLoginError"] is None

    resumed = await auth_client.patch(f"/accounts/{account_id}", json={"status": "active"})
    assert resumed.status_code == 200, resumed.text
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        account.vmos_manual_login_verified_at = datetime.now(UTC)
        await session.commit()
    listed = await auth_client.get("/accounts")
    item = listed.json()["items"][0]
    assert item["status"] == "active"
    assert item["hasVmosManualLogin"] is True
    assert item["vmosLoginState"] == "success"

    class VerifiedInstagramPhone:
        def __init__(self, *_args, **_kwargs):
            pass

        async def verify_account(self):
            return None

    monkeypatch.setattr(vmos_tiktok, "client", lambda: PhoneClient())
    monkeypatch.setattr(vmos_tasks, "InstagramPhone", VerifiedInstagramPhone)
    checked = await auth_client.post(f"/accounts/{account_id}/check")
    assert checked.status_code == 200, checked.text
    assert checked.json()["vmosLoginState"] == "success"

    browser_check = AsyncMock(side_effect=AssertionError("Browser should not check phone login"))
    monkeypatch.setitem(monitoring.ПРОВЕРЯЮЩИЕ, Platform.instagram, browser_check)
    await monitoring.check_account_task(str(account_id))
    browser_check.assert_not_awaited()


@pytest.mark.asyncio
async def test_browser_monitoring_never_checks_vmos_tiktok(auth_client, monkeypatch):
    account_id = await create_phone_account(auth_client, "mobile_monitor")
    browser_check = AsyncMock(side_effect=AssertionError("browser opened"))
    monkeypatch.setattr("app.services.tiktok_publisher.check_account", browser_check)
    await monitoring.check_account_task(str(account_id))
    browser_check.assert_not_awaited()
