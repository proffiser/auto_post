"""Choose platform suggestions only after a proven pre-save refusal."""
from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from app.db.base import SessionMaker
from app.db.models import Account
from app.services import vmos_tiktok
from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_profile_phone import (
    ProfilePhone, TikTokAccountMismatch, TikTokUsernameCooldown,
    TikTokUsernameUnavailable, _suggested_usernames, _username_candidates,
)
from app.services.vmos_screen import PhoneScreen, ScreenLine
from tests.test_vmos_account_api import FakeClient


def refused_nodes():
    return [
        {"text": "Имя пользователя"},
        {"text": "new_handle", "class": "android.widget.EditText", "enabled": "true"},
        {"text": "Не удалось изменить имя пользователя. Попробуйте другое."},
        {"text": "Сохранить", "enabled": "false"},
        {"text": "Отмена", "enabled": "true", "clickable": "true", "bounds": "[23,68][233,192]"},
        {"text": "Рекомендуемые", "bounds": "[45,1386][372,1465]"},
        {"text": "new_handle1", "enabled": "true", "clickable": "true", "bounds": "[795,1386][1080,1465]"},
        {"text": "new_handle0", "enabled": "true", "clickable": "true", "bounds": "[417,1386][750,1465]"},
        {"text": "Save", "enabled": "false", "clickable": "true", "bounds": "[771,68][1058,192]"},
    ]


def test_platform_suggestions_use_display_order_and_ignore_toolbar():
    toolbar = refused_nodes();toolbar[8]["enabled"] = "true"
    assert _suggested_usernames(toolbar) == ["new_handle0", "new_handle1"]
    rows = refused_nodes();rows[7]["enabled"] = "false"
    assert _suggested_usernames(rows) == ["new_handle1"]


def test_username_options_keep_platform_priority_and_increment_existing_suffix():
    options = _username_candidates("new_handle0", ["Suggested_Name", "suggested_name", "bad name", "ends."])
    assert options[:3] == ["suggested_name", "new_handle1", "new_handle2"]
    assert len(options) == len(set(options))
    assert all(len(value) <= 24 for value in _username_candidates("a" * 24, []))


@pytest.mark.asyncio
async def test_rejected_input_is_cancelled_without_save_and_owner_is_verified(monkeypatch):
    from test_native_identity_capacity import editor_nodes
    phone = ProfilePhone(object(), "PAD")
    monkeypatch.setattr(phone, "_native_nodes", AsyncMock(side_effect=[refused_nodes(), editor_nodes("old_handle")]))
    tap = AsyncMock();monkeypatch.setattr(phone, "_native_tap", tap)
    assert await phone.recover_unavailable_username("old_handle", "new_handle") == ["new_handle0", "new_handle1"]
    assert tap.await_count == 1
    assert tap.await_args.args[0]["text"] == "Отмена"


@pytest.mark.asyncio
async def test_cancelled_refusal_must_still_belong_to_expected_owner(monkeypatch):
    from test_native_identity_capacity import editor_nodes
    phone = ProfilePhone(object(), "PAD")
    monkeypatch.setattr(phone, "_native_nodes", AsyncMock(side_effect=[refused_nodes(), editor_nodes("other_owner")]))
    monkeypatch.setattr(phone, "_native_tap", AsyncMock())
    with pytest.raises(TikTokAccountMismatch):
        await phone.recover_unavailable_username("old_handle", "new_handle")


@pytest.mark.asyncio
async def test_enabled_save_or_unknown_screen_never_triggers_automatic_cancel(monkeypatch):
    phone = ProfilePhone(object(), "PAD");tap = AsyncMock()
    monkeypatch.setattr(phone, "_native_tap", tap)
    rows = refused_nodes();rows[3]["enabled"] = "true"
    monkeypatch.setattr(phone, "_native_nodes", AsyncMock(return_value=rows))
    with pytest.raises(VMOSCloudError):
        await phone.recover_unavailable_username("old_handle", "new_handle")
    tap.assert_not_awaited()
    monkeypatch.setattr(phone, "_native_nodes", AsyncMock(return_value=[]))
    monkeypatch.setattr(phone, "_screen", AsyncMock(return_value=PhoneScreen((ScreenLine("Security verification", 0, 0, 500, 100),))))
    screen_tap = AsyncMock();monkeypatch.setattr(phone, "_screen_tap", screen_tap)
    with pytest.raises(VMOSCloudError):
        await phone.recover_unavailable_username("old_handle", "new_handle")
    screen_tap.assert_not_awaited()


@pytest.mark.asyncio
async def test_exact_ocr_refusal_can_be_cancelled_without_native_hierarchy(monkeypatch):
    phone = ProfilePhone(object(), "PAD")
    monkeypatch.setattr(phone, "_native_nodes", AsyncMock(side_effect=VMOSCloudError("No hierarchy")))
    cancel = ScreenLine("Отмена", 23, 68, 233, 192)
    frame = PhoneScreen((cancel, ScreenLine("Имя пользователя", 45, 276, 658, 352),
                         ScreenLine("www.tiktok.com/@new_handle", 45, 888, 916, 933),
                         ScreenLine("Не удалось изменить имя пользователя. Попробуйте другое.", 87, 956, 1035, 1046)))
    monkeypatch.setattr(phone, "_screen", AsyncMock(return_value=frame))
    tap = AsyncMock();opened = AsyncMock()
    monkeypatch.setattr(phone, "_screen_tap", tap);monkeypatch.setattr(phone, "open_editor", opened)
    assert await phone.recover_unavailable_username("expected", "new_handle") == []
    tap.assert_awaited_once_with(*cancel.center)
    opened.assert_awaited_once_with("expected")


async def create_bound_account(client, username, pad):
    response = await client.post("/accounts", json={
        "platform": "tiktok", "username": username, "password": "synthetic",
        "vmosPadCode": pad, "publishVia": "browser",
    })
    assert response.status_code == 201, response.text
    account_id = response.json()["id"]
    await client.post(f"/accounts/{account_id}/vmos/manual-login-confirmed")
    return account_id


class VerifiedPhone:
    def __init__(self, *_args, **_kwargs):pass
    async def verify_account(self):return True


@pytest.mark.asyncio
async def test_first_accepted_suggestion_is_saved_and_remaining_fields_use_it(auth_client, monkeypatch):
    aid = await create_bound_account(auth_client, "old_handle", "PAD-AUTO")
    await create_bound_account(auth_client, "new_handle0", "PAD-OTHER")
    calls = []
    class Phone:
        def __init__(self, *_args, **_kwargs):pass
        async def open_editor(self, handle):assert handle in {"old_handle", "new_handle1"}
        async def recover_unavailable_username(self, handle, rejected):
            assert (handle, rejected) == ("old_handle", "new_handle")
            return ["old_handle", "new_handle0", "new_handle1", "new_handle2"]
        async def bio_is_saved(self, handle, value):
            assert (handle, value) == ("new_handle1", "Profile text")
            return True
        async def update(self, **kwargs):
            calls.append(kwargs)
            if kwargs.get("username") == "new_handle":
                raise TikTokUsernameUnavailable("Unavailable", save_submitted=False)
            if not kwargs.get("username"):assert kwargs["expected_handle"] == "new_handle1"
            if kwargs.get("bio"):raise VMOSCloudError("OCR could not confirm the saved bio")
    monkeypatch.setattr(vmos_tiktok, "client", lambda: FakeClient())
    monkeypatch.setattr("app.api.routes.vmos.TikTokPhone", VerifiedPhone)
    monkeypatch.setattr("app.api.routes.vmos.ProfilePhone", Phone)
    started = await auth_client.post(f"/accounts/{aid}/vmos/profile", json={
        "username": "new_handle", "nickname": "Display", "bio": "Profile text",
    })
    assert started.status_code == 200, started.text
    task = (await auth_client.get(f"/accounts/{aid}/vmos/tasks/{started.json()['task_id']}")).json()
    assert task["status"] == "success", task
    result = task["result"]
    assert result["original_requested_username"] == "new_handle"
    assert result["requested_username"] == result["auto_selected_username"] == "new_handle1"
    assert result["applied"] == {"username": "new_handle1", "nickname": "Display", "bio": "Profile text"}
    assert [(x["username"], x["status"]) for x in result["username_attempts"]] == [("new_handle", "UNAVAILABLE"), ("new_handle1", "SAVED")]
    assert [x["username"] for x in calls if x.get("username")] == ["new_handle", "new_handle1"]
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(aid))
        assert (account.login, account.display_name, account.profile_bio) == ("new_handle1", "Display", "Profile text")


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["cooldown", "unknown", "submitted_refusal"])
async def test_no_alternative_is_tried_after_cooldown_or_uncertain_save(auth_client, monkeypatch, reason):
    aid = await create_bound_account(auth_client, "old_handle", "PAD-STOP")
    calls = []
    class Phone:
        def __init__(self, *_args, **_kwargs):pass
        async def open_editor(self, handle):
            if handle != "old_handle":raise TikTokAccountMismatch("old_handle")
        async def back(self):pass
        async def recover_unavailable_username(self, *_args):raise AssertionError("Do not choose another name")
        async def update(self, **kwargs):
            calls.append(kwargs)
            if reason == "cooldown":raise TikTokUsernameCooldown("Cooldown")
            if reason == "submitted_refusal":raise TikTokUsernameUnavailable("Unavailable", save_submitted=True)
            raise VMOSCloudError("Save result is uncertain")
    monkeypatch.setattr(vmos_tiktok, "client", lambda: FakeClient())
    monkeypatch.setattr("app.api.routes.vmos.TikTokPhone", VerifiedPhone)
    monkeypatch.setattr("app.api.routes.vmos.ProfilePhone", Phone)
    started = await auth_client.post(f"/accounts/{aid}/vmos/profile", json={"username": "new_handle"})
    task = (await auth_client.get(f"/accounts/{aid}/vmos/tasks/{started.json()['task_id']}")).json()
    assert task["status"] == "failed"
    assert len(calls) == 1
    assert task["result"]["applied"] == {}
    async with SessionMaker() as session:
        assert (await session.get(Account, UUID(aid))).login == "old_handle"
