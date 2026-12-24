"""Phone binding and warmup completion are owned and recorded once."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select

from app.db.base import SessionMaker
from app.db.models import (Account, AccountMailbox, MediaAsset, PublishVia, StudioAssetStatus,
                           StudioAssetType, VmosTask, WarmupAction, WarmupKind)
from app.services import vmos_tiktok, vmos_tasks
from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_profile_phone import TikTokAccountMismatch, TikTokUsernameUnavailable
from app.services.storage import storage
from app.core.crypto import encrypt
from app.core.config import settings
from uuid import UUID, uuid4


class FakeClient:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def flow_status(self, task_id):
        assert task_id == 123
        return {"id": 123, "deviceId": "PAD-1", "status": "success"}


@pytest.mark.asyncio
async def test_profile_timeout_preserves_saved_fields_and_recent_progress(auth_client):
    created = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "progress_account", "password": "synthetic",
        "vmosPadCode": "PAD-PROGRESS", "publishVia": "browser",
    })
    account_id = UUID(created.json()["id"])
    now = datetime.now(UTC)
    async with SessionMaker() as session:
        session.add(VmosTask(id=-2000001, account_id=account_id, pad_code="PAD-PROGRESS",
                            operation="profile_direct", status="processing", phase="saving_nickname",
                            created_at=now - timedelta(minutes=20),
                            result_json={"progress_at":now.isoformat(),"applied":{"username":"progress_account"}}))
        await session.commit()
    response = await auth_client.get(f"/accounts/{account_id}/vmos/tasks/-2000001")
    assert response.json()["status"] == "processing"
    async with SessionMaker() as session:
        task = await session.get(VmosTask, -2000001)
        task.result_json = {**task.result_json, "progress_at":(now-timedelta(minutes=15)).isoformat()}
        await session.commit()
    response = await auth_client.get(f"/accounts/{account_id}/vmos/tasks/-2000001")
    assert response.json()["status"] == "failed"
    assert response.json()["phase"] == "saving_nickname"
    assert response.json()["error_code"] == "PROFILE_TIMEOUT"
    assert response.json()["result"]["applied"] == {"username":"progress_account"}
    assert response.json()["result"]["failed_field"] == "nickname"


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_stage", ["verifying_profile", "opening_editor"])
async def test_profile_precheck_failure_does_not_report_fields_as_attempted(
    auth_client, monkeypatch, failure_stage,
):
    created = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "precheck_profile", "password": "synthetic",
        "vmosPadCode": "PAD-PRECHECK", "publishVia": "browser",
    })
    account_id = created.json()["id"]
    await auth_client.post(f"/accounts/{account_id}/vmos/manual-login-confirmed")
    updated = AsyncMock()
    class Guard:
        def __init__(self, *_args, **_kwargs): pass
        async def verify_account(self):
            if failure_stage == "verifying_profile":
                raise VMOSCloudError("VMOS отклонил запрос (HTTP 503, code 503)")
            return False
    class Editor:
        def __init__(self, *_args, **_kwargs): pass
        async def open_editor(self, _handle):
            raise VMOSCloudError("Не удалось распознать нужный профиль TikTok")
        update = updated
    monkeypatch.setattr(vmos_tiktok, "client", FakeClient)
    monkeypatch.setattr("app.api.routes.vmos.TikTokPhone", Guard)
    monkeypatch.setattr("app.api.routes.vmos.ProfilePhone", Editor)
    started = await auth_client.post(f"/accounts/{account_id}/vmos/profile", json={
        "nickname": "New name", "bio": "New bio",
    })
    assert started.status_code == 200, started.text
    response = await auth_client.get(
        f"/accounts/{account_id}/vmos/tasks/{started.json()['task_id']}")
    task = response.json()
    assert task["status"] == "failed"
    assert task["phase"] == failure_stage
    assert task["result"]["applied"] == {}
    assert task["result"]["failed_field"] is None
    assert task["error_code"] == (
        "VMOS_DEVICE_UNAVAILABLE" if failure_stage == "verifying_profile"
        else "PROFILE_EDITOR_NOT_RECOGNIZED"
    )
    assert "не подтвердил изменение" not in task["error_message"]
    updated.assert_not_awaited()
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        assert account.display_name is None and account.profile_bio is None


@pytest.mark.asyncio
async def test_open_account_finds_clone_and_remembers_binding(auth_client, monkeypatch):
    monkeypatch.setattr(settings, "vmos_publishing_enabled", True)
    created = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "clone_account", "password": "test-password",
        "vmosPadCode": "PAD-CLONE", "publishVia": "vmos",
    })
    assert created.status_code == 201, created.text
    account_id = created.json()["id"]
    seen = []

    class VerifiedPhone:
        def __init__(self, _client, pad_code, handle, *, android_user_id):
            assert (pad_code, handle) == ("PAD-CLONE", "clone_account")
            self.user_id = android_user_id

        async def verify_account(self, *, allow_switch):
            assert allow_switch is False
            seen.append(self.user_id)
            if self.user_id != 10:
                raise TikTokAccountMismatch("another_account")
            return False

    monkeypatch.setattr(vmos_tiktok, "client", lambda: FakeClient())
    monkeypatch.setattr(vmos_tasks, "TikTokPhone", VerifiedPhone)
    monkeypatch.setattr(vmos_tasks, "installed_profiles", AsyncMock(return_value=[0, 10]))
    monkeypatch.setattr(vmos_tasks, "foreground_profile", AsyncMock(return_value=10))

    opened = await auth_client.post(f"/accounts/{account_id}/vmos/open")
    assert opened.status_code == 200, opened.text
    task = await auth_client.get(
        f"/accounts/{account_id}/vmos/tasks/{opened.json()['task_id']}")
    assert task.json()["status"] == "success"
    assert seen == [10]
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        assert account.vmos_android_user_id == 10
        assert await vmos_tasks.has_current_login(session, account)


@pytest.mark.asyncio
async def test_open_bound_owner_account_uses_tiktok_switcher(auth_client, monkeypatch):
    monkeypatch.setattr(settings, "vmos_publishing_enabled", True)
    created = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "owner_secondary",
        "password": "test-password", "vmosPadCode": "PAD-OWNER",
        "publishVia": "vmos",
    })
    assert created.status_code == 201, created.text
    account_id = created.json()["id"]
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        account.vmos_android_user_id = 0
        await session.commit()

    seen = []

    class OwnerPhone:
        def __init__(self, _client, _pad_code, _handle, *, android_user_id):
            assert android_user_id == 0

        async def verify_account(self, *, allow_switch):
            seen.append(allow_switch)
            if not allow_switch:
                raise TikTokAccountMismatch("another_account")
            return False

    monkeypatch.setattr(vmos_tiktok, "client", lambda: FakeClient())
    monkeypatch.setattr(vmos_tasks, "TikTokPhone", OwnerPhone)
    opened = await auth_client.post(f"/accounts/{account_id}/vmos/open")
    assert opened.status_code == 200, opened.text
    task = await auth_client.get(
        f"/accounts/{account_id}/vmos/tasks/{opened.json()['task_id']}")
    assert task.json()["status"] == "success"
    assert seen == [False, True]


@pytest.mark.asyncio
async def test_legacy_large_profile_task_id_round_trips_through_browser(auth_client, monkeypatch):
    monkeypatch.setattr(settings, "vmos_publishing_enabled", True)
    created = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "legacy_profile_id",
        "password": "test-password", "vmosPadCode": "PAD-LEGACY",
        "publishVia": "vmos",
    })
    account_id = UUID(created.json()["id"])
    legacy_id = -(2**61 + 123)
    async with SessionMaker() as session:
        session.add(VmosTask(
            id=legacy_id, account_id=account_id, pad_code="PAD-LEGACY",
            operation="profile_direct", status="failed",
            error_code="VMOS_PROFILE_ERROR", error_message="Изменение не подтверждено",
        ))
        await session.commit()

    latest = await auth_client.get(f"/accounts/{account_id}/vmos/profile-task")
    assert latest.json()["task_id"] == str(legacy_id)
    status = await auth_client.get(
        f"/accounts/{account_id}/vmos/tasks/{latest.json()['task_id']}")
    assert status.json()["task_id"] == str(legacy_id)
    assert status.json()["status"] == "failed"


def test_direct_task_ids_fit_javascript_number():
    assert abs(vmos_tasks.direct_task_id()) <= 2**53 - 1


@pytest.mark.asyncio
async def test_email_login_requires_mailbox_and_reports_verified_result(auth_client, monkeypatch):
    monkeypatch.setattr(settings, "vmos_publishing_enabled", True)
    created = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "email_login_test",
        "password": "test-password", "vmosPadCode": "PAD-EMAIL",
        "publishVia": "vmos",
    })
    assert created.status_code == 201, created.text
    account_id = created.json()["id"]
    listed = await auth_client.get("/accounts")
    assert listed.json()["items"][0]["vmosLoginState"] == "required"
    missing = await auth_client.post(f"/accounts/{account_id}/vmos/login-email")
    assert missing.status_code == 422
    assert missing.json()["code"] == "MAILBOX_REQUIRED"

    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        session.add(AccountMailbox(
            account_id=account.id, user_id=account.user_id,
            mailbox_email="owner@outlook.com", recipient_email="owner@outlook.com",
            refresh_token_encrypted=encrypt("refresh-token"),
        ))
        await session.commit()

    phases = []
    async def fake_login(_client, pad_code, handle, email, _factory, _id, phase):
        assert (pad_code, handle, email) == (
            "PAD-EMAIL", "email_login_test", "owner@outlook.com")
        await phase("waiting_email")
        phases.append("verified")
    monkeypatch.setattr(vmos_tiktok, "client", lambda: FakeClient())
    monkeypatch.setattr("app.api.routes.vmos.login_with_email", fake_login)
    started = await auth_client.post(f"/accounts/{account_id}/vmos/login-email")
    assert started.status_code == 200, started.text
    assert started.json()["task_id"] < 0
    task = await auth_client.get(
        f"/accounts/{account_id}/vmos/tasks/{started.json()['task_id']}")
    assert task.json()["status"] == "success"
    assert phases == ["verified"]
    listed = await auth_client.get("/accounts")
    assert listed.json()["items"][0]["vmosLoginState"] == "success"
    assert listed.json()["items"][0]["hasVmosLogin"] is True


@pytest.mark.asyncio
async def test_email_login_failure_never_unlocks_warmup(auth_client, monkeypatch):
    monkeypatch.setattr(settings, "vmos_publishing_enabled", True)
    created = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "failed_email_login",
        "password": "test-password", "vmosPadCode": "PAD-FAIL-EMAIL",
        "publishVia": "vmos",
    })
    account_id = created.json()["id"]
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        session.add(AccountMailbox(
            account_id=account.id, user_id=account.user_id,
            mailbox_email="owner@outlook.com", recipient_email="owner@outlook.com",
            refresh_token_encrypted=encrypt("refresh-token"),
        ))
        await session.commit()
    async def failed_login(*_args):
        raise VMOSCloudError("test internal failure")
    monkeypatch.setattr(vmos_tiktok, "client", lambda: FakeClient())
    monkeypatch.setattr("app.api.routes.vmos.login_with_email", failed_login)
    started = await auth_client.post(f"/accounts/{account_id}/vmos/login-email")
    assert started.status_code == 200
    listed = await auth_client.get("/accounts")
    item = listed.json()["items"][0]
    assert item["vmosLoginState"] == "failed"
    assert item["hasVmosLogin"] is False
    assert "test internal failure" not in (item["vmosLoginError"] or "")


@pytest.mark.asyncio
async def test_tiktok_account_can_be_created_in_mobile_mode(auth_client, monkeypatch) -> None:
    monkeypatch.setattr(settings, "vmos_publishing_enabled", True)
    created = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "vmos_account",
        "password": "test-password", "vmosPadCode": "PAD-MOBILE",
        "publishVia": "vmos",
    })
    assert created.status_code == 201, created.text
    assert created.json()["publishVia"] == "vmos"
    assert created.json()["vmosPadCode"] == "PAD-MOBILE"
    assert created.json()["hasVmosLogin"] is False
    assert created.json()["hasVmosManualLogin"] is False

    accounts = await auth_client.get("/accounts")
    assert accounts.status_code == 200, accounts.text
    assert accounts.json()["items"][0]["hasVmosLogin"] is False

    confirmed = await auth_client.post(
        f"/accounts/{created.json()['id']}/vmos/manual-login-confirmed"
    )
    assert confirmed.status_code == 200, confirmed.text
    accounts = await auth_client.get("/accounts")
    assert accounts.json()["items"][0]["hasVmosManualLogin"] is True
    assert accounts.json()["items"][0]["hasVmosLogin"] is False
    # Manual confirmation stays distinct from provider's automatic login task.

    async with SessionMaker() as session:
        session.add(VmosTask(
            id=127, account_id=UUID(created.json()["id"]),
            pad_code="PAD-MOBILE", operation="login", status="success",
        ))
        await session.commit()

    accounts = await auth_client.get("/accounts")
    assert accounts.status_code == 200, accounts.text
    assert accounts.json()["items"][0]["hasVmosLogin"] is True


@pytest.mark.asyncio
async def test_phone_list_counts_both_platforms_and_patch_respects_capacity(auth_client, monkeypatch) -> None:
    class DeviceClient(FakeClient):
        async def list_devices(self):
            return [{"padCode": "PAD-SHARED", "padName": "Pixel",
                     "countryCode": "US", "armCountryMsg": "United States",
                     "displayName": "Pixel 8", "androidVersion": "14",
                     "status": 1, "cvmStatus": 100},
                    {"padCode": "PAD-OTHER", "padName": "Samsung"}]

    monkeypatch.setattr(vmos_tiktok, "client", lambda: DeviceClient())
    created = []
    for platform, username in [("tiktok", "tt_one"), ("instagram", "ig_one"),
                               ("tiktok", "tt_two")]:
        response = await auth_client.post("/accounts", json={
            "platform": platform, "username": username, "password": "test-password",
            "vmosPadCode": "PAD-SHARED", "publishVia": "browser",
        })
        assert response.status_code == 201, response.text
        created.append(response.json()["id"])

    listed = await auth_client.get("/accounts/vmos-devices")
    assert listed.status_code == 200, listed.text
    pixel = next(row for row in listed.json() if row["padCode"] == "PAD-SHARED")
    assert pixel["accountCount"] == pixel["capacity"] == 3
    assert pixel["countryCode"] == "US"
    assert pixel["countryName"] == "United States"
    assert pixel["model"] == "Pixel 8"
    assert pixel["androidVersion"] == "14"
    assert pixel["status"] == "online"
    assert {row["platform"] for row in pixel["accounts"]} == {"tiktok", "instagram"}

    other = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "tt_other", "password": "test-password",
        "vmosPadCode": "PAD-OTHER", "publishVia": "browser",
    })
    assert other.status_code == 201, other.text
    blocked = await auth_client.patch(f"/accounts/{other.json()['id']}", json={
        "vmosPadCode": "PAD-SHARED",
    })
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "VMOS_DEVICE_FULL"
    same = await auth_client.patch(f"/accounts/{created[0]}", json={
        "vmosPadCode": "PAD-SHARED",
    })
    assert same.status_code == 200, same.text


@pytest.mark.asyncio
async def test_phone_task_reservation_is_shared_between_accounts(auth_client) -> None:
    ids = []
    for username in ("first_on_phone", "second_on_phone"):
        result = await auth_client.post("/accounts", json={
            "platform": "tiktok", "username": username,
            "password": "test-password", "vmosPadCode": "PAD-LOCK",
            "publishVia": "browser",
        })
        assert result.status_code == 201, result.text
        ids.append(UUID(result.json()["id"]))
    async with SessionMaker() as session:
        await vmos_tasks.reserve_phone(session, VmosTask(
            id=-10, account_id=ids[0], pad_code="PAD-LOCK",
            operation="warmup_direct", status="processing",
        ))
    async with SessionMaker() as session:
        with pytest.raises(VMOSCloudError, match="другая задача"):
            await vmos_tasks.reserve_phone(session, VmosTask(
                id=-11, account_id=ids[1], pad_code="PAD-LOCK",
                operation="publish_direct", status="processing",
            ))
    async with SessionMaker() as session:
        previous = await session.get(VmosTask, -10)
        previous.status = "success"
        await session.commit()
        await vmos_tasks.reserve_phone(session, VmosTask(
            id=-12, account_id=ids[1], pad_code="PAD-LOCK",
            operation="publish_direct", status="processing",
        ))


@pytest.mark.asyncio
async def test_manual_login_can_start_profile_edit(auth_client, monkeypatch) -> None:
    created = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "manual_profile", "password": "test-password",
        "vmosPadCode": "PAD-PROFILE", "publishVia": "browser",
    })
    assert created.status_code == 201, created.text
    account_id = created.json()["id"]

    before_login = await auth_client.post(f"/accounts/{account_id}/vmos/profile", json={
        "nickname": "New name", "bio": "New bio",
    })
    assert before_login.status_code == 422
    assert before_login.json()["code"] == "VMOS_LOGIN_REQUIRED"

    confirmed = await auth_client.post(f"/accounts/{account_id}/vmos/manual-login-confirmed")
    assert confirmed.status_code == 200

    class FakeProfilePhone:
        def __init__(self, _client, pad_code):
            assert pad_code == "PAD-PROFILE"

        async def open_editor(self, expected_handle):
            assert expected_handle == "manual_profile"

        async def update(self, **kwargs):
            assert kwargs in (
                {"expected_handle": "manual_profile", "bio": None, "nickname": "New name"},
                {"expected_handle": "manual_profile", "bio": "New bio", "nickname": None},
            )

    monkeypatch.setattr(vmos_tiktok, "client", lambda: FakeClient())
    monkeypatch.setattr("app.api.routes.vmos.ProfilePhone", FakeProfilePhone)
    class VerifiedTikTokPhone:
        def __init__(self, _client, pad_code, handle):
            assert (pad_code, handle) == ("PAD-PROFILE", "manual_profile")

        async def verify_account(self):
            return False

    monkeypatch.setattr("app.api.routes.vmos.TikTokPhone", VerifiedTikTokPhone)
    started = await auth_client.post(f"/accounts/{account_id}/vmos/profile", json={
        "nickname": "New name", "bio": "New bio",
    })
    assert started.status_code == 200, started.text
    assert started.json()["task_id"] < 0
    assert started.json()["status"] == "processing"
    status = await auth_client.get(
        f"/accounts/{account_id}/vmos/tasks/{started.json()['task_id']}"
    )
    assert status.status_code == 200
    assert status.json()["status"] == "success"
    assert status.json()["result"]["requested_bio"] == "New bio"
    assert status.json()["result"]["applied"] == {
        "nickname": "New name", "bio": "New bio",
    }
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        assert (account.display_name, account.profile_bio) == ("New name", "New bio")

    assert started.json()["status"] == "processing"


@pytest.mark.asyncio
@pytest.mark.parametrize("path,payload", [
    ("login", {}), ("login-email", {}), ("warmup", {"video_count": 5}),
])
async def test_instagram_cannot_start_tiktok_only_phone_actions(auth_client, monkeypatch, path, payload):
    monkeypatch.setattr(settings, "vmos_publishing_enabled", True)
    created = await auth_client.post("/accounts", json={
        "platform": "instagram", "username": "instagram_guard", "password": "synthetic",
        "vmosPadCode": "PAD-IG-GUARD", "publishVia": "vmos",
    })
    assert created.status_code == 201
    client = AsyncMock(side_effect=AssertionError("TikTok-only flow must not touch Instagram phone"))
    monkeypatch.setattr(vmos_tiktok, "client", client)

    result = await auth_client.post(f"/accounts/{created.json()['id']}/vmos/{path}", json=payload)

    assert result.status_code == 422
    assert result.json()["code"] == "TIKTOK_ONLY_ACTION"
    client.assert_not_called()


@pytest.mark.asyncio
async def test_instagram_phone_profile_updates_only_confirmed_fields(auth_client, monkeypatch) -> None:
    monkeypatch.setattr(settings, "vmos_publishing_enabled", True)
    created = await auth_client.post("/accounts", json={
        "platform": "instagram", "username": "instagram_test", "password": "test-password",
        "vmosPadCode": "PAD-IG-PROFILE", "publishVia": "vmos",
    })
    assert created.status_code == 201, created.text
    account_id = created.json()["id"]
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        account.vmos_android_user_id = 11
        account.vmos_app_package = "com.instagram.android"
        await session.commit()
    assert (await auth_client.post(
        f"/accounts/{account_id}/vmos/manual-login-confirmed"
    )).status_code == 200

    class VerifiedInstagramPhone:
        def __init__(self, _client, pad_code, handle, **_profile):
            assert (pad_code, handle) == ("PAD-IG-PROFILE", "instagram_test")
            assert _profile == {"android_user_id": 11, "package_name": "com.instagram.android"}
            self.handle = handle

        async def open_editor(self):
            return None

        async def _edit_text(self, field, value):
            assert (field, value) in {("nickname", "New name"),
                                      ("bio", "New Instagram biography")}

    monkeypatch.setattr(vmos_tiktok, "client", lambda: FakeClient())
    monkeypatch.setattr("app.api.routes.vmos.InstagramPhone", VerifiedInstagramPhone)
    def reject_tiktok(*_args, **_kwargs):
        raise AssertionError("Instagram edit must never invoke TikTok")
    monkeypatch.setattr("app.api.routes.vmos.TikTokPhone", reject_tiktok)
    monkeypatch.setattr("app.api.routes.vmos.ProfilePhone", reject_tiktok)
    too_long = await auth_client.post(f"/accounts/{account_id}/vmos/profile", json={
        "bio": "x" * 81,
    })
    assert too_long.status_code == 422
    assert too_long.json()["code"] == "PROFILE_TEXT_TOO_LONG"
    started = await auth_client.post(f"/accounts/{account_id}/vmos/profile", json={
        "nickname": "New name", "bio": "New Instagram biography",
    })
    assert started.status_code == 200, started.text
    state = await auth_client.get(
        f"/accounts/{account_id}/vmos/tasks/{started.json()['task_id']}"
    )
    assert state.json()["status"] == "success"
    assert state.json()["result"]["applied"] == {
        "nickname": "New name", "bio": "New Instagram biography",
    }
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        assert (account.display_name, account.profile_bio) == (
            "New name", "New Instagram biography",
        )


@pytest.mark.asyncio
async def test_profile_edit_retries_transient_missing_tab_before_bio(auth_client, monkeypatch) -> None:
    created = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "transient_profile", "password": "test-password",
        "vmosPadCode": "PAD-TRANSIENT", "publishVia": "browser",
    })
    account_id = created.json()["id"]
    await auth_client.post(f"/accounts/{account_id}/vmos/manual-login-confirmed")

    class VerifiedPhone:
        attempts = 0

        def __init__(self, *_args, **_kwargs):
            pass

        async def verify_account(self):
            VerifiedPhone.attempts += 1
            if VerifiedPhone.attempts == 1:
                raise VMOSCloudError("TikTok не показал вкладку профиля")
            return False

    class Profile:
        def __init__(self, *_args):
            pass

        async def open_editor(self, handle):
            assert handle == "transient_profile"

        async def update(self, **kwargs):
            assert kwargs == {"expected_handle": "transient_profile", "nickname": None,
                              "bio": "Fresh bio"}

    monkeypatch.setattr(vmos_tiktok, "client", lambda: FakeClient())
    monkeypatch.setattr("app.api.routes.vmos.TikTokPhone", VerifiedPhone)
    monkeypatch.setattr("app.api.routes.vmos.ProfilePhone", Profile)
    monkeypatch.setattr("app.api.routes.vmos.asyncio.sleep", AsyncMock())

    started = await auth_client.post(f"/accounts/{account_id}/vmos/profile", json={
        "bio": "Fresh bio",
    })
    assert started.status_code == 200
    task = await auth_client.get(f"/accounts/{account_id}/vmos/tasks/{started.json()['task_id']}")
    assert task.json()["status"] == "success"
    assert task.json()["result"]["requested_bio"] == "Fresh bio"
    assert VerifiedPhone.attempts == 2
    async with SessionMaker() as session:
        assert (await session.get(Account, UUID(account_id))).profile_bio == "Fresh bio"


@pytest.mark.asyncio
async def test_username_changes_in_database_only_after_phone_confirms(auth_client, monkeypatch) -> None:
    created = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "old_handle", "password": "test-password",
        "vmosPadCode": "PAD-HANDLE", "publishVia": "browser",
    })
    account_id = created.json()["id"]
    await auth_client.post(f"/accounts/{account_id}/vmos/manual-login-confirmed")

    class VerifiedTikTokPhone:
        def __init__(self, _client, _pad, handle):
            assert handle == "old_handle"

        async def verify_account(self):
            return False

    class Phone:
        def __init__(self, _client, _pad):
            self.changed = False

        async def open_editor(self, handle):
            assert handle in {"old_handle", "new_handle"}
            if handle == "new_handle":
                assert self.changed

        async def update(self, **kwargs):
            assert kwargs == {"expected_handle": "old_handle", "nickname": None,
                              "bio": None, "username": "new_handle"}
            self.changed = True

    monkeypatch.setattr(vmos_tiktok, "client", lambda: FakeClient())
    monkeypatch.setattr("app.api.routes.vmos.TikTokPhone", VerifiedTikTokPhone)
    monkeypatch.setattr("app.api.routes.vmos.ProfilePhone", Phone)
    changed = await auth_client.post(f"/accounts/{account_id}/vmos/profile", json={
        "username": "@new_handle",
    })
    assert changed.status_code == 200, changed.text
    async with SessionMaker() as session:
        assert (await session.get(Account, UUID(account_id))).login == "new_handle"
    listed = await auth_client.get("/accounts")
    updated = next(row for row in listed.json()["items"] if row["id"] == account_id)
    assert updated["username"] == "@new_handle"

    invalid = await auth_client.post(f"/accounts/{account_id}/vmos/profile", json={
        "username": "bad handle",
    })
    assert invalid.status_code == 422
    async with SessionMaker() as session:
        assert (await session.get(Account, UUID(account_id))).login == "new_handle"


@pytest.mark.asyncio
async def test_tiktok_rejected_username_returns_specific_task_error(auth_client, monkeypatch) -> None:
    created = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "existing_handle", "password": "test-password",
        "vmosPadCode": "PAD-REJECT", "publishVia": "browser",
    })
    account_id = created.json()["id"]
    await auth_client.post(f"/accounts/{account_id}/vmos/manual-login-confirmed")

    class VerifiedPhone:
        def __init__(self, *_args):
            pass

        async def verify_account(self):
            return True

    class RejectedProfile:
        attempts = []
        def __init__(self, *_args):
            pass

        async def open_editor(self, handle):
            assert handle == "existing_handle", "Do not reconcile an explicit platform refusal"

        async def back(self):
            raise AssertionError("Do not navigate or retry after an explicit platform refusal")

        async def recover_unavailable_username(self, handle, username):
            assert handle == "existing_handle" and username == self.attempts[-1]
            return []

        async def update(self, **kwargs):
            self.attempts.append(kwargs["username"])
            raise TikTokUsernameUnavailable("Имя пользователя недоступно в TikTok", save_submitted=False)

    monkeypatch.setattr(vmos_tiktok, "client", lambda: FakeClient())
    monkeypatch.setattr("app.api.routes.vmos.TikTokPhone", VerifiedPhone)
    monkeypatch.setattr("app.api.routes.vmos.ProfilePhone", RejectedProfile)
    started = await auth_client.post(f"/accounts/{account_id}/vmos/profile", json={
        "username": "unavailable_name",
    })
    assert started.status_code == 200
    assert started.json()["status"] == "processing"
    task = await auth_client.get(
        f"/accounts/{account_id}/vmos/tasks/{started.json()['task_id']}"
    )
    assert task.json()["status"] == "failed"
    assert task.json()["error_code"] == "USERNAME_UNAVAILABLE"
    assert task.json()["result"]["applied"] == {}
    assert len(RejectedProfile.attempts) == len(set(RejectedProfile.attempts)) == 5
    assert all(item["status"] == "UNAVAILABLE" for item in task.json()["result"]["username_attempts"])
    assert "проверенные варианты" in task.json()["error_message"]
    async with SessionMaker() as session:
        assert (await session.get(Account, UUID(account_id))).login == "existing_handle"


@pytest.mark.asyncio
async def test_username_rejection_is_rechecked_when_phone_saved_it(auth_client, monkeypatch) -> None:
    created = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "old_saved_handle", "password": "test-password",
        "vmosPadCode": "PAD-SAVED-HANDLE", "publishVia": "browser",
    })
    account_id = created.json()["id"]
    await auth_client.post(f"/accounts/{account_id}/vmos/manual-login-confirmed")

    class VerifiedPhone:
        def __init__(self, *_args):
            pass

        async def verify_account(self):
            return True

    class SavedWithWarning:
        def __init__(self, *_args):
            self.saved = False

        async def open_editor(self, handle):
            if handle == "new_saved_handle" and not self.saved:
                raise TikTokAccountMismatch("old_saved_handle")

        async def back(self):
            return None

        async def update(self, **kwargs):
            assert kwargs["username"] == "new_saved_handle"
            self.saved = True
            raise TikTokUsernameUnavailable("TikTok did not confirm the save")

    monkeypatch.setattr(vmos_tiktok, "client", lambda: FakeClient())
    monkeypatch.setattr("app.api.routes.vmos.TikTokPhone", VerifiedPhone)
    monkeypatch.setattr("app.api.routes.vmos.ProfilePhone", SavedWithWarning)
    started = await auth_client.post(f"/accounts/{account_id}/vmos/profile", json={
        "username": "new_saved_handle",
    })
    assert started.status_code == 200
    task = await auth_client.get(
        f"/accounts/{account_id}/vmos/tasks/{started.json()['task_id']}"
    )
    assert task.json()["status"] == "success"
    assert task.json()["result"]["applied"] == {"username": "new_saved_handle"}
    async with SessionMaker() as session:
        assert (await session.get(Account, UUID(account_id))).login == "new_saved_handle"


@pytest.mark.asyncio
async def test_ocr_failure_after_username_save_is_rechecked(auth_client, monkeypatch) -> None:
    created = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "before_ocr_error", "password": "test-password",
        "vmosPadCode": "PAD-OCR-SAVED", "publishVia": "browser",
    })
    account_id = created.json()["id"]
    await auth_client.post(f"/accounts/{account_id}/vmos/manual-login-confirmed")

    class VerifiedPhone:
        def __init__(self, *_args):
            pass

        async def verify_account(self):
            return True

    class SavedAfterOcrError:
        def __init__(self, *_args):
            self.saved = False

        async def open_editor(self, handle):
            if handle == "after_ocr_error" and not self.saved:
                raise TikTokAccountMismatch("before_ocr_error")

        async def back(self):
            return None

        async def update(self, **_kwargs):
            self.saved = True
            raise VMOSCloudError("TikTok не подтвердил сохранение поля профиля")

    monkeypatch.setattr(vmos_tiktok, "client", lambda: FakeClient())
    monkeypatch.setattr("app.api.routes.vmos.TikTokPhone", VerifiedPhone)
    monkeypatch.setattr("app.api.routes.vmos.ProfilePhone", SavedAfterOcrError)
    started = await auth_client.post(f"/accounts/{account_id}/vmos/profile", json={
        "username": "after_ocr_error",
    })
    task = await auth_client.get(
        f"/accounts/{account_id}/vmos/tasks/{started.json()['task_id']}"
    )
    assert task.json()["status"] == "success"
    assert task.json()["result"]["applied"] == {"username": "after_ocr_error"}
    async with SessionMaker() as session:
        assert (await session.get(Account, UUID(account_id))).login == "after_ocr_error"


@pytest.mark.asyncio
async def test_manually_saved_username_requires_phone_readback(auth_client, monkeypatch) -> None:
    created = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "before_manual_save", "password": "test-password",
        "vmosPadCode": "PAD-MANUAL-SAVE", "publishVia": "browser",
    })
    account_id = UUID(created.json()["id"])
    task_id = -548755
    async with SessionMaker() as session:
        session.add(VmosTask(
            id=task_id, account_id=account_id, pad_code="PAD-MANUAL-SAVE",
            operation="profile_direct", status="failed", phase="saving_username",
            result_json={
                "requested_username": "after_manual_save",
                "previous_username": "before_manual_save",
                "requested": {"username": True, "bio": True}, "applied": {},
            },
        ))
        await session.commit()

    class WrongProfile:
        def __init__(self, *_args):
            pass

        async def open_editor(self, _handle):
            raise TikTokAccountMismatch("someone_else")

    monkeypatch.setattr(vmos_tiktok, "client", lambda: FakeClient())
    monkeypatch.setattr("app.api.routes.vmos.ProfilePhone", WrongProfile)
    path = f"/accounts/{account_id}/vmos/profile/reconcile"
    rejected = await auth_client.post(path, json={"task_id": str(task_id)})
    assert rejected.status_code == 409
    async with SessionMaker() as session:
        assert (await session.get(Account, account_id)).login == "before_manual_save"

    class SavedProfile:
        def __init__(self, *_args):
            pass

        async def open_editor(self, handle):
            assert handle == "after_manual_save"

    monkeypatch.setattr("app.api.routes.vmos.ProfilePhone", SavedProfile)
    confirmed = await auth_client.post(path, json={"task_id": str(task_id)})
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["status"] == "failed"  # Bio was never attempted.
    assert confirmed.json()["result"]["applied"] == {"username": "after_manual_save"}
    assert confirmed.json()["result"]["reconciled"] == {"username": True}
    async with SessionMaker() as session:
        assert (await session.get(Account, account_id)).login == "after_manual_save"


@pytest.mark.asyncio
async def test_manually_saved_nickname_requires_exact_editor_row(auth_client, monkeypatch) -> None:
    created = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "name_manual_save", "password": "test-password",
        "vmosPadCode": "PAD-NAME-SAVE", "publishVia": "browser",
    })
    account_id = UUID(created.json()["id"])
    task_id = -548756
    async with SessionMaker() as session:
        session.add(VmosTask(
            id=task_id, account_id=account_id, pad_code="PAD-NAME-SAVE",
            operation="profile_direct", status="failed", phase="saving_nickname",
            result_json={
                "requested_nickname": "New display name",
                "requested": {"nickname": True, "bio": True}, "applied": {},
            },
        ))
        await session.commit()

    class Readback:
        saved = False

        def __init__(self, *_args):
            pass

        async def nickname_is_saved(self, handle, value):
            assert (handle, value) == ("name_manual_save", "New display name")
            return self.saved

    monkeypatch.setattr(vmos_tiktok, "client", lambda: FakeClient())
    monkeypatch.setattr("app.api.routes.vmos.ProfilePhone", Readback)
    path = f"/accounts/{account_id}/vmos/profile/reconcile"
    rejected = await auth_client.post(path, json={"task_id": str(task_id), "field": "nickname"})
    assert rejected.status_code == 409
    async with SessionMaker() as session:
        assert (await session.get(Account, account_id)).display_name is None

    Readback.saved = True
    confirmed = await auth_client.post(path, json={"task_id": str(task_id), "field": "nickname"})
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["result"]["reconciled"] == {"nickname": True}
    assert confirmed.json()["result"]["applied"] == {"nickname": "New display name"}
    async with SessionMaker() as session:
        assert (await session.get(Account, account_id)).display_name == "New display name"


@pytest.mark.asyncio
async def test_failed_warmup_preflight_does_not_block_retry(auth_client, monkeypatch) -> None:
    monkeypatch.setattr(settings, "vmos_publishing_enabled", True)
    created = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "retry_warmup", "password": "test-password",
        "vmosPadCode": "PAD-WARMUP-RETRY", "publishVia": "vmos",
    })
    account_id = created.json()["id"]
    await auth_client.post(f"/accounts/{account_id}/vmos/manual-login-confirmed")
    async with SessionMaker() as session:
        session.add(VmosTask(
            id=-1234567, account_id=UUID(account_id), pad_code="PAD-WARMUP-RETRY",
            operation="warmup_direct", status="failed", created_at=datetime.now(UTC),
            finished_at=datetime.now(UTC),
        ))
        await session.commit()

    run = AsyncMock()
    monkeypatch.setattr(vmos_tasks, "run_direct_warmup", run)
    started = await auth_client.post(f"/accounts/{account_id}/vmos/warmup", json={
        "video_count": 20,
    })
    assert started.status_code == 200, started.text
    assert started.json()["status"] == "processing"
    run.assert_awaited_once_with(started.json()["task_id"], 20)


@pytest.mark.asyncio
async def test_partial_profile_change_reports_confirmed_fields(auth_client, monkeypatch) -> None:
    created = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "partial_profile", "password": "test-password",
        "vmosPadCode": "PAD-PARTIAL", "publishVia": "browser",
    })
    account_id = created.json()["id"]
    await auth_client.post(f"/accounts/{account_id}/vmos/manual-login-confirmed")

    class VerifiedPhone:
        def __init__(self, *_args):
            pass

        async def verify_account(self):
            return True

    class PartialProfile:
        def __init__(self, *_args):
            pass

        async def open_editor(self, _handle):
            return None

        async def update(self, **kwargs):
            if kwargs["nickname"]:
                return None
            raise VMOSCloudError("TikTok не подтвердил описание")

    monkeypatch.setattr(vmos_tiktok, "client", lambda: FakeClient())
    monkeypatch.setattr("app.api.routes.vmos.TikTokPhone", VerifiedPhone)
    monkeypatch.setattr("app.api.routes.vmos.ProfilePhone", PartialProfile)
    started = await auth_client.post(f"/accounts/{account_id}/vmos/profile", json={
        "nickname": "Saved name", "bio": "Rejected bio",
    })
    task = await auth_client.get(
        f"/accounts/{account_id}/vmos/tasks/{started.json()['task_id']}"
    )
    assert task.json()["status"] == "failed"
    assert task.json()["result"]["applied"] == {"nickname": "Saved name"}
    assert task.json()["result"]["failed_field"] == "bio"
    assert task.json()["phase"] == "saving_bio"
    assert "Уже изменено: имя" in task.json()["error_message"]
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        assert account.display_name == "Saved name"
        assert account.profile_bio is None


@pytest.mark.asyncio
async def test_avatar_update_runs_in_background_for_selected_asset(auth_client, monkeypatch) -> None:
    created = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "avatar_account", "password": "test-password",
        "vmosPadCode": "PAD-AVATAR", "publishVia": "browser",
    })
    assert created.status_code == 201, created.text
    account_id = UUID(created.json()["id"])
    await auth_client.post(f"/accounts/{account_id}/vmos/manual-login-confirmed")
    asset_id = uuid4()
    key = f"studio/assets/{asset_id}.png"
    path = storage.path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"fake-image")
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        session.add(MediaAsset(
            id=asset_id, user_id=account.user_id, type=StudioAssetType.image,
            source_path=key, filename="avatar.png", mime_type="image/png",
            size_bytes=10, width=256, height=256, status=StudioAssetStatus.ready,
        ))
        await session.commit()

    seen = []

    class AvatarClient(FakeClient):
        async def push_image_url(self, pad_code, url, filename):
            assert pad_code == "PAD-AVATAR"
            assert url.startswith("https://stage.example/api/vmos/transfer/")
            assert filename == f"avatar-{asset_id.hex}.png"
            seen.append("transferred")

    class AvatarPhone:
        package_name = "com.ss.android.ugc.trill"
        def __init__(self, _client, pad_code):
            assert pad_code == "PAD-AVATAR"

        async def open_editor(self, handle):
            assert handle == "avatar_account"
            seen.append("verified")

        async def change_avatar(self, **kwargs):
            assert kwargs == {"expected_handle": "avatar_account",
                              "filename": f"avatar-{asset_id.hex}.png",
                              "reference_image": b"fake-image", "before_save": kwargs["before_save"]}
            await kwargs["before_save"]()
            seen.append("saved")

    monkeypatch.setattr(settings, "vmos_transfer_base_url", "https://stage.example")
    monkeypatch.setattr(vmos_tiktok, "client", lambda: AvatarClient())
    monkeypatch.setattr("app.api.routes.vmos.ProfilePhone", AvatarPhone)
    async def prepare(_vmos, pad, url, filename, image, user_id, *, package_name):
        assert pad == "PAD-AVATAR" and image == b"fake-image" and user_id == 0
        assert package_name == "com.ss.android.ugc.trill"
        await _vmos.push_image_url(pad, url, filename)
    monkeypatch.setattr("app.api.routes.vmos.prepare_avatar", prepare)
    class VerifiedTikTokPhone:
        def __init__(self, _client, pad_code, handle):
            assert (pad_code, handle) == ("PAD-AVATAR", "avatar_account")

        async def verify_account(self):
            return False

    monkeypatch.setattr("app.api.routes.vmos.TikTokPhone", VerifiedTikTokPhone)
    started = await auth_client.post(f"/accounts/{account_id}/vmos/profile", json={
        "avatar_asset_id": str(asset_id),
    })
    assert started.status_code == 200, started.text
    assert started.json()["status"] == "processing"
    assert seen == ["verified", "transferred", "saved"]
    status = await auth_client.get(
        f"/accounts/{account_id}/vmos/tasks/{started.json()['task_id']}"
    )
    assert status.json()["status"] == "success"
    assert status.json()["result"]["applied"] == {"avatar": str(asset_id)}
    assert status.json()["result"]["requested_avatar_asset_id"] == str(asset_id)
    assert status.json()["result"]["avatar_save_submitted_at"]
    async with SessionMaker() as session:
        assert (await session.get(Account, account_id)).avatar_asset_id == asset_id
    listed = await auth_client.get("/accounts")
    updated = next(row for row in listed.json()["items"] if row["id"] == str(account_id))
    assert updated["avatarUrl"] == f"/api/studio/assets/{asset_id}/file"

    async with SessionMaker() as session:
        asset = await session.get(MediaAsset, asset_id)
        asset.width = 19
        await session.commit()
    too_small = await auth_client.post(f"/accounts/{account_id}/vmos/profile", json={
        "avatar_asset_id": str(asset_id),
    })
    assert too_small.status_code == 422
    assert too_small.json()["code"] == "INVALID_AVATAR"
    async with SessionMaker() as session:
        asset = await session.get(MediaAsset, asset_id)
        asset.width = 256
        await session.commit()

    class UnreadableTikTokPhone(VerifiedTikTokPhone):
        async def verify_account(self):
            raise VMOSCloudError("Откройте профиль TikTok на телефоне и повторите")

    monkeypatch.setattr("app.api.routes.vmos.TikTokPhone", UnreadableTikTokPhone)
    failed = await auth_client.post(f"/accounts/{account_id}/vmos/profile", json={
        "avatar_asset_id": str(asset_id),
    })
    assert failed.status_code == 200
    last = await auth_client.get(f"/accounts/{account_id}/vmos/profile-task")
    assert last.json()["task_id"] == failed.json()["task_id"]
    assert last.json()["status"] == "failed"
    assert last.json()["error_code"] == "PROFILE_NOT_RECOGNIZED"
    assert "распознать профиль" in last.json()["error_message"]


@pytest.mark.asyncio
async def test_phone_warmup_is_recorded_once_after_success(auth_client, monkeypatch) -> None:
    created = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "mobile_test", "password": "test-password",
        "vmosPadCode": "PAD-1", "publishVia": "browser",
    })
    assert created.status_code == 201, created.text
    account_id = created.json()["id"]
    assert created.json()["vmosPadCode"] == "PAD-1"

    second = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "other_mobile", "password": "test-password",
        "vmosPadCode": "PAD-1", "publishVia": "browser",
    })
    assert second.status_code == 201, second.text
    third = await auth_client.post("/accounts", json={
        "platform": "instagram", "username": "instagram_mobile", "password": "test-password",
        "vmosPadCode": "PAD-1", "publishVia": "browser",
    })
    assert third.status_code == 201, third.text
    fourth = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "fourth_mobile", "password": "test-password",
        "vmosPadCode": "PAD-1", "publishVia": "browser",
    })
    assert fourth.status_code == 409
    assert fourth.json()["code"] == "VMOS_DEVICE_FULL"

    not_logged_in = await auth_client.post(f"/accounts/{account_id}/vmos/warmup", json={
        "video_count": 30,
    })
    assert not_logged_in.status_code == 422
    assert not_logged_in.json()["code"] == "VMOS_LOGIN_REQUIRED"
    profile = await auth_client.post(f"/accounts/{account_id}/vmos/profile", json={
        "bio": "profile",
    })
    assert profile.status_code == 422
    assert profile.json()["code"] == "VMOS_LOGIN_REQUIRED"

    async with SessionMaker() as session:
        session.add(VmosTask(id=122, account_id=UUID(account_id),
                             pad_code="PAD-1", operation="login", status="success"))
        await session.commit()

    class VerifiedPhone:
        def __init__(self, _client, pad_code, handle):
            assert pad_code == "PAD-1" and handle == "mobile_test"

        async def warmup(self, **kwargs):
            assert kwargs["video_count"] == 30
            return 660, 30, 0

    monkeypatch.setattr(vmos_tiktok, "client", lambda: FakeClient())
    monkeypatch.setattr(vmos_tasks, "TikTokPhone", VerifiedPhone)
    started = await auth_client.post(f"/accounts/{account_id}/vmos/warmup", json={
        "video_count": 30,
    })
    assert started.status_code == 200, started.text
    task_id = started.json()["task_id"]
    assert task_id < 0

    for _ in range(2):
        done = await auth_client.get(f"/accounts/{account_id}/vmos/tasks/{task_id}")
        assert done.status_code == 200, done.text
        assert done.json()["status"] == "success"

    async with SessionMaker() as session:
        count = await session.scalar(select(func.count()).select_from(WarmupAction).where(
            WarmupAction.kind == WarmupKind.session,
            WarmupAction.target == f"vmos:{task_id}",
        ))
    assert count == 1


@pytest.mark.asyncio
async def test_phone_login_uses_saved_password_without_returning_it(auth_client, monkeypatch) -> None:
    created = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "new_mobile_login",
        "password": "saved-password", "totpSecret": "saved-2fa",
        "vmosPadCode": "PAD-2", "publishVia": "browser",
    })
    assert created.status_code == 201, created.text
    seen = {}

    async def fake_login(_client, pad_code, **kwargs):
        seen.update({"pad_code": pad_code, **kwargs})
        return vmos_tiktok.MobileFlow(124, 567, 1)

    monkeypatch.setattr(vmos_tiktok, "client", lambda: FakeClient())
    monkeypatch.setattr(vmos_tiktok, "login", fake_login)
    started = await auth_client.post(f"/accounts/{created.json()['id']}/vmos/login")
    assert started.status_code == 200, started.text
    assert started.json() == {"task_id": 124, "status": "pending"}
    assert seen == {
        "pad_code": "PAD-2", "username": "new_mobile_login",
        "password": "saved-password", "totp_secret": "saved-2fa",
    }
    assert "saved-password" not in started.text


@pytest.mark.asyncio
async def test_failed_phone_login_reports_safe_prepare_error(auth_client, monkeypatch) -> None:
    created = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "failed_mobile_login",
        "password": "saved-password", "vmosPadCode": "PAD-FAIL",
        "publishVia": "browser",
    })
    assert created.status_code == 201, created.text
    account_id = UUID(created.json()["id"])
    async with SessionMaker() as session:
        session.add(VmosTask(id=128, account_id=account_id,
                             pad_code="PAD-FAIL", operation="login", status="pending"))
        await session.commit()

    class FailedClient(FakeClient):
        async def flow_status(self, task_id):
            assert task_id == 128
            return {"id": 128, "deviceId": "PAD-FAIL", "status": "failed"}

        async def post(self, path, payload):
            assert path.endswith("/automation/tasks/logs")
            assert payload == {"taskId": 128}
            return [{"action": "[dispatch] prepare_failed",
                     "result": "saved-password must never be returned"}]

    monkeypatch.setattr(vmos_tiktok, "client", lambda: FailedClient())
    response = await auth_client.get(f"/accounts/{account_id}/vmos/tasks/128")
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "failed"
    assert "действия на телефоне не начались" in response.json()["error_message"]
    assert "saved-password" not in response.text


@pytest.mark.asyncio
async def test_scheduled_warmup_requires_completed_phone_login(auth_client, monkeypatch) -> None:
    created = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "scheduled_mobile",
        "password": "saved-password", "vmosPadCode": "PAD-3",
        "publishVia": "browser",
    })
    assert created.status_code == 201, created.text
    account_id = UUID(created.json()["id"])
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        account.publish_via = PublishVia.vmos
        await session.commit()

    monkeypatch.setattr(settings, "vmos_warmup_enabled", True)
    monkeypatch.setattr(vmos_tasks.warmup_activity, "тихий_час", lambda *_: False)
    monkeypatch.setattr(vmos_tasks.warmup_activity, "цель_сеансов", lambda *_: 4)
    monkeypatch.setattr(vmos_tasks.random, "random", lambda: 0.1)
    monkeypatch.setattr(vmos_tasks.random, "randint", lambda *_: 30)
    seen = []

    async def fake_run(task_id, count):
        assert count == 30
        seen.append(task_id)

    monkeypatch.setattr(vmos_tasks, "run_direct_warmup", fake_run)
    await vmos_tasks.schedule_warmup()
    assert seen == []

    async with SessionMaker() as session:
        session.add(VmosTask(id=126, account_id=account_id, pad_code="PAD-3",
                             operation="login", status="success"))
        await session.commit()
    await vmos_tasks.schedule_warmup()
    assert len(seen) == 1 and seen[0] < 0
    async with SessionMaker() as session:
        assert (await session.get(VmosTask, seen[0])).operation == "warmup_direct"
