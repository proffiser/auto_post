from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.db.base import SessionMaker
from app.db.models import Account, AccountStatus, VmosTask
from app.db.onboarding_models import AppInstance
from app.db.tiktok_onboarding_models import TikTokOnboardingAccount
from app.services import app_instance_release as release, vmos_tasks, vmos_android_profiles
from app.services.tiktok_auth_phone import TikTokLoginPhone
from app.services.onboarding_geo import OnboardingError, place_accounts
from tests.test_tiktok_inventory import pool


def fake_phone(monkeypatch, answers):
    client = SimpleNamespace(phone_command=AsyncMock(return_value=""))
    @asynccontextmanager
    async def context(): yield client
    monkeypatch.setattr(release.vmos_tiktok, "client", context)
    phone = SimpleNamespace(existing_session=AsyncMock(side_effect=answers))
    monkeypatch.setattr(release, "TikTokLoginPhone", lambda *args, **kwargs: phone)
    return phone, client


async def test_stopped_secondary_user_uses_profile_launcher(monkeypatch):
    launch = AsyncMock()
    monkeypatch.setattr(vmos_android_profiles, "open_profile", launch)
    client = object()
    phone = TikTokLoginPhone(client, "QA-PAD", "synthetic_user", android_user_id=23,
                            package_name="com.example.tiktok")
    await phone._open_app()
    launch.assert_awaited_once_with(client, "QA-PAD", 23, "com.example.tiktok")


async def test_new_account_never_uses_remembered_login_button():
    phone = TikTokLoginPhone(object(), "QA-PAD", "new_synthetic_user", android_user_id=23)
    def node(text, bounds):
        return {"text": text, "class": "android.widget.Button", "bounds": bounds,
                "enabled": "true", "clickable": "true"}
    title = node("С возвращением!", "[90,1165][990,1272]")
    login = node("Войти", "[169,1480][911,1615]")
    another = node("Добавьте еще один аккаунт", "[169,1615][911,1750]")
    phone.read = AsyncMock(side_effect=[([title, login, another], None), OnboardingError("TEST_STOP")])
    phone.tap_node = AsyncMock()
    before_submit = AsyncMock()
    with pytest.raises(OnboardingError):
        await phone.password_login("synthetic_password", before_submit)
    phone.tap_node.assert_awaited_once_with(another)
    before_submit.assert_not_awaited()


async def test_release_requires_persistent_logout_and_preserves_other_copies(auth_client, monkeypatch, pool):
    phone, client = fake_phone(monkeypatch, [False, False])
    response = await auth_client.post(f"/tiktok-onboarding/app-instances/{pool.assigned}/release")
    assert response.status_code == 200, response.text
    assert phone.existing_session.await_count == 2
    client.phone_command.assert_awaited_once()
    assert "--user 14" in client.phone_command.call_args.args[1]
    async with SessionMaker() as s:
        slot = await s.get(AppInstance, pool.assigned)
        account = await s.get(Account, pool.active)
        assert slot.status == "FREE_CLEAN" and slot.session_status == "NOT_LOGGED_IN"
        assert slot.assigned_account_id is None and slot.role == "PRODUCTION"
        assert account.status is AccountStatus.paused
        assert account.vmos_pad_code is None and account.vmos_android_user_id is None
        assert not await vmos_tasks.has_current_login(s, account)
        assert (await s.get(AppInstance, pool.original)).role == "CONTROL"
        assert not list(await s.scalars(select(VmosTask).where(VmosTask.status == "processing")))
        waiting = await s.get(TikTokOnboardingAccount, pool.waiting)
        assigned = await place_accounts(s, pool.owner, [waiting])
        assert assigned[0]["assigned"] and waiting.app_instance_id == slot.id


@pytest.mark.parametrize("answers", [[True], [False, True], [OnboardingError("UNKNOWN_SCREEN")]])
async def test_active_or_unknown_session_keeps_binding(auth_client, monkeypatch, pool, answers):
    fake_phone(monkeypatch, answers)
    response = await auth_client.post(f"/tiktok-onboarding/app-instances/{pool.assigned}/release")
    assert response.status_code >= 400
    async with SessionMaker() as s:
        slot = await s.get(AppInstance, pool.assigned)
        account = await s.get(Account, pool.active)
        assert slot.assigned_account_id == account.id and slot.status == "ACTIVE"
        assert account.vmos_pad_code == "inventory-pad" and account.vmos_android_user_id == 14
        assert not list(await s.scalars(select(VmosTask).where(VmosTask.status == "processing")))


async def test_busy_phone_cannot_release_copy(auth_client, monkeypatch, pool):
    phone, _ = fake_phone(monkeypatch, [False, False])
    async with SessionMaker() as s:
        s.add(VmosTask(id=1234, account_id=pool.active, pad_code="inventory-pad",
                      operation="publish_direct", status="processing"))
        await s.commit()
    response = await auth_client.post(f"/tiktok-onboarding/app-instances/{pool.assigned}/release")
    assert response.status_code >= 400
    phone.existing_session.assert_not_awaited()


async def test_original_cannot_be_freed_for_production(auth_client, monkeypatch, pool):
    phone, _ = fake_phone(monkeypatch, [False, False])
    response = await auth_client.post(f"/tiktok-onboarding/app-instances/{pool.original}/release")
    assert response.status_code >= 400
    phone.existing_session.assert_not_awaited()
