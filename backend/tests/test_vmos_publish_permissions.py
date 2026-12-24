from types import SimpleNamespace
from unittest.mock import AsyncMock
from io import BytesIO
from PIL import Image,ImageDraw

import pytest

from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_phone_tiktok import TikTokPhone
from app.services.vmos_screen import PhoneScreen, ScreenLine


def view(question, button="ПРИ ИСПОЛЬЗОВАНИИ ПРИЛОЖЕНИЯ"):
    return PhoneScreen((ScreenLine(question, 100, 1000, 1000, 1200),
                        ScreenLine(button, 100, 1400, 1000, 1500)))


@pytest.mark.asyncio
async def test_permission_flow_handles_camera_then_microphone(monkeypatch):
    command = AsyncMock(return_value="mCurrentFocus=Window{x u16 com.android.permissioncontroller/GrantPermissionsActivity}")
    phone = TikTokPhone(SimpleNamespace(screenshot=AsyncMock(), phone_command=command),
                        "PAD", "account", android_user_id=16)
    camera = view("Разрешить приложению\nTikTok снимать фото и\nвидео?")
    mic = view("Разрешить приложению TikTok записывать аудио?")
    clear = PhoneScreen(())
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen",
                        AsyncMock(side_effect=[camera, mic, clear]))
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_tap", tap)
    assert await phone._allow_publish_permissions() is clear
    assert tap.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("question", [
    "TikTok toestaan om fotos te maken en video's op te nemen?",
    "TikTok toestaan om foto's te maken en video's op te nemen?",
    "TikTok toestaan om audio op te nemen?",
])
@pytest.mark.parametrize("foreground_user", [17, 16])
async def test_dutch_permission_uses_activity_focus_when_window_is_empty(
    monkeypatch, question, foreground_user,
):
    async def command(_pad, value):
        if value.startswith("dumpsys window"):
            return ""
        assert value.startswith("dumpsys activity activities")
        return (f"topResumedActivity=ActivityRecord{{x u{foreground_user} "
                "com.android.permissioncontroller/.permission.ui.GrantPermissionsActivity}")
    phone = TikTokPhone(SimpleNamespace(screenshot=AsyncMock(), phone_command=command),
                        "PAD", "account", android_user_id=17)
    current = view(question, "TIJDENS GEBRUIK VAN DE APP")
    clear = PhoneScreen(())
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen", AsyncMock(return_value=clear))
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_tap", tap)
    if foreground_user == 17:
        assert await phone._allow_publish_permissions(current) is clear
        tap.assert_awaited_once_with(550, 1450, pause=1)
    else:
        with pytest.raises(VMOSCloudError, match="нужной копии"):
            await phone._allow_publish_permissions(current)
        tap.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("foreground_user", [17, 16])
async def test_startup_permission_recovery_still_requires_bound_app_and_identity(
    monkeypatch, foreground_user,
):
    phone = TikTokPhone(SimpleNamespace(screenshot=AsyncMock()), "PAD", "account",
                        android_user_id=17, package_name="com.ss.android.ugc.trill")
    opened = AsyncMock(side_effect=VMOSCloudError("app did not resume"))
    monkeypatch.setattr("app.services.vmos_phone_tiktok.open_profile", opened)
    permission = AsyncMock()
    monkeypatch.setattr(phone, "_allow_publish_permissions", permission)
    focused = AsyncMock(return_value=foreground_user)
    monkeypatch.setattr("app.services.vmos_android_profiles.foreground_profile", focused)
    monkeypatch.setattr(phone.profile, "dismiss_known_prompt", AsyncMock())
    identity = AsyncMock(return_value=True)
    monkeypatch.setattr(phone, "_verify_visible_profile", identity)
    if foreground_user == 17:
        assert await phone.verify_account()
        identity.assert_awaited_once_with(allow_switch=False)
    else:
        with pytest.raises(VMOSCloudError, match="app did not resume"):
            await phone.verify_account()
        identity.assert_not_awaited()
    permission.assert_awaited_once()
    focused.assert_awaited_once_with(phone.vmos, "PAD", "com.ss.android.ugc.trill")


@pytest.mark.asyncio
async def test_permission_flow_grants_media_access_only_on_system_prompt(monkeypatch):
    command = AsyncMock(return_value="mCurrentFocus=Window{x u16 com.google.android.permissioncontroller/GrantPermissionsActivity}")
    phone = TikTokPhone(SimpleNamespace(screenshot=AsyncMock(), phone_command=command),
                        "PAD", "account", android_user_id=16)
    media = view("Разрешить TikTok доступ к фото и видео?", "РАЗРЕШИТЬ КО ВСЕМ")
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen",
                        AsyncMock(return_value=PhoneScreen(())))
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_tap", tap)
    await phone._allow_publish_permissions(media)
    tap.assert_awaited_once()


@pytest.mark.asyncio
async def test_permission_flow_refuses_other_android_user(monkeypatch):
    command = AsyncMock(return_value="mCurrentFocus=Window{x u15 com.android.permissioncontroller/GrantPermissionsActivity}")
    phone = TikTokPhone(SimpleNamespace(screenshot=AsyncMock(), phone_command=command),
                        "PAD", "account", android_user_id=16)
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_tap", tap)
    with pytest.raises(VMOSCloudError, match="нужной копии"):
        await phone._allow_publish_permissions(view("TikTok снимать фото и видео?"))
    tap.assert_not_awaited()


@pytest.mark.asyncio
async def test_permission_flow_does_not_touch_security_or_other_app_prompt(monkeypatch):
    command = AsyncMock()
    phone = TikTokPhone(SimpleNamespace(screenshot=AsyncMock(), phone_command=command),
                        "PAD", "account", android_user_id=16)
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_tap", tap)
    for current in (view("TikTok security challenge"), view("OtherApp снимать фото и видео?")):
        assert await phone._allow_publish_permissions(current) is current
    tap.assert_not_awaited()
    command.assert_not_awaited()


@pytest.mark.asyncio
async def test_unknown_camera_screen_never_uses_unverified_gallery_coordinate(monkeypatch):
    phone = TikTokPhone(SimpleNamespace(screenshot=AsyncMock()), "PAD", "account")
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen",
                        AsyncMock(return_value=view("TikTok security challenge")))
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_tap", tap)
    with pytest.raises(VMOSCloudError, match="распознанную камеру"):
        await phone._open_gallery_from_camera()
    tap.assert_not_awaited()


@pytest.mark.asyncio
async def test_wrapped_android_allow_label_uses_exact_system_button(monkeypatch):
    command = AsyncMock(return_value="mCurrentFocus=Window{x u14 com.android.permissioncontroller/GrantPermissionsActivity}")
    phone = TikTokPhone(SimpleNamespace(screenshot=AsyncMock(), phone_command=command),
                        "PAD", "account", android_user_id=14)
    current = PhoneScreen((ScreenLine("TikTok снимать фото и видео?", 100, 800, 1000, 1000),
                           ScreenLine("ПРИ ИСПОЛЬЗОВАНИИ", 200, 1200, 900, 1260),
                           ScreenLine("ПРИЛОЖЕНИЯ", 200, 1260, 900, 1320)))
    button = {"class": "android.widget.Button", "enabled": "true",
              "resource-id": "com.android.permissioncontroller:id/permission_allow_foreground_only_button",
              "bounds": "[150,1200][930,1380]"}
    native = AsyncMock(return_value=[button])
    monkeypatch.setattr("app.services.vmos_native_identity.read_native_profile_nodes", native)
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen", AsyncMock(return_value=view("Profile")))
    tap = AsyncMock()
    monkeypatch.setattr(phone.profile, "_native_tap", tap)
    await phone._allow_publish_permissions(current)
    native.assert_awaited_once_with(phone.vmos, "PAD", "com.android.permissioncontroller")
    tap.assert_awaited_once_with(button)


@pytest.mark.asyncio
async def test_camera_gallery_follows_visible_navigation_height(monkeypatch):
    phone = TikTokPhone(SimpleNamespace(screenshot=AsyncMock()), "PAD", "account")
    camera = PhoneScreen((ScreenLine("ФОТО", 450, 1650, 620, 1700),
                          ScreenLine("KAMEPA", 430, 2170, 650, 2220)))
    gallery = SimpleNamespace(find=lambda *a, **kw: True,
                              gallery_video_tab_selected=lambda: True)
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen",
                        AsyncMock(side_effect=[camera, gallery]))
    monkeypatch.setattr(phone, "_allow_publish_permissions", AsyncMock(side_effect=lambda v: v))
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_tap", tap)
    await phone._open_gallery_from_camera()
    tap.assert_awaited_once_with(90, 2183)


@pytest.mark.parametrize("video_label", ["Видео", "Bugeo"])
def test_video_filter_detects_four_tab_gallery_without_selecting_photos(video_label):
    image = Image.new("RGB", (1080, 2400), "white")
    draw = ImageDraw.Draw(image)
    label = ScreenLine(video_label, 320, 250, 450, 295)

    def current():
        raw = BytesIO()
        image.save(raw, format="PNG")
        return PhoneScreen((label,), raw.getvalue())

    draw.rectangle((46, 332, 258, 337), fill="black")
    assert not current().gallery_video_tab_selected()
    draw.rectangle((46, 332, 258, 337), fill="white")
    draw.rectangle((290, 332, 480, 337), fill="black")
    assert current().gallery_video_tab_selected()


def test_gallery_tab_uses_video_word_in_grouped_ocr_row():
    image = Image.new("RGB", (1080, 2400), "white")
    ImageDraw.Draw(image).rectangle((290, 332, 480, 337), fill="black")
    raw = BytesIO();image.save(raw, format="PNG")
    video = ScreenLine("Видео", 320, 250, 450, 295)
    gallery = PhoneScreen((ScreenLine("Все Видео Фото Шаблоны", 40, 250, 1030, 295),),
                          raw.getvalue(), (ScreenLine("Все", 40, 250, 150, 295), video,
                                           ScreenLine("Фото", 600, 250, 720, 295)))
    assert gallery.gallery_video_tab() is video
    assert gallery.gallery_video_tab_selected()


@pytest.mark.asyncio
async def test_gallery_missing_ocr_video_uses_native_tab_and_checks_selection(monkeypatch):
    gallery = PhoneScreen((ScreenLine("Недавнее", 360, 100, 690, 180),
                           ScreenLine("Все", 40, 250, 150, 295)))
    node = {"text": "Видео", "enabled": "true", "selected": "false",
            "class": "android.widget.TextView", "bounds": "[290,240][480,330]"}
    phone = TikTokPhone(SimpleNamespace(screenshot=AsyncMock(), phone_command=AsyncMock()), "PAD", "account")
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen", AsyncMock(return_value=gallery))
    monkeypatch.setattr(phone, "_allow_publish_permissions", AsyncMock(side_effect=lambda value: value))
    monkeypatch.setattr("app.services.vmos_native_identity.read_native_profile_nodes",
                        AsyncMock(side_effect=[[node], [{**node, "selected": "true"}]]))
    monkeypatch.setattr("app.services.vmos_phone_tiktok.asyncio.sleep", AsyncMock())
    native_tap = AsyncMock();phone.profile._native_tap = native_tap;phone._tap = AsyncMock()
    await phone._open_gallery_from_camera()
    native_tap.assert_awaited_once_with(node)
    phone._tap.assert_not_awaited()


@pytest.mark.asyncio
async def test_native_video_tab_container_is_not_ambiguous_with_its_child(monkeypatch):
    parent = {"class": "android.widget.FrameLayout", "content-desc": "Видео",
              "bounds": "[355,203][707,330]", "selected": "true"}
    child = {"class": "android.widget.TextView", "text": "Видео",
             "bounds": "[383,203][679,330]", "selected": "true"}
    phone = TikTokPhone(SimpleNamespace(phone_command=AsyncMock()), "PAD", "account")
    monkeypatch.setattr("app.services.vmos_native_identity.read_native_profile_nodes",
                        AsyncMock(return_value=[parent, child]))
    assert await phone._native_gallery_video_control() is parent


@pytest.mark.asyncio
@pytest.mark.parametrize("nodes", [[], [{"text": "Фото", "selected": "true"}],
    [{"text": "Видео", "enabled": "false", "bounds": "[290,240][480,330]"}],
    [{"text": "Видео", "enabled": "true", "bounds": "[290,240][480,330]"}]*2])
async def test_gallery_missing_or_ambiguous_native_video_never_guesses(nodes, monkeypatch):
    gallery = PhoneScreen((ScreenLine("Недавнее", 360, 100, 690, 180),
                           ScreenLine("Все", 40, 250, 150, 295)))
    phone = TikTokPhone(SimpleNamespace(screenshot=AsyncMock(), phone_command=AsyncMock()), "PAD", "account")
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen", AsyncMock(return_value=gallery))
    monkeypatch.setattr(phone, "_allow_publish_permissions", AsyncMock(side_effect=lambda value: value))
    native = AsyncMock(return_value=nodes)
    monkeypatch.setattr("app.services.vmos_native_identity.read_native_profile_nodes", native)
    monkeypatch.setattr("app.services.vmos_phone_tiktok.asyncio.sleep", AsyncMock())
    phone.profile._native_tap = AsyncMock();phone._tap = AsyncMock()
    with pytest.raises(VMOSCloudError, match="галерею видео"):
        await phone._open_gallery_from_camera()
    assert native.await_count == 5
    phone.profile._native_tap.assert_not_awaited();phone._tap.assert_not_awaited()


@pytest.mark.asyncio
async def test_known_camera_uses_exact_native_close_control(monkeypatch):
    phone = TikTokPhone(SimpleNamespace(phone_command=AsyncMock()), "PAD", "account")
    close = {"clickable": "true", "enabled": "true", "bounds": "[34,165][158,289]"}
    monkeypatch.setattr("app.services.vmos_native_identity.read_native_profile_nodes",
                        AsyncMock(return_value=[close]))
    tap = AsyncMock()
    monkeypatch.setattr(phone.profile, "_native_tap", tap)
    await phone._close_camera()
    tap.assert_awaited_once_with(close)


@pytest.mark.asyncio
async def test_ambiguous_native_camera_close_never_taps(monkeypatch):
    phone = TikTokPhone(SimpleNamespace(phone_command=AsyncMock()), "PAD", "account")
    close = {"clickable": "true", "enabled": "true", "bounds": "[34,165][158,289]"}
    monkeypatch.setattr("app.services.vmos_native_identity.read_native_profile_nodes",
                        AsyncMock(return_value=[close, close]))
    tap = AsyncMock()
    monkeypatch.setattr(phone.profile, "_native_tap", tap)
    with pytest.raises(VMOSCloudError, match="однозначную"):
        await phone._close_camera()
    tap.assert_not_awaited()
