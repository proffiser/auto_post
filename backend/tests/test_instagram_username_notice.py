from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_phone_instagram import InstagramPhone, InstagramAccountMissing
from app.services.vmos_screen import PhoneScreen, ScreenLine


def notice_nodes():
    prefix = "com.instagram.android:id/igds_alert_dialog_"
    return [
        {"resource-id": prefix + "headline", "text": "Изменение имени пользователя может повлиять на работу некоторых функций"},
        {"resource-id": prefix + "subtext", "text": "Ваше имя используется в Threads и Instagram."},
        {"resource-id": prefix + "primary_button", "text": "ОК", "class": "android.widget.Button",
         "enabled": "true", "clickable": "true", "bounds": "[217,1624][863,1761]"},
    ]


def frame(*rows):
    return PhoneScreen(tuple(ScreenLine(text, 100, y, 700, y + 40) for text, y in rows))


@pytest.mark.asyncio
async def test_known_notice_acknowledges_once_in_bound_copy_and_only_reads_after(monkeypatch):
    client = SimpleNamespace(phone_command=AsyncMock(return_value="mCurrentFocus=Window{x u17 com.instagram.android/.Main}"))
    phone = InstagramPhone(client, "PAD", "old.handle", android_user_id=17)
    monkeypatch.setattr("app.services.vmos_native_identity.read_native_profile_nodes", AsyncMock(return_value=notice_nodes()))
    monkeypatch.setattr("app.services.vmos_phone_instagram.asyncio.sleep", AsyncMock())
    saved = frame(("Редактировать профиль", 100), ("new.handle", 900))
    phone._screen = AsyncMock(return_value=saved)
    assert await phone._confirm_username_notice(frame(("Threads", 900))) is saved
    assert [x.args[1] for x in client.phone_command.await_args_list] == [
        "dumpsys window | grep -m 1 mCurrentFocus", "input tap 540 1692"]
    phone._screen.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("problem", ["other_copy", "other_app", "disabled", "duplicate", "other_description", "invalid_bounds"])
async def test_notice_requires_unambiguous_dialog_and_correct_copy(monkeypatch, problem):
    nodes = notice_nodes()
    focus = "u17 com.instagram.android/.Main"
    if problem == "other_copy": focus = "u13 com.instagram.android/.Main"
    if problem == "other_app": focus = "u17 com.other.app/.Main"
    if problem == "disabled": nodes[-1]["enabled"] = "false"
    if problem == "duplicate": nodes.append(dict(nodes[-1]))
    if problem == "other_description": nodes[1]["text"] = "Confirm your identity"
    if problem == "invalid_bounds": nodes[-1]["bounds"] = "[0,0][1200,2600]"
    client = SimpleNamespace(phone_command=AsyncMock(return_value=focus))
    phone = InstagramPhone(client, "PAD", "old.handle", android_user_id=17)
    monkeypatch.setattr("app.services.vmos_native_identity.read_native_profile_nodes", AsyncMock(return_value=nodes))
    with pytest.raises((VMOSCloudError, InstagramAccountMissing)):
        await phone._confirm_username_notice(frame(("Threads", 900)))
    assert not any(x.args[1].startswith("input") for x in client.phone_command.await_args_list)


@pytest.mark.asyncio
async def test_unknown_security_dialog_is_not_dismissed(monkeypatch):
    nodes = notice_nodes();nodes[0]["text"] = "Подтвердите личность"
    client = SimpleNamespace(phone_command=AsyncMock())
    phone = InstagramPhone(client, "PAD", "old.handle", android_user_id=17)
    monkeypatch.setattr("app.services.vmos_native_identity.read_native_profile_nodes", AsyncMock(return_value=nodes))
    current = frame(("Подтвердите личность", 800))
    assert await phone._confirm_username_notice(current) is current
    client.phone_command.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["opening", "saving", "delayed"])
async def test_username_save_reads_result_after_notice_without_repeating_save(monkeypatch, stage):
    client = SimpleNamespace(phone_command=AsyncMock(), phone_input_text=AsyncMock())
    phone = InstagramPhone(client, "PAD", "old.handle", android_user_id=17)
    editor = frame(("Редактировать профиль", 100), ("Имя пользователя", 850), ("old.handle", 930))
    form = frame(("Имя пользователя", 100), ("new.handle", 400), ("Сохранить", 120))
    notice = frame(("Threads", 900))
    saved = frame(("Редактировать профиль", 100), ("new.handle", 930))
    phone.open_editor = AsyncMock(return_value=editor)
    phone._nodes = AsyncMock(return_value=[{"class":"android.widget.EditText", "text":"new.handle", "bounds":"[100,350][800,450]"}])
    phone._screen = AsyncMock(side_effect=[notice if stage == "opening" else form, form,
                                         notice if stage == "saving" else saved if stage == "opening" else form]
                                        + ([notice] if stage == "delayed" else []))
    phone._tap = AsyncMock()
    phone._confirm_username_notice = AsyncMock(side_effect=(lambda current: (form if stage == "opening" else saved) if current is notice else current))
    monkeypatch.setattr("app.services.vmos_phone_instagram.asyncio.sleep", AsyncMock())
    await phone._edit_text("username", "new.handle")
    client.phone_input_text.assert_awaited_once_with("PAD", "new.handle")
    assert sum(x.args == (400, 140) for x in phone._tap.await_args_list) == 1
