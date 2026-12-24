"""The phone editor must refuse to edit a different TikTok account."""

import io
from unittest.mock import AsyncMock

import pytest
from PIL import Image, ImageDraw

from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_profile_phone import (Node, ProfilePhone, TikTokUsernameCooldown, TikTokUsernameUnavailable,
                                             _avatar_story_selected, _bio_field_matches, _parse_nodes,
                                             _pencil_profile_visible, _username_row)
from app.services.vmos_screen import PhoneScreen, ScreenLine


def node(*, text: str = "", description: str = "") -> str:
    return (f'<node text="{text}" content-desc="{description}" '
            'class="android.widget.Button" package="com.ss.android.ugc.trill" '
            'clickable="true" enabled="true" bounds="[0,100][1080,200]" />')


def test_avatar_story_checkbox_reads_red_rim_not_white_check_mark() -> None:
    image = Image.new("RGB", (1080, 2400), "white")
    image.putpixel((60, 2060), (254, 43, 84))
    image.putpixel((84, 2070), (255, 255, 255))
    output = io.BytesIO()
    image.save(output, format="PNG")
    assert _avatar_story_selected(PhoneScreen((), image=output.getvalue()))

    image.putpixel((60, 2060), (252, 252, 252))
    output = io.BytesIO()
    image.save(output, format="PNG")
    assert not _avatar_story_selected(PhoneScreen((), image=output.getvalue()))


@pytest.mark.asyncio
async def test_optional_facebook_consent_is_declined_without_granting_access(monkeypatch):
    request = PhoneScreen((
        ScreenLine("Разрешить TikTok доступ к списку ваших друзей в", 200, 900, 880, 1000),
        ScreenLine("Facebook и почтовому адресу?", 200, 1000, 880, 1100),
        ScreenLine("Не разрешать", 190, 1550, 480, 1600),
        ScreenLine("OK", 700, 1550, 780, 1600),
    ))
    phone = ProfilePhone(object(), "PAD")
    monkeypatch.setattr(phone, "_screen", AsyncMock(return_value=PhoneScreen(())))
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_screen_tap", tap)
    assert await phone.dismiss_optional_data_prompt(request) is True
    tap.assert_awaited_once_with(335, 1575)


@pytest.mark.asyncio
async def test_security_screen_and_unknown_facebook_request_are_not_clicked(monkeypatch):
    phone = ProfilePhone(object(), "PAD")
    tap = AsyncMock();monkeypatch.setattr(phone, "_screen_tap", tap)
    for text in ("TikTok Facebook security challenge: confirm your identity",
                 "Allow TikTok Facebook friends list access"):
        request = PhoneScreen((ScreenLine(text, 200, 900, 880, 1100),
                               ScreenLine("Don't allow", 200, 1550, 480, 1600)))
        assert await phone.dismiss_optional_data_prompt(request) is False
    tap.assert_not_awaited()


@pytest.mark.asyncio
async def test_optional_consent_not_dismissed_stops_without_repeated_taps(monkeypatch):
    request = PhoneScreen((ScreenLine("Allow TikTok Facebook friends list and email address", 200, 900, 880, 1100),
                           ScreenLine("Don't allow", 200, 1550, 480, 1600)))
    phone = ProfilePhone(object(), "PAD")
    monkeypatch.setattr(phone, "_screen", AsyncMock(return_value=request))
    tap = AsyncMock();monkeypatch.setattr(phone, "_screen_tap", tap)
    with pytest.raises(VMOSCloudError, match="не закрыл"):
        await phone.dismiss_optional_data_prompt(request)
    tap.assert_awaited_once()


@pytest.mark.asyncio
async def test_visual_bio_save_reads_multiline_field_back(monkeypatch) -> None:
    value = "Game Highlights • Best Moments • Stream Moments • News"
    editor = PhoneScreen((
        ScreenLine("Изменить профиль", 380, 110, 710, 165),
        ScreenLine("Описание", 82, 1338, 277, 1370),
    ))
    field = PhoneScreen((ScreenLine("Описание", 200, 300, 450, 345),))
    save = ScreenLine("Сохранить", 796, 128, 1032, 170)
    entry = PhoneScreen((
        ScreenLine("Описание", 200, 300, 450, 345),
        ScreenLine("Game Highlights » Best Moments » Stream", 93, 634, 962, 678),
        ScreenLine("Moments » News", 93, 690, 500, 734),
        ScreenLine("54/160", 900, 1040, 1050, 1090),
        save,
    ), words=(save,))
    assert _bio_field_matches(entry, value)
    assert not _bio_field_matches(entry, value.replace("News", "Clip"))
    phone = ProfilePhone(object(), "PAD")
    monkeypatch.setattr(PhoneScreen, "red_pixels", lambda self, _box: 20)
    monkeypatch.setattr("app.services.vmos_profile_phone.asyncio.sleep", AsyncMock())
    monkeypatch.setattr(phone, "_screen", AsyncMock(side_effect=(editor, field, entry, editor, entry, editor)))
    monkeypatch.setattr(phone, "_screen_tap", AsyncMock())
    monkeypatch.setattr(phone, "nodes", AsyncMock(return_value=[]))
    monkeypatch.setattr(phone, "back", AsyncMock())
    phone.vmos = type("FakeVMOS", (), {
        "phone_command": AsyncMock(return_value=""),
        "phone_input_text": AsyncMock(),
    })()

    await phone._change_visual("Описание", value)

    assert [call.args for call in phone._screen_tap.await_args_list] == [
        (920, 1354), save.center, (920, 1354),
    ]
    phone.back.assert_awaited_once()


def test_bio_readback_allows_single_ocr_zero_for_letter_o() -> None:
    value = "В тг больше интересного - https://t.me/+cQD-o49AJNQ3ZTVi"
    shot = PhoneScreen((
        ScreenLine("В тг больше интересного -", 90, 630, 750, 680),
        ScreenLine("https://t.me/+cQD-049AJNQ3ZTVi", 90, 690, 950, 740),
        ScreenLine("56", 900, 1040, 960, 1090),
    ))
    assert _bio_field_matches(shot, value)
    assert not _bio_field_matches(shot, value.replace("ZTVi", "ZTVx"))
    assert not _bio_field_matches(shot, value + "x")


@pytest.mark.asyncio
async def test_username_cooldown_stops_before_typing(monkeypatch) -> None:
    class FakeVMOS:
        phone_command = AsyncMock()
        phone_input_text = AsyncMock()

    editor = PhoneScreen((
        ScreenLine("Изменить профиль", 350, 110, 700, 170),
        ScreenLine("Имя пользователя", 75, 900, 340, 950),
    ))
    field = PhoneScreen((
        ScreenLine("Имя пользователя", 100, 300, 550, 350),
        ScreenLine("Его можно будет изменить снова через 29 ноября 2026.",
                   40, 475, 950, 530),
    ))
    phone = ProfilePhone(FakeVMOS(), "PAD")
    monkeypatch.setattr(phone, "_screen", AsyncMock(side_effect=(editor, field)))
    monkeypatch.setattr(phone, "_screen_tap", AsyncMock())

    with pytest.raises(TikTokUsernameCooldown):
        await phone._change_visual("Имя пользователя", "level_up_stream12")
    phone.vmos.phone_input_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_visual_username_waits_for_save_to_become_enabled(monkeypatch) -> None:
    class FakeVMOS:
        phone_command = AsyncMock(return_value="")
        phone_input_text = AsyncMock(return_value=None)

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr("app.services.vmos_profile_phone.asyncio.sleep", no_sleep)
    monkeypatch.setattr(PhoneScreen, "red_pixels",
                        lambda self, _box: 20 if "enabled marker" in self.text else 0)
    current = PhoneScreen((
        ScreenLine("Изменить профиль", 380, 110, 710, 165),
        ScreenLine("Имя пользователя", 100, 1080, 350, 1120),
        ScreenLine("old_name >", 780, 1080, 950, 1120),
    ))
    field = PhoneScreen((ScreenLine("Имя пользователя", 300, 298, 700, 347),))
    value = ScreenLine("new_name", 100, 370, 400, 420)
    save = ScreenLine("Сохранить", 830, 125, 1010, 170)
    disabled = PhoneScreen((value, save), words=(value, save))
    enabled = PhoneScreen((value, save, ScreenLine("enabled marker", 0, 2200, 100, 2240)),
                          words=(value, save))
    saved = PhoneScreen((
        ScreenLine("Изменить профиль", 380, 110, 710, 165),
        ScreenLine("tiktok.com/@new_name", 500, 1200, 950, 1250),
    ))
    phone = ProfilePhone(FakeVMOS(), "PAD")
    monkeypatch.setattr(phone, "_screen", AsyncMock(side_effect=(current, field, disabled, enabled, saved)))
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_screen_tap", tap)

    await phone._change_visual("Имя пользователя", "new_name")

    assert tap.await_args_list[-1].args == save.center
    phone.vmos.phone_input_text.assert_awaited_once_with("PAD", "new_name")


@pytest.mark.asyncio
async def test_visual_username_waits_for_save_label_to_appear(monkeypatch) -> None:
    class FakeVMOS:
        phone_command = AsyncMock(return_value="")
        phone_input_text = AsyncMock(return_value=None)

    monkeypatch.setattr("app.services.vmos_profile_phone.asyncio.sleep", AsyncMock())
    monkeypatch.setattr(PhoneScreen, "red_pixels", lambda self, _box: 20)
    editor = PhoneScreen((ScreenLine("Edit profile", 380, 110, 710, 165),
                          ScreenLine("Username", 100, 1080, 350, 1120)))
    field = PhoneScreen((ScreenLine("Username", 300, 130, 700, 180),))
    value = ScreenLine("new_name", 100, 370, 400, 420)
    waiting = PhoneScreen((value,))
    save = ScreenLine("Save", 920, 125, 1030, 170)
    enabled = PhoneScreen((value, save), words=(value, save))
    saved = PhoneScreen((ScreenLine("Edit profile", 380, 110, 710, 165),
                         ScreenLine("tiktok.com/@new_name", 500, 1200, 950, 1250)))
    phone = ProfilePhone(FakeVMOS(), "PAD")
    monkeypatch.setattr(phone, "_screen", AsyncMock(side_effect=(editor, field, waiting, enabled, saved)))
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_screen_tap", tap)

    await phone._change_visual("Имя пользователя", "new_name")

    assert tap.await_args_list[-1].args == save.center


@pytest.mark.asyncio
async def test_visual_username_below_help_text_taps_enabled_save(monkeypatch) -> None:
    """The live Russian UI places the handle around y=800, below the old cutoff."""
    class FakeVMOS:
        phone_command = AsyncMock(return_value="")
        phone_input_text = AsyncMock(return_value=None)

    monkeypatch.setattr("app.services.vmos_profile_phone.asyncio.sleep", AsyncMock())
    monkeypatch.setattr(PhoneScreen, "red_pixels", lambda self, _box: 2995)
    editor = PhoneScreen((
        ScreenLine("Изменить профиль", 380, 110, 710, 165),
        ScreenLine("Имя пользователя", 70, 940, 320, 990),
    ))
    field = PhoneScreen((ScreenLine("Имя пользователя", 45, 290, 670, 355),))
    save = ScreenLine("Сохранить", 790, 125, 1040, 185)
    filled = PhoneScreen((
        ScreenLine("inside.gta20|", 90, 770, 465, 825), save,
        ScreenLine("www.tiktok.com/@inside.gta20", 45, 900, 620, 950),
    ), words=(save,))
    saved = PhoneScreen((
        ScreenLine("Изменить профиль", 380, 110, 710, 165),
        ScreenLine("tiktok.com/@inside.gta20", 500, 1200, 970, 1250),
    ))
    phone = ProfilePhone(FakeVMOS(), "PAD")
    monkeypatch.setattr(phone, "_screen", AsyncMock(side_effect=(editor, field, filled, saved)))
    monkeypatch.setattr(phone, "nodes", AsyncMock(return_value=[]))
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_screen_tap", tap)

    await phone._change_visual("Имя пользователя", "inside.gta20")

    assert [call.args for call in tap.await_args_list] == [(920, 965), save.center]


@pytest.mark.asyncio
async def test_visual_username_confirms_30_day_dialog(monkeypatch) -> None:
    class FakeVMOS:
        phone_command = AsyncMock(return_value="")
        phone_input_text = AsyncMock(return_value=None)

    monkeypatch.setattr("app.services.vmos_profile_phone.asyncio.sleep", AsyncMock())
    monkeypatch.setattr(PhoneScreen, "red_pixels", lambda self, _box: 2995)
    editor = PhoneScreen((
        ScreenLine("Изменить профиль", 380, 110, 710, 165),
        ScreenLine("Имя пользователя", 70, 940, 320, 990),
    ))
    field = PhoneScreen((ScreenLine("Имя пользователя", 45, 290, 670, 355),))
    save = ScreenLine("Сохранить", 790, 125, 1040, 185)
    filled = PhoneScreen((ScreenLine("inside.gta20|", 90, 770, 465, 825), save),
                         words=(save,))
    confirm = ScreenLine("Подтвердить", 590, 1400, 920, 1500)
    dialog = PhoneScreen((
        ScreenLine("Обновить имя", 300, 1010, 740, 1080),
        ScreenLine("пользователя?", 300, 1090, 740, 1160),
        ScreenLine("можно раз в 30 дней.", 210, 1240, 850, 1300),
        confirm,
    ), words=(confirm,))
    saved = PhoneScreen((
        ScreenLine("Изменить профиль", 380, 110, 710, 165),
        ScreenLine("tiktok.com/@inside.gta20", 500, 1200, 970, 1250),
    ))
    phone = ProfilePhone(FakeVMOS(), "PAD")
    monkeypatch.setattr(phone, "_screen", AsyncMock(
        side_effect=(editor, field, filled, dialog, saved)))
    monkeypatch.setattr(phone, "nodes", AsyncMock(return_value=[]))
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_screen_tap", tap)

    await phone._change_visual("Имя пользователя", "inside.gta20")

    assert [call.args for call in tap.await_args_list] == [
        (920, 965), save.center, confirm.center,
    ]


@pytest.mark.asyncio
async def test_visual_save_uses_accessibility_when_ocr_misses_button(monkeypatch) -> None:
    class FakeVMOS:
        phone_command = AsyncMock(return_value="")
        phone_input_text = AsyncMock(return_value=None)

    monkeypatch.setattr("app.services.vmos_profile_phone.asyncio.sleep", AsyncMock())
    editor = PhoneScreen((ScreenLine("Edit profile", 380, 110, 710, 165),
                          ScreenLine("Username", 100, 1080, 350, 1120)))
    field = PhoneScreen((ScreenLine("Username", 300, 130, 700, 180),))
    filled = PhoneScreen((ScreenLine("new_name", 100, 370, 400, 420),))
    saved = PhoneScreen((ScreenLine("Edit profile", 380, 110, 710, 165),
                         ScreenLine("tiktok.com/@new_name", 500, 1200, 950, 1250)))
    button = Node("Save", "", "android.widget.Button", True, True, (897, 90, 1056, 210))
    phone = ProfilePhone(FakeVMOS(), "PAD")
    monkeypatch.setattr(phone, "_screen", AsyncMock(side_effect=(editor, field, filled, saved)))
    monkeypatch.setattr(phone, "nodes", AsyncMock(side_effect=lambda query: [button]
                         if query == "android.widget.Button" else []))
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_screen_tap", tap)

    await phone._change_visual("Имя пользователя", "new_name")

    assert tap.await_args_list[-1].args == button.center


@pytest.mark.asyncio
async def test_visual_name_confirms_popup_at_middle_of_screen(monkeypatch) -> None:
    class FakeVMOS:
        phone_command = AsyncMock(return_value="")
        phone_input_text = AsyncMock(return_value=None)

    monkeypatch.setattr("app.services.vmos_profile_phone.asyncio.sleep", AsyncMock())
    monkeypatch.setattr(PhoneScreen, "red_pixels", lambda self, _box: 20)
    current = PhoneScreen((
        ScreenLine("Изменить профиль", 380, 110, 710, 165),
        ScreenLine("Имя", 70, 920, 130, 965),
    ))
    field = PhoneScreen((ScreenLine("Имя", 450, 125, 620, 180),))
    value = ScreenLine("NoFilterTalks", 100, 370, 410, 420)
    save = ScreenLine("Сохранить", 830, 125, 1010, 170)
    filled = PhoneScreen((value, save), words=(value, save))
    confirm = ScreenLine("Подтвердить", 690, 1395, 865, 1450)
    popup = PhoneScreen((
        ScreenLine("Имя можно менять раз в 7 дней", 250, 1110, 830, 1160),
        confirm,
    ), words=(confirm,))
    saved = PhoneScreen((
        ScreenLine("Изменить профиль", 380, 110, 710, 165),
        ScreenLine("NoFilterTalks >", 780, 920, 1000, 965),
    ))
    phone = ProfilePhone(FakeVMOS(), "PAD")
    monkeypatch.setattr(phone, "_screen", AsyncMock(side_effect=(current, field, filled, popup, saved)))
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_screen_tap", tap)

    await phone._change_visual("Имя", "NoFilterTalks")

    assert [call.args for call in tap.await_args_list] == [
        (920, 942), save.center, confirm.center,
    ]


@pytest.mark.asyncio
async def test_visual_name_uses_exact_edit_text_when_ocr_reads_caret_as_letter(monkeypatch) -> None:
    class FakeVMOS:
        phone_command = AsyncMock(return_value="")
        phone_input_text = AsyncMock(return_value=None)

    monkeypatch.setattr("app.services.vmos_profile_phone.asyncio.sleep", AsyncMock())
    monkeypatch.setattr(PhoneScreen, "red_pixels", lambda self, _box: 20)
    editor = PhoneScreen((
        ScreenLine("Edit profile", 380, 110, 710, 165),
        ScreenLine("Name", 70, 920, 130, 965),
    ))
    field = PhoneScreen((ScreenLine("Name", 450, 125, 620, 180),))
    value = "Game Rush"
    save = ScreenLine("Save", 920, 125, 1030, 170)
    filled = PhoneScreen((ScreenLine("Game Rushl", 50, 390, 290, 456), save),
                         words=(save,))
    confirm = ScreenLine("Confirm", 662, 1401, 838, 1439)
    popup = PhoneScreen((ScreenLine("Set nickname?", 300, 1050, 800, 1100),
                         confirm), words=(confirm,))
    saved = PhoneScreen((ScreenLine("Edit profile", 380, 110, 710, 165),
                         ScreenLine("Game Rush >", 740, 920, 990, 965)))
    phone = ProfilePhone(FakeVMOS(), "PAD")
    monkeypatch.setattr(phone, "_screen", AsyncMock(side_effect=(editor, field, filled, popup, saved)))
    monkeypatch.setattr(phone, "nodes", AsyncMock(return_value=[
        Node(value, "", "android.widget.EditText", True, True, (48, 384, 1080, 488)),
    ]))
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_screen_tap", tap)

    await phone._change_visual("Имя", value)

    assert [call.args for call in tap.await_args_list] == [
        (920, 942), save.center, confirm.center,
    ]


@pytest.mark.asyncio
async def test_visual_nickname_readback_requires_exact_value(monkeypatch) -> None:
    editor = PhoneScreen((
        ScreenLine("Изменить профиль", 380, 110, 710, 165),
        ScreenLine("NoFilterTalks >", 740, 920, 990, 965),
    ))
    phone = ProfilePhone(object(), "PAD")

    async def open_editor(handle):
        assert handle == "clip_show1515"
        phone._visual = True

    monkeypatch.setattr(phone, "open_editor", open_editor)
    monkeypatch.setattr(phone, "_screen", AsyncMock(return_value=editor))
    assert await phone.nickname_is_saved("clip_show1515", "NoFilterTalks") is True
    assert await phone.nickname_is_saved("clip_show1515", "NoFilter") is False


@pytest.mark.asyncio
async def test_french_profile_editor_uses_verified_button_at_current_height(monkeypatch) -> None:
    profile = PhoneScreen((
        ScreenLine("@filmgods1214", 377, 255, 702, 298),
        ScreenLine("Partager le profil", 405, 559, 686, 593),
    ))
    editor = PhoneScreen((
        ScreenLine("Modifier le profil", 390, 110, 690, 180),
        ScreenLine("Nom d'utilisateur", 180, 1045, 390, 1095),
        ScreenLine("filmgods1214 >", 780, 1050, 935, 1100),
        ScreenLine("tiktok.com/@filmgods1214 4)", 550, 1200, 900, 1250),
    ))
    phone = ProfilePhone(object(), "PAD-FR")
    screens = iter((profile, editor))
    monkeypatch.setattr(phone, "_screen", AsyncMock(side_effect=lambda: next(screens)))
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_screen_tap", tap)

    await phone._open_editor_visual("filmgods1214")
    tap.assert_awaited_once_with(265, 576)


@pytest.mark.asyncio
async def test_titleless_setup_profile_opens_editor_for_exact_account(monkeypatch) -> None:
    profile = PhoneScreen((
        ScreenLine("@user8669057029982", 45, 350, 430, 390),
        ScreenLine("Добавить описание", 70, 590, 410, 640),
        ScreenLine("Профиль", 910, 2325, 1050, 2380),
    ))
    editor = PhoneScreen((
        ScreenLine("Добавить фон", 700, 110, 1040, 170),
        ScreenLine("Изменить фото", 350, 600, 790, 650),
        ScreenLine("Имя", 70, 770, 210, 810),
        ScreenLine("Имя", 70, 880, 210, 920),
        ScreenLine("пользователя", 70, 940, 320, 990),
        ScreenLine("user8669057029982", 420, 900, 850, 950),
        ScreenLine("Описание", 70, 1320, 280, 1370),
    ))
    phone = ProfilePhone(object(), "PAD-RU")
    monkeypatch.setattr(phone, "_screen", AsyncMock(side_effect=(profile, profile, editor)))
    monkeypatch.setattr("app.services.vmos_profile_phone.asyncio.sleep", AsyncMock())
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_screen_tap", tap)

    await phone._open_editor_visual("user8669057029982")

    tap.assert_awaited_once_with(90, 145)
    assert _username_row(editor).text == "пользователя"


@pytest.mark.asyncio
async def test_pencil_profile_opens_editor_only_for_exact_account(monkeypatch) -> None:
    profile = PhoneScreen((
        ScreenLine("Level UP", 90, 260, 410, 310),
        ScreenLine("@level.up146", 60, 345, 310, 395),
        ScreenLine("Подписки", 70, 495, 190, 535),
        ScreenLine("Подписчиков", 290, 495, 470, 535),
        ScreenLine("Лайки", 550, 495, 650, 535),
        ScreenLine("Профиль", 920, 2340, 1050, 2390),
    ))
    editor = PhoneScreen((
        ScreenLine("Изменить профиль", 375, 110, 720, 165),
        ScreenLine("@level.up146", 390, 1040, 680, 1090),
    ))
    phone = ProfilePhone(object(), "PAD-RU")
    monkeypatch.setattr(phone, "_screen", AsyncMock(side_effect=(profile, editor)))
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_screen_tap", tap)

    assert _pencil_profile_visible(profile, "level.up146")
    assert not _pencil_profile_visible(profile, "different_account")
    await phone._open_editor_visual("level.up146")
    tap.assert_awaited_once_with(90, 145)


@pytest.mark.asyncio
async def test_setup_editor_uses_exact_native_identity_when_ocr_confuses_digits(monkeypatch):
    profile = PhoneScreen((
        ScreenLine("@clipstépd - Verified business", 48, 350, 630, 395),
        ScreenLine("Добавить описание", 70, 590, 410, 640),
        ScreenLine("Профиль", 920, 2340, 1050, 2390),
    ))
    editor = PhoneScreen((
        ScreenLine("Изменить профиль", 375, 110, 720, 165),
        ScreenLine("clipstépd", 400, 900, 800, 950),
    ))
    client = type("Client", (), {"phone_command": AsyncMock()})()
    phone = ProfilePhone(client, "PAD", package_name="com.zhiliaoapp.musically")
    monkeypatch.setattr(phone, "_screen", AsyncMock(side_effect=(profile, editor)))
    native_owner = AsyncMock(return_value="clip5t6pd")
    native_editor = AsyncMock(return_value="clip5t6pd")
    monkeypatch.setattr("app.services.vmos_native_identity.read_native_profile_owner", native_owner)
    monkeypatch.setattr("app.services.vmos_native_identity.read_native_editor_handle", native_editor)
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_screen_tap", tap)

    await phone._open_editor_visual("clip5t6pd")

    tap.assert_awaited_once_with(90, 145)
    native_owner.assert_awaited_once_with(client, "PAD", "com.zhiliaoapp.musically")
    native_editor.assert_awaited_once_with(client, "PAD", "com.zhiliaoapp.musically")


@pytest.mark.asyncio
async def test_native_owner_mismatch_stops_before_opening_editor(monkeypatch):
    profile = PhoneScreen((
        ScreenLine("@misread", 48, 350, 630, 395),
        ScreenLine("Добавить описание", 70, 590, 410, 640),
        ScreenLine("Профиль", 920, 2340, 1050, 2390),
    ))
    phone = ProfilePhone(type("Client", (), {"phone_command": AsyncMock()})(), "PAD")
    monkeypatch.setattr(phone, "_screen", AsyncMock(return_value=profile))
    monkeypatch.setattr("app.services.vmos_native_identity.read_native_profile_owner",
                        AsyncMock(return_value="another_account"))
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_screen_tap", tap)
    with pytest.raises(VMOSCloudError, match="другой"):
        await phone._open_editor_visual("expected_account")
    tap.assert_not_awaited()


def test_pencil_profile_accepts_business_badge_after_exact_handle() -> None:
    def profile(handle_line: str) -> PhoneScreen:
        return PhoneScreen((
            ScreenLine(handle_line, 48, 388, 633, 421),
            ScreenLine("Подписки", 49, 534, 204, 562),
            ScreenLine("Подписчиков", 279, 534, 488, 562),
            ScreenLine("Лайки", 559, 533, 658, 558),
            ScreenLine("Профиль", 908, 2355, 1039, 2382),
        ))

    assert _pencil_profile_visible(profile("@inside.gta20 - & Verified business"), "inside.gta20")
    assert _pencil_profile_visible(profile("@inside.gta20& Verified business"), "inside.gta20")
    assert not _pencil_profile_visible(profile("@inside.gta201& Verified business"), "inside.gta20")
    assert not _pencil_profile_visible(profile("@inside.gta201 - Verified business"), "inside.gta20")
    assert not _pencil_profile_visible(profile("@other - Verified business"), "inside.gta20")


def test_pencil_profile_recovers_when_bottom_ocr_is_malformed(monkeypatch) -> None:
    profile = PhoneScreen((
        ScreenLine("@inside.gta20 - & Verified business", 48, 388, 633, 421),
        ScreenLine("Подписки", 49, 534, 204, 562),
        ScreenLine("Подписчиков", 279, 534, 488, 562),
        ScreenLine("Лайки", 559, 533, 658, 558),
        ScreenLine("raw tsv data with Профиль", 10, 1000, 1060, 1100),
    ), image=b"screenshot")
    monkeypatch.setattr(PhoneScreen, "region_text",
                        lambda _self, _box, **_kwargs: "Профиль\n")
    assert _pencil_profile_visible(profile, "inside.gta20")
    assert not _pencil_profile_visible(profile, "different")
    monkeypatch.setattr(PhoneScreen, "region_text",
                        lambda _self, _box, **_kwargs: "Главная\n")
    assert not _pencil_profile_visible(profile, "inside.gta20")


@pytest.mark.asyncio
async def test_profile_editor_accepts_lower_share_button(monkeypatch) -> None:
    profile = PhoneScreen((
        ScreenLine("@malii8511", 421, 703, 655, 745),
        ScreenLine("Поделиться профилем", 354, 1015, 738, 1051),
    ))
    editor = PhoneScreen((
        ScreenLine("Изменить профиль", 380, 110, 710, 165),
        ScreenLine("@malii8511", 400, 1050, 650, 1090),
    ))
    phone = ProfilePhone(object(), "PAD-RU")
    screens = iter((profile, editor))
    monkeypatch.setattr(phone, "_screen", AsyncMock(side_effect=lambda: next(screens)))
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_screen_tap", tap)

    await phone._open_editor_visual("malii8511")
    tap.assert_awaited_once_with(214, 1033)


@pytest.mark.asyncio
async def test_french_profile_editor_restores_scrolled_profile(monkeypatch) -> None:
    scrolled = PhoneScreen((
        ScreenLine("filmgods1214 v", 344, 125, 708, 183),
        ScreenLine("Profil", 934, 2338, 1012, 2361),
    ))
    at_top = PhoneScreen((
        ScreenLine("@filmgods1214", 377, 572, 702, 614),
        ScreenLine("Partager le profil", 405, 875, 686, 909),
    ))
    editor = PhoneScreen((
        ScreenLine("Modifier le profil", 390, 110, 690, 180),
        ScreenLine("@filmgods1214", 377, 980, 702, 1020),
    ))

    class Client:
        async def phone_command(self, _pad, command):
            assert command == "input swipe 540 650 540 1750 340"

    phone = ProfilePhone(Client(), "PAD-FR")
    screens = iter((scrolled, scrolled, at_top, editor))
    monkeypatch.setattr(phone, "_screen", AsyncMock(side_effect=lambda: next(screens)))
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_screen_tap", tap)
    monkeypatch.setattr("app.services.vmos_profile_phone.asyncio.sleep", AsyncMock())

    await phone._open_editor_visual("filmgods1214")
    assert [call.args for call in tap.await_args_list] == [(973, 2349), (265, 892)]


@pytest.mark.asyncio
async def test_russian_feed_opens_verified_profile_editor(monkeypatch) -> None:
    feed = PhoneScreen((ScreenLine("Профиль", 918, 2357, 1027, 2382),))
    profile = PhoneScreen((
        ScreenLine("@qqqqqqq777", 423, 503, 653, 539),
        ScreenLine("Поделиться профилем", 511, 770, 844, 801),
    ))
    editor = PhoneScreen((
        ScreenLine("Изменить профиль", 380, 110, 710, 165),
        ScreenLine("@qqqqqqq777", 400, 1050, 650, 1090),
    ))
    phone = ProfilePhone(object(), "PAD-RU")
    screens = iter((feed, profile, editor))
    monkeypatch.setattr(phone, "_screen", AsyncMock(side_effect=lambda: next(screens)))
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_screen_tap", tap)

    await phone._open_editor_visual("qqqqqqq777")
    assert [call.args for call in tap.await_args_list] == [(972, 2369), (371, 785)]


@pytest.mark.asyncio
async def test_visual_switch_selects_exact_account_row(monkeypatch) -> None:
    current = PhoneScreen((
        ScreenLine("qqqqqqq", 417, 115, 567, 149),
        ScreenLine("@qqqqqqq777", 423, 503, 653, 539),
        ScreenLine("Поделиться профилем", 511, 770, 844, 801),
    ))
    choices = PhoneScreen((
        ScreenLine("qqqqqqq777", 224, 1885, 447, 1934),
        ScreenLine("qqqqqqqqqqq7", 224, 2078, 484, 2119),
    ))
    selected = PhoneScreen((
        ScreenLine("@qqqqqqqqqqq7", 399, 503, 681, 541),
        ScreenLine("Поделиться профилем", 511, 770, 844, 801),
    ))
    phone = ProfilePhone(object(), "PAD-RU")
    screens = iter((current, choices, selected))
    monkeypatch.setattr(phone, "_screen", AsyncMock(side_effect=lambda: next(screens)))
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_screen_tap", tap)

    await phone.switch_account_visual("qqqqqqq777", "qqqqqqqqqqq7")
    assert [call.args for call in tap.await_args_list] == [(492, 132), (354, 2098)]


@pytest.mark.asyncio
async def test_visual_switch_waits_for_account_rows_to_render(monkeypatch) -> None:
    current = PhoneScreen((
        ScreenLine("qqqqqqq", 417, 115, 567, 149),
        ScreenLine("@qqqqqqq777", 423, 503, 653, 539),
        ScreenLine("Поделиться профилем", 511, 770, 844, 801),
    ))
    loading = PhoneScreen((ScreenLine("Switch account", 350, 1800, 650, 1850),))
    choices = PhoneScreen((ScreenLine("qqqqqqqqqqq7", 224, 2078, 484, 2119),))
    selected = PhoneScreen((
        ScreenLine("@qqqqqqqqqqq7", 399, 503, 681, 541),
        ScreenLine("Поделиться профилем", 511, 770, 844, 801),
    ))
    phone = ProfilePhone(object(), "PAD-RU")
    screens = iter((current, loading, choices, selected))
    monkeypatch.setattr(phone, "_screen", AsyncMock(side_effect=lambda: next(screens)))
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_screen_tap", tap)
    monkeypatch.setattr("app.services.vmos_profile_phone.asyncio.sleep", AsyncMock())

    await phone.switch_account_visual("qqqqqqq777", "qqqqqqqqqqq7")
    assert [call.args for call in tap.await_args_list] == [(492, 132), (354, 2098)]


@pytest.mark.asyncio
async def test_dismisses_verified_unfinished_publish_prompt(monkeypatch) -> None:
    image = Image.new("RGB", (1080, 2400), "white")
    ImageDraw.Draw(image).rectangle((545, 230, 880, 320), fill=(255, 35, 85))
    output = io.BytesIO()
    image.save(output, format="PNG")
    modal = PhoneScreen((
        ScreenLine("Продолжить редактирование", 190, 115, 750, 160),
        ScreenLine("публикации?", 190, 175, 480, 220),
    ), image=output.getvalue())
    profile = PhoneScreen((ScreenLine("@level.up146", 380, 350, 690, 390),))
    phone = ProfilePhone(object(), "PAD-RU")
    monkeypatch.setattr(phone, "_screen", AsyncMock(side_effect=(modal, profile)))
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_screen_tap", tap)

    assert await phone.dismiss_known_prompt() is True
    tap.assert_awaited_once_with(355, 270)


@pytest.mark.asyncio
async def test_dismisses_only_known_contacts_prompt(monkeypatch) -> None:
    modal = PhoneScreen((ScreenLine("Подпишитесь Ha друзей", 249, 685, 831, 736),))
    profile = PhoneScreen((ScreenLine("@qqqqqqq777", 423, 503, 653, 539),))
    phone = ProfilePhone(object(), "PAD-RU")
    screens = iter((modal, profile))
    monkeypatch.setattr(phone, "_screen", AsyncMock(side_effect=lambda: next(screens)))
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_screen_tap", tap)

    assert await phone.dismiss_known_prompt() is True
    tap.assert_awaited_once_with(960, 665)


@pytest.mark.asyncio
async def test_dismisses_tiktok_notification_permission_prompt(monkeypatch) -> None:
    modal = PhoneScreen((
        ScreenLine("Разрешить приложению", 200, 930, 800, 990),
        ScreenLine("TikTok отправлять", 200, 1000, 800, 1060),
        ScreenLine("уведомления?", 200, 1080, 800, 1140),
        ScreenLine("ЗАПРЕТИТЬ", 220, 1450, 860, 1510),
    ))
    profile = PhoneScreen((ScreenLine("@mefonohi", 400, 500, 680, 540),))

    class FakeVMOS:
        screenshot = AsyncMock(return_value=b"")
        phone_tap = AsyncMock(return_value=None)

    vmos = FakeVMOS()
    phone = ProfilePhone(vmos, "PAD-RU")
    monkeypatch.setattr(phone, "_screen", AsyncMock(return_value=modal))
    monkeypatch.setattr("app.services.vmos_android_profiles.read_screen",
                        AsyncMock(return_value=profile))
    monkeypatch.setattr("app.services.vmos_android_profiles.asyncio.sleep", AsyncMock())

    assert await phone.dismiss_known_prompt() is True
    vmos.phone_tap.assert_awaited_once_with("PAD-RU", 540, 1480)


@pytest.mark.asyncio
async def test_french_open_editor_accepts_exact_username_row(monkeypatch) -> None:
    editor = PhoneScreen((
        ScreenLine("Modifier le profil", 390, 110, 690, 180),
        ScreenLine("Nom d'utilisateur", 180, 1045, 390, 1095),
        ScreenLine("filmgods1214 >", 780, 1050, 935, 1100),
        ScreenLine("tiktok.com/@filmgods1214 4)", 550, 1200, 900, 1250),
    ))
    phone = ProfilePhone(object(), "PAD-FR")
    monkeypatch.setattr(phone, "_screen", AsyncMock(return_value=editor))
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_screen_tap", tap)

    await phone._open_editor_visual("filmgods1214")
    tap.assert_not_awaited()


@pytest.mark.asyncio
async def test_refuses_other_profile_before_touching_phone() -> None:
    class FakePhone:
        async def phone_command(self, _pad, script):
            if "Изменить профиль" in script:
                return node(text="Изменить профиль")
            if "Имя пользователя," in script:
                return node(description="Имя пользователя, another_account")
            return ""

        async def phone_tap(self, *_args, **_kwargs):
            pytest.fail("A different account must never be edited")

    phone = ProfilePhone(FakePhone(), "PAD-1")
    with pytest.raises(VMOSCloudError, match="другой TikTok-аккаунт"):
        await phone.update(expected_handle="expected_account",
                           nickname="New name", bio=None)


@pytest.mark.asyncio
async def test_editor_reads_actual_username_when_accessibility_keeps_old_handle(monkeypatch):
    class Client:
        async def phone_command(self, _pad, script):
            if "Изменить профиль" in script:
                return node(text="Изменить профиль")
            if "Имя пользователя," in script:
                return node(description="Имя пользователя, old_handle")
            return ""
        async def phone_tap(self, *_args, **_kwargs):
            pytest.fail("Reading the editor must not modify fields")
    phone = ProfilePhone(Client(), "PAD")
    read = AsyncMock(return_value="new_handle")
    monkeypatch.setattr("app.services.vmos_native_identity.read_native_editor_handle", read)
    await phone.open_editor("new_handle")
    read.assert_awaited_once()


@pytest.mark.asyncio
async def test_nickname_confirms_left_button_and_ignores_stale_accessibility_hint(monkeypatch):
    from test_native_identity_capacity import editor_nodes
    from app.services.vmos_native_identity import native_editor_nickname
    from app.services.vmos_profile_phone import _name_confirmation_button

    def editor(name):
        result = editor_nodes("expected")
        result[2]["text"] = name
        result.append({"content-desc": "Имя, Добавить имя", "bounds": "[34,706][1046,841]"})
        return result

    def field(value):
        return [
            {"text": "Имя"},
            {"text": value, "class": "android.widget.EditText", "enabled": "true",
             "bounds": "[45,473][1035,608]"},
            {"text": "Сохранить", "enabled": "true", "clickable": "true",
             "bounds": "[771,68][1058,192]"},
        ]

    popup = [
        {"text": "Никнейм можно менять не чаще, чем раз в 7 дн.", "enabled": "true"},
        {"text": "Подтвердить", "enabled": "true", "bounds": "[205,1343][480,1394]"},
        {"text": "Отмена", "enabled": "true", "bounds": "[659,1343][814,1394]"},
    ]
    client = type("Client", (), {"phone_command": AsyncMock(), "phone_input_text": AsyncMock()})()
    phone = ProfilePhone(client, "PAD")
    monkeypatch.setattr("app.services.vmos_profile_phone.asyncio.sleep", AsyncMock())
    monkeypatch.setattr(phone, "_native_nodes", AsyncMock(side_effect=[
        editor("Old name"), field("Old name"), field("VOLT"), popup, editor("VOLT"),
    ]))
    await phone._change("Имя", "VOLT", confirm_name=True)
    commands = [call.args[1] for call in client.phone_command.await_args_list]
    assert "input tap 342 1368" in commands
    assert "input tap 736 1368" not in commands
    assert native_editor_nickname(editor("VOLT")) == "VOLT"
    left = ScreenLine("Подтвердить", 205, 1343, 480, 1394)
    right = ScreenLine("Отмена", 659, 1343, 814, 1394)
    assert _name_confirmation_button(PhoneScreen((left, right), words=(left, right))) == left


@pytest.mark.asyncio
async def test_nickname_readback_refuses_old_hint_and_other_account(monkeypatch):
    from test_native_identity_capacity import editor_nodes
    client = type("Client", (), {"phone_command": AsyncMock()})()
    phone = ProfilePhone(client, "PAD")
    monkeypatch.setattr(phone, "open_editor", AsyncMock())
    current = editor_nodes("expected")
    current.append({"content-desc": "Имя, VOLT", "bounds": "[34,706][1046,841]"})
    monkeypatch.setattr(phone, "_native_nodes", AsyncMock(return_value=current))
    assert await phone.nickname_is_saved("expected", "VOLT") is False
    current[2]["text"] = "VOLT"
    assert await phone.nickname_is_saved("expected", "VOLT") is True
    with pytest.raises(VMOSCloudError, match="другой TikTok"):
        await phone.nickname_is_saved("another", "VOLT")


@pytest.mark.asyncio
async def test_native_username_confirms_warning_and_reads_actual_new_value(monkeypatch):
    from test_native_identity_capacity import editor_nodes
    current = editor_nodes("old_handle")
    fields = [{"text": "Имя пользователя"},
              {"text": "new_handle", "class": "android.widget.EditText", "enabled": "true", "bounds": "[45,500][1035,650]"},
              {"text": "Сохранить", "enabled": "true", "clickable": "true", "bounds": "[771,68][1058,192]"}]
    popup = [{"text": "Обновить имя пользователя? Можно менять раз в 30 дней.", "enabled": "true"},
             {"text": "Подтвердить", "enabled": "true", "bounds": "[205,1343][480,1394]"}]
    saved = editor_nodes("new_handle")
    saved[3]["content-desc"] = "Имя пользователя, old_handle"
    client = type("Client", (), {"phone_command": AsyncMock(), "phone_input_text": AsyncMock()})()
    phone = ProfilePhone(client, "PAD")
    monkeypatch.setattr("app.services.vmos_profile_phone.asyncio.sleep", AsyncMock())
    monkeypatch.setattr(phone, "_native_nodes", AsyncMock(side_effect=[current, fields, fields, popup, saved]))
    await phone._change("Имя пользователя", "new_handle")
    client.phone_input_text.assert_awaited_once_with("PAD", "new_handle")
    assert any(call.args[1] == "input tap 342 1368" for call in client.phone_command.await_args_list)


def test_accessibility_text_is_unescaped_before_verification() -> None:
    parsed = _parse_nodes(node(text="A &amp; B"))
    assert parsed[0].text == "A & B"


@pytest.mark.asyncio
async def test_unavailable_username_has_specific_error() -> None:
    class FakePhone:
        async def phone_command(self, _pad, _script):
            return ""

    phone = ProfilePhone(FakePhone(), "PAD-1")

    async def no_save(_needle):
        return []

    async def rejection():
        return [Node("Username is not available", "", "android.widget.TextView",
                     False, True, (0, 0, 1080, 200))]

    phone.nodes = no_save
    phone.visible_nodes = rejection
    with pytest.raises(TikTokUsernameUnavailable, match="недоступно"):
        await phone._save(username=True)


@pytest.mark.parametrize("text", [
    "Не удалось изменить имя пользователя. Попробуйте другое.",
    "Не удалось изменить имя\nпользователя.\nПопробуйте другое.",
    "ИМЯ ПОЛЬЗОВАТЕЛЯ НЕДОСТУПНО",
    "Username is not available",
    "Nom d'utilisateur indisponible",
])
def test_username_refusal_reads_observed_platform_message(text):
    from app.services.vmos_profile_phone import _username_unavailable_text
    assert _username_unavailable_text(text)


@pytest.mark.parametrize("text", [
    "Имя пользователя можно изменить только один раз в 30 дней.",
    "Не удалось изменить имя пользователя. Повторите позже.",
    "Проверьте подключение к сети. Попробуйте другое подключение.",
])
def test_username_refusal_does_not_guess_network_or_cooldown(text):
    from app.services.vmos_profile_phone import _username_unavailable_text
    assert not _username_unavailable_text(text)


@pytest.mark.asyncio
async def test_visual_refused_username_stops_before_disabled_save(monkeypatch):
    editor = PhoneScreen((ScreenLine("Изменить профиль", 305, 110, 776, 172),
                          ScreenLine("Имя пользователя", 79, 841, 388, 976)))
    field = PhoneScreen((ScreenLine("Имя пользователя", 45, 276, 658, 352),))
    refusal = PhoneScreen((ScreenLine("blametheping", 90, 719, 911, 854),
                           ScreenLine("Не удалось изменить имя пользователя.", 87, 956, 1035, 1000),
                           ScreenLine("Попробуйте другое.", 87, 1000, 1035, 1046)))
    client = type("Client", (), {"phone_command": AsyncMock(), "phone_input_text": AsyncMock()})()
    phone = ProfilePhone(client, "PAD")
    monkeypatch.setattr("app.services.vmos_profile_phone.asyncio.sleep", AsyncMock())
    monkeypatch.setattr(phone, "_screen", AsyncMock(side_effect=[editor, field, refusal]))
    tap = AsyncMock();monkeypatch.setattr(phone, "_screen_tap", tap)
    with pytest.raises(TikTokUsernameUnavailable) as error:
        await phone._change_visual("Имя пользователя", "blametheping")
    assert error.value.save_submitted is False
    assert tap.await_count == 1  # Open the field; never press Save or confirm.
    client.phone_input_text.assert_awaited_once_with("PAD", "blametheping")


@pytest.mark.asyncio
@pytest.mark.parametrize("after_save", [False, True])
async def test_native_refused_username_stops_without_save_retries(monkeypatch, after_save):
    from test_native_identity_capacity import editor_nodes
    current = editor_nodes("old_handle")
    fields = [{"text": "Имя пользователя"},
              {"text": "new_handle", "class": "android.widget.EditText", "enabled": "true", "bounds": "[90,719][911,854]"},
              {"text": "Сохранить", "enabled": "true", "clickable": "true", "bounds": "[771,68][1058,192]"}]
    refusal = [*fields[:2], {**fields[2], "enabled": "false"},
               {"text": "Не удалось изменить имя пользователя. Попробуйте другое.", "enabled": "true"}]
    sequence = [current, fields, fields if after_save else refusal]
    if after_save:
        sequence.append(refusal)
    client = type("Client", (), {"phone_command": AsyncMock(), "phone_input_text": AsyncMock()})()
    phone = ProfilePhone(client, "PAD")
    monkeypatch.setattr("app.services.vmos_profile_phone.asyncio.sleep", AsyncMock())
    monkeypatch.setattr(phone, "_native_nodes", AsyncMock(side_effect=sequence))
    tap = AsyncMock();monkeypatch.setattr(phone, "_native_tap", tap)
    with pytest.raises(TikTokUsernameUnavailable) as error:
        await phone._change_native_text("Имя пользователя", "new_handle")
    assert error.value.save_submitted is after_save
    assert tap.await_count == (3 if after_save else 2)
    client.phone_input_text.assert_awaited_once_with("PAD", "new_handle")


@pytest.mark.asyncio
async def test_navigation_uses_exact_accessibility_label() -> None:
    class FakePhone:
        async def phone_command(self, _pad, script):
            assert 'content-desc="Profile"' in script
            return node(description="Profile")

    result = await ProfilePhone(FakePhone(), "PAD-1").nodes("Profile")
    assert len(result) == 1
    assert result[0].description == "Profile"


@pytest.mark.asyncio
async def test_avatar_refuses_to_save_when_story_checkbox_stays_checked(monkeypatch) -> None:
    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr("app.services.vmos_profile_phone.asyncio.sleep", no_sleep)

    class FakeVMOS:
        def __init__(self):
            self.taps = []

        async def phone_command(self, _pad, _script):
            return "Row: 0 _id=10, _display_name=avatar-" + "a" * 32 + ".png"

        async def phone_tap(self, _pad, x, y):
            self.taps.append((x, y))

    vmos = FakeVMOS()
    phone = ProfilePhone(vmos, "PAD")

    async def open_editor(_handle):
        return None

    async def nodes(needle):
        values = {
            "Изменить фото": [Node("Изменить фото", "", "android.widget.TextView", False, True,
                                   (337, 648, 742, 702))],
            "Все файлы": [Node("Все файлы", "", "android.widget.TextView", False, True,
                               (200, 100, 700, 200))] if (540, 1980) in vmos.taps and (176, 428) not in vmos.taps else [],
            "OK": [Node("OK", "", "android.widget.Button", True, True,
                        (950, 2200, 1050, 2380))],
            "Обрезать": [Node("Обрезать", "", "android.widget.TextView", False, True,
                             (300, 100, 700, 200))],
            "android.widget.CheckBox": [Node("", "", "android.widget.CheckBox", True, True,
                                             (48, 2044, 120, 2116), checked=True)],
            "Сохранить": [Node("Сохранить", "", "android.widget.Button", True, True,
                             (552, 2245, 1032, 2377))],
        }
        return values.get(needle, [])

    monkeypatch.setattr(phone, "open_editor", open_editor)
    monkeypatch.setattr(phone, "nodes", nodes)
    with pytest.raises(VMOSCloudError, match="публикацию фото в историю"):
        await phone.change_avatar(expected_handle="test", filename="avatar-" + "a" * 32 + ".png")
    assert (792, 2311) not in vmos.taps  # Save must never be pressed.


@pytest.mark.asyncio
async def test_avatar_accepts_return_to_verified_profile_after_save(monkeypatch) -> None:
    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr("app.services.vmos_profile_phone.asyncio.sleep", no_sleep)

    class FakeVMOS:
        def __init__(self):
            self.screen = "editor"
            self.checked = True
            self.taps = []

        async def phone_command(self, _pad, _script):
            return "Row: 0 _id=10, _display_name=avatar-" + "a" * 32 + ".png"

        async def phone_tap(self, _pad, x, y):
            self.taps.append((x, y))
            if (x, y) == (540, 1980):
                self.screen = "gallery"
            elif (x, y) == (176, 428):
                self.screen = "preview"
            elif (x, y) == (985, 168):
                self.screen = "selected"
            elif (x, y) == (1000, 2290):
                self.screen = "crop"
            elif (x, y) == (84, 2080):
                self.checked = False
            elif (x, y) == (792, 2311):
                self.screen = "profile"

    vmos = FakeVMOS()
    phone = ProfilePhone(vmos, "PAD")

    async def open_editor(_handle):
        return None

    async def nodes(needle):
        if needle == "Изменить фото" and vmos.screen == "editor":
            return [Node("Изменить фото", "", "android.widget.TextView", False, True,
                         (337, 648, 742, 702))]
        if needle == "Все файлы" and vmos.screen == "gallery":
            return [Node("Все файлы", "", "android.widget.TextView", False, True,
                         (200, 100, 700, 200))]
        if needle == "OK" and vmos.screen == "selected":
            return [Node("OK", "", "android.widget.Button", True, True,
                         (950, 2200, 1050, 2380))]
        if needle == "Обрезать" and vmos.screen == "crop":
            return [Node("Обрезать", "", "android.widget.TextView", False, True,
                         (300, 100, 700, 200))]
        if needle == "android.widget.CheckBox" and vmos.screen == "crop":
            return [Node("", "", "android.widget.CheckBox", True, True,
                         (48, 2044, 120, 2116), checked=vmos.checked)]
        if needle == "Сохранить" and vmos.screen == "crop" and not vmos.checked:
            return [Node("Сохранить", "", "android.widget.Button", True, True,
                         (552, 2245, 1032, 2377))]
        if needle == "@target" and vmos.screen == "profile":
            return [Node("@target", "", "android.widget.Button", True, True,
                         (378, 564, 701, 621))]
        return []

    monkeypatch.setattr(phone, "open_editor", open_editor)
    monkeypatch.setattr(phone, "nodes", nodes)
    await phone.change_avatar(expected_handle="target", filename="avatar-" + "a" * 32 + ".png")
    assert vmos.checked is False
    assert vmos.screen == "profile"
    assert (792, 2311) in vmos.taps
