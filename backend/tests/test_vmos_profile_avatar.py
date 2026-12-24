import io
import hashlib
from unittest.mock import AsyncMock

import pytest
from PIL import Image, ImageDraw, ImageEnhance

from app.services.vmos_avatar_media import AvatarError, prepare_avatar
from app.services.vmos_avatar_match import gallery_match, editor_avatar_matches
from app.services.vmos_profile_avatar import next_action, save_crop, allow_gallery
from app.services.vmos_screen import PhoneScreen, ScreenLine


def picture():
    image = Image.new("RGB", (256, 256), "#152030")
    draw = ImageDraw.Draw(image)
    draw.rectangle((30, 45, 62, 200), fill="white")
    draw.polygon(((90, 45), (120, 45), (155, 145), (190, 45), (225, 45), (170, 200), (140, 200)), fill="#bcff25")
    return image


def png(image):
    data = io.BytesIO()
    image.save(data, format="PNG")
    return data.getvalue()


@pytest.mark.parametrize("columns,ratio", [(4, 1), (4, 2400 / 2340), (3, 1)])
def test_gallery_finds_selected_image_without_database_order(columns, ratio):
    image = picture()
    screenshot = Image.new("RGB", (1080, 2400), "white")
    width, stride = (270, 270) if columns == 4 else (352, 364)
    left, top, height = stride, 209, round(width * ratio)
    screenshot.paste(image.resize((width, height)), (left, top))
    match = gallery_match(png(screenshot), png(image))
    assert abs(match.center[0] - (left + width // 2)) < 10
    assert abs(match.center[1] - (top + height // 2)) < 15


def test_gallery_refuses_missing_or_ambiguous_image():
    screenshot = Image.new("RGB", (1080, 2400), "white")
    with pytest.raises(AvatarError, match="однозначно"):
        gallery_match(png(screenshot), png(picture()))
    for x in (0, 270):
        screenshot.paste(picture().resize((270, 270)), (x, 208))
    with pytest.raises(AvatarError, match="однозначно"):
        gallery_match(png(screenshot), png(picture()))


@pytest.mark.parametrize("duplicate", [False, True])
def test_gallery_inset_thumbnail_keeps_strict_identity_and_ambiguity_checks(duplicate):
    image = picture()
    screenshot = Image.new("RGB", (1080, 2400), "white")
    screenshot.paste(image.resize((266, 274)), (6, 214))
    if duplicate:
        screenshot.paste(image.resize((266, 274)), (276, 214))
        with pytest.raises(AvatarError):
            gallery_match(png(screenshot), png(image))
    else:
        match = gallery_match(png(screenshot), png(image))
        assert match.score < 18
        assert abs(match.center[0] - 139) < 12
        assert abs(match.center[1] - 351) < 12


def test_saved_avatar_match_ignores_camera_overlay_and_dimming():
    screenshot = Image.new("RGB", (1080, 2400), "white")
    image = ImageEnhance.Brightness(picture()).enhance(.6).resize((320, 328))
    screenshot.paste(image, (380, 246))
    ImageDraw.Draw(screenshot).rectangle((485, 357, 595, 463), fill="white")
    assert editor_avatar_matches(png(screenshot), png(picture()), (540, 410))
    assert not editor_avatar_matches(png(Image.new("RGB", (1080, 2400), "white")), png(picture()), (540, 410))


@pytest.mark.asyncio
async def test_transfer_reuses_verified_file_in_correct_clone(monkeypatch):
    image = png(picture())
    digest = hashlib.sha256(image).hexdigest()
    class Client:
        push_image_url = AsyncMock()
        async def phone_command(self, pad, command):
            if command.startswith("dumpsys"): return "topResumedActivity=ActivityRecord{ u15 com.example.tiktok/.Main}"
            if command.startswith("if test"): return digest + " file"
            assert "content call --user 15" in command and "/storage/emulated/15/DCIM/" in command
            return "Result: Bundle[{android.intent.extra.STREAM=Supplier{VAL_PARCELABLE}}]"
    client = Client()
    await prepare_avatar(client, "PAD", "https://example/transfer", "avatar-" + "a" * 32 + ".png", image, 15, package_name="com.example.tiktok")
    client.push_image_url.assert_not_awaited()


@pytest.mark.asyncio
async def test_transfer_copies_to_bound_user_and_rejects_wrong_user():
    image = png(picture()); digest = hashlib.sha256(image).hexdigest()
    class Client:
        push_image_url = AsyncMock()
        commands = []
        async def phone_command(self, pad, command):
            self.commands.append(command)
            if command.startswith("dumpsys"): return "topResumedActivity=ActivityRecord{ u15 com.example.tiktok/.Main}"
            if command.startswith("if test"):
                return "" if "/media/15/" in command else digest + " file"
            if command.startswith("mkdir"):
                assert "cp -p /data/media/0/" in command and "/data/media/15/" in command
                return digest + " file"
            return "Result: Bundle[{android.intent.extra.STREAM=value}]"
    client = Client()
    await prepare_avatar(client, "PAD", "https://example/transfer", "avatar-" + "b" * 32 + ".png", image, 15, package_name="com.example.tiktok")
    assert any(x.startswith("mkdir") for x in client.commands)
    client.commands = []
    with pytest.raises(AvatarError, match="другая копия"):
        await prepare_avatar(client, "PAD", "https://example/transfer", "avatar-" + "b" * 32 + ".png", image, 16, package_name="com.example.tiktok")
    assert len(client.commands) == 1


@pytest.mark.asyncio
async def test_crop_never_saves_while_story_checkbox_remains_enabled():
    checkbox = {"class": "android.widget.CheckBox", "enabled": "true", "checked": "true", "bounds": "[45,1985][113,2053]"}
    button = {"class": "android.widget.Button", "enabled": "true", "text": "Сохранить и опубликовать", "bounds": "[551,2148][1035,2284]"}
    phone = type("Phone", (), {"_native_nodes": AsyncMock(return_value=[checkbox, button]), "_native_tap": AsyncMock()})()
    submitted = AsyncMock()
    with pytest.raises(AvatarError, match="отключить"):
        await save_crop(phone, submitted)
    assert phone._native_tap.await_count == 1
    submitted.assert_not_awaited()


@pytest.mark.asyncio
async def test_crop_confirms_story_disabled_and_submits_save_once():
    checkbox = {"class": "android.widget.CheckBox", "enabled": "true", "checked": "false"}
    save = {"class": "android.widget.Button", "enabled": "true", "text": "Сохранить", "bounds": "[551,2148][1035,2284]"}
    phone = type("Phone", (), {"_native_nodes": AsyncMock(return_value=[checkbox, save]), "_native_tap": AsyncMock()})()
    submitted = AsyncMock()
    await save_crop(phone, submitted)
    submitted.assert_awaited_once()
    phone._native_tap.assert_awaited_once_with(save)


def test_overlapping_next_buttons_use_shared_visible_area():
    def button(box):
        return {"text": "Далее", "class": "android.widget.Button", "enabled": "true", "bounds": box}
    assert next_action([button("[798,2216][1046,2317]"), button("[821,2216][1046,2317]")])["bounds"] == "[821,2216][1046,2317]"
    with pytest.raises(AvatarError):
        next_action([button("[10,2216][100,2317]"), button("[821,2216][1046,2317]")])


@pytest.mark.asyncio
async def test_gallery_permission_requires_system_dialog_for_tiktok():
    request = PhoneScreen((ScreenLine("TikTok фото и видео", 100, 900, 1000, 1000),
                           ScreenLine("РАЗРЕШИТЬ КО ВСЕМ", 100, 1500, 900, 1600)))
    phone = type("Phone", (), {"vmos": type("Client", (), {"phone_command": AsyncMock(return_value="u15 com.android.permissioncontroller/.GrantPermissionsActivity")})(),
                              "pad_code": "PAD", "_screen_tap": AsyncMock(), "_screen": AsyncMock(return_value=PhoneScreen(()))})()
    await allow_gallery(phone, request)
    phone._screen_tap.assert_awaited_once()
    phone.vmos.phone_command.return_value = "u15 com.other.app/.Main"
    with pytest.raises(AvatarError):
        await allow_gallery(phone, request)
