from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.vmos_phone_tiktok import TikTokPhone
from app.services.vmos_cloud import VMOSCloudError


def nodes(handle="wanted"):
    return [{"text": "Редактировать профиль", "enabled": "true"},
            {"text": "@" + handle, "bounds": "[45,359][255,401]", "enabled": "true"},
            {"class": "android.widget.Button", "content-desc": "Создать", "clickable": "true",
             "enabled": "true", "bounds": "[432,2202][648,2340]"}]


@pytest.mark.asyncio
async def test_create_uses_native_button_instead_of_old_scaled_coordinate(monkeypatch):
    phone = TikTokPhone(SimpleNamespace(screenshot=AsyncMock()), "PAD", "wanted", android_user_id=14)
    monkeypatch.setattr(phone, "_foreground", AsyncMock())
    monkeypatch.setattr("app.services.vmos_native_identity.read_native_profile_nodes", AsyncMock(return_value=nodes()))
    monkeypatch.setattr("app.services.vmos_phone_tiktok.asyncio.sleep", AsyncMock())
    tap = AsyncMock()
    monkeypatch.setattr(phone.profile, "_native_tap", tap)
    await phone._open_create_camera()
    assert tap.await_args.args[0]["bounds"] == "[432,2202][648,2340]"


@pytest.mark.asyncio
async def test_create_refuses_another_owner(monkeypatch):
    phone = TikTokPhone(SimpleNamespace(screenshot=AsyncMock()), "PAD", "wanted")
    monkeypatch.setattr(phone, "_foreground", AsyncMock())
    monkeypatch.setattr("app.services.vmos_native_identity.read_native_profile_nodes", AsyncMock(return_value=nodes("other")))
    tap = AsyncMock()
    monkeypatch.setattr(phone.profile, "_native_tap", tap)
    with pytest.raises(VMOSCloudError, match="нужный профиль"):
        await phone._open_create_camera()
    tap.assert_not_awaited()


@pytest.mark.asyncio
async def test_empty_profile_uses_direct_upload_instead_of_camera(monkeypatch):
    phone = TikTokPhone(SimpleNamespace(screenshot=AsyncMock()), "PAD", "wanted")
    monkeypatch.setattr(phone, "_foreground", AsyncMock())
    upload = {"text": "Загрузить", "enabled": "true", "bounds": "[405,1335][675,1459]"}
    monkeypatch.setattr("app.services.vmos_native_identity.read_native_profile_nodes", AsyncMock(return_value=nodes() + [upload]))
    monkeypatch.setattr("app.services.vmos_phone_tiktok.asyncio.sleep", AsyncMock())
    tap = AsyncMock()
    monkeypatch.setattr(phone.profile, "_native_tap", tap)
    await phone._open_create_camera()
    assert tap.await_args.args[0] is upload


@pytest.mark.asyncio
async def test_direct_upload_gallery_does_not_require_camera_screen(monkeypatch):
    from app.services.vmos_screen import PhoneScreen, ScreenLine
    phone = TikTokPhone(SimpleNamespace(screenshot=AsyncMock()), "PAD", "wanted")
    gallery = PhoneScreen((ScreenLine("Недавнее", 300, 100, 600, 160),))
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen", AsyncMock(return_value=gallery))
    monkeypatch.setattr(phone, "_allow_publish_permissions", AsyncMock(return_value=gallery))
    monkeypatch.setattr(PhoneScreen, "gallery_video_tab_selected", lambda self: True)
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_tap", tap)
    await phone._open_gallery_from_camera()
    tap.assert_not_awaited()


@pytest.mark.parametrize('header', ['Все', 'Bce'])
@pytest.mark.parametrize('activity', ['shortvideo.mvtemplate.choosemedia.MvChoosePhotoActivity', 'adaptation.saa.SAAActivity'])
async def test_all_album_picker_selects_video_on_exact_bound_copy(monkeypatch, header, activity):
    from app.services.vmos_screen import PhoneScreen, ScreenLine
    focus = ('topResumedActivity=ActivityRecord{123 u15 com.ss.android.ugc.trill/'
             'com.ss.android.ugc.aweme.'+activity+' t15}')
    vmos = SimpleNamespace(screenshot=AsyncMock(), phone_command=AsyncMock(return_value=focus))
    phone = TikTokPhone(vmos, 'PAD', 'wanted', android_user_id=15, package_name='com.ss.android.ugc.trill')
    gallery = PhoneScreen((ScreenLine(header, 470, 90, 630, 150),
                           ScreenLine(header, 130, 220, 230, 275),
                           ScreenLine('Видео', 470, 220, 610, 275),
                           ScreenLine('Фото', 840, 220, 960, 275)))
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen', AsyncMock(return_value=gallery))
    phone._allow_publish_permissions = AsyncMock(side_effect=lambda frame: frame)
    phone._native_gallery_video_control = AsyncMock(return_value=None)
    selected = iter([False, True])
    monkeypatch.setattr(PhoneScreen, 'gallery_video_tab_selected', lambda _: next(selected))
    phone._tap = AsyncMock()
    monkeypatch.setattr('app.services.vmos_phone_tiktok.asyncio.sleep', AsyncMock())
    await phone._open_gallery_from_camera()
    phone._tap.assert_awaited_once_with(540, 247)
    phone._native_gallery_video_control.assert_not_awaited()


@pytest.mark.parametrize('user,package,activity,photo', [
    (14, 'com.ss.android.ugc.trill', 'MvChoosePhotoActivity', True),
    (15, 'com.other.app', 'MvChoosePhotoActivity', True),
    (15, 'com.ss.android.ugc.trill', 'UnknownActivity', True),
    (15, 'com.ss.android.ugc.trill', 'MvChoosePhotoActivity', False),
])
async def test_all_album_picker_rejects_foreign_or_partial_screen(monkeypatch, user, package, activity, photo):
    from app.services.vmos_screen import PhoneScreen, ScreenLine
    focus = (f'topResumedActivity=ActivityRecord{{123 u{user} {package}/'
             f'com.ss.android.ugc.aweme.shortvideo.mvtemplate.choosemedia.{activity} t15}}')
    vmos = SimpleNamespace(screenshot=AsyncMock(), phone_command=AsyncMock(return_value=focus))
    phone = TikTokPhone(vmos, 'PAD', 'wanted', android_user_id=15, package_name='com.ss.android.ugc.trill')
    lines = [ScreenLine('Все', 470, 90, 630, 150), ScreenLine('Все', 130, 220, 230, 275),
             ScreenLine('Видео', 470, 220, 610, 275)]
    if photo: lines.append(ScreenLine('Фото', 840, 220, 960, 275))
    gallery = PhoneScreen(tuple(lines))
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen', AsyncMock(return_value=gallery))
    phone._allow_publish_permissions = AsyncMock(side_effect=lambda frame: frame)
    phone._native_camera_nodes = AsyncMock(return_value=None)
    phone._tap = AsyncMock()
    with pytest.raises(VMOSCloudError):
        await phone._open_gallery_from_camera()
    phone._tap.assert_not_awaited()


def white_camera():
    from io import BytesIO
    from PIL import Image, ImageDraw
    from app.services.vmos_screen import PhoneScreen, ScreenLine
    image = Image.new("RGB", (1080, 2400), "white")
    ImageDraw.Draw(image).ellipse((430, 1825, 650, 2045), fill=(255, 20, 90))
    encoded = BytesIO()
    image.save(encoded, format="PNG")
    return PhoneScreen((ScreenLine("КАМЕРА", 410, 2230, 670, 2310),), encoded.getvalue())


def test_white_camera_is_detected_when_photo_mode_text_is_unreadable():
    from app.services.vmos_phone_tiktok import _is_camera_screen
    from app.services.vmos_screen import PhoneScreen
    assert _is_camera_screen(white_camera())
    assert not _is_camera_screen(PhoneScreen((), white_camera().image))


@pytest.mark.parametrize("missing", [None, "ПУБЛИКАЦИЯ", "ШАБЛОНЫ", "Добавить муз..."])
def test_publication_templates_camera_requires_all_visual_anchors(missing):
    from app.services.vmos_phone_tiktok import _is_camera_screen
    from app.services.vmos_screen import PhoneScreen, ScreenLine
    labels = [("Добавить муз...", 180), ("ПУБЛИКАЦИЯ", 2290), ("ШАБЛОНЫ", 2290)]
    current = PhoneScreen(tuple(ScreenLine(label, 100, y, 600, y + 40)
                                for label, y in labels if label != missing), white_camera().image)
    assert _is_camera_screen(current) is (missing is None)


@pytest.mark.asyncio
async def test_profile_check_exits_publication_templates_camera_using_native_close(monkeypatch):
    from app.services.vmos_screen import PhoneScreen, ScreenLine
    phone = TikTokPhone(SimpleNamespace(screenshot=AsyncMock(), phone_command=AsyncMock()),
                        "PAD", "wanted", android_user_id=17)
    camera = PhoneScreen((ScreenLine("Добавить муз...", 200, 160, 750, 220),
                          ScreenLine("ПУБЛИКАЦИЯ", 200, 2240, 600, 2320),
                          ScreenLine("ШАБЛОНЫ", 700, 2240, 1000, 2320)), white_camera().image)
    owner = PhoneScreen((ScreenLine("@wanted", 100, 340, 600, 400),
                         ScreenLine("Поделиться профилем", 200, 800, 900, 860)))
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen", AsyncMock(side_effect=[camera, owner]))
    close = {"clickable": "true", "enabled": "true", "bounds": "[34,137][158,261]"}
    monkeypatch.setattr("app.services.vmos_native_identity.read_native_profile_nodes", AsyncMock(return_value=[close]))
    native_tap = AsyncMock()
    monkeypatch.setattr(phone.profile, "_native_tap", native_tap)
    monkeypatch.setattr(phone.profile, "_pencil_matches", AsyncMock(return_value=False))
    assert await phone._verify_visible_profile(allow_switch=False) is False
    native_tap.assert_awaited_once_with(close)


@pytest.mark.asyncio
async def test_white_camera_opens_native_gallery_beside_record_button(monkeypatch):
    from app.services.vmos_screen import PhoneScreen, ScreenLine
    phone = TikTokPhone(SimpleNamespace(screenshot=AsyncMock(), phone_command=AsyncMock()), "PAD", "wanted")
    gallery = PhoneScreen((ScreenLine("Недавнее", 300, 100, 600, 160),))
    button = {"class": "android.widget.FrameLayout", "clickable": "true", "bounds": "[767,1777][992,2002]"}
    nodes = [{"class": "android.widget.Button", "clickable": "true", "bounds": "[371,1721][709,2059]"}, button]
    monkeypatch.setattr("app.services.vmos_native_identity.read_native_profile_nodes", AsyncMock(return_value=nodes))
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen", AsyncMock(side_effect=[white_camera(), gallery]))
    monkeypatch.setattr(phone, "_allow_publish_permissions", AsyncMock(side_effect=lambda v: v))
    monkeypatch.setattr(PhoneScreen, "gallery_video_tab_selected", lambda self: True)
    monkeypatch.setattr(phone.profile, "_native_tap", AsyncMock())
    monkeypatch.setattr(phone, "_tap", AsyncMock())
    await phone._open_gallery_from_camera()
    phone.profile._native_tap.assert_awaited_once_with(button)
    phone._tap.assert_not_awaited()


@pytest.mark.asyncio
async def test_native_camera_can_be_closed_when_ocr_loses_all_labels(monkeypatch):
    from app.services.vmos_screen import PhoneScreen
    phone = TikTokPhone(SimpleNamespace(screenshot=AsyncMock(), phone_command=AsyncMock()), "PAD", "wanted")
    close = {"class": "android.widget.ImageView", "clickable": "true", "bounds": "[34,137][158,261]"}
    camera = [{"text": "ФОТО"}, {"text": "КАМЕРА"}, close,
              {"class": "android.widget.Button", "clickable": "true", "bounds": "[371,1721][709,2059]"}]
    monkeypatch.setattr("app.services.vmos_native_identity.read_native_profile_nodes", AsyncMock(return_value=camera))
    monkeypatch.setattr(phone.profile, "_native_tap", AsyncMock())
    observed = await phone._native_camera_nodes(PhoneScreen((), white_camera().image))
    assert observed is camera
    await phone._close_camera(nodes=observed)
    phone.profile._native_tap.assert_awaited_once_with(close)


@pytest.mark.asyncio
@pytest.mark.parametrize("complete", [True, False])
async def test_native_publication_camera_works_without_ocr_or_pixel_detection(monkeypatch, complete):
    from app.services.vmos_screen import PhoneScreen
    phone = TikTokPhone(SimpleNamespace(screenshot=AsyncMock(), phone_command=AsyncMock()), "PAD", "wanted")
    camera = [{"text": "ФОТОГРАФИИ"}, {"text": "ПУБЛИКАЦИЯ"},
              {"class": "android.widget.Button", "clickable": "true", "bounds": "[371,1721][709,2059]"}]
    if complete:
        camera.append({"text": "ШАБЛОНЫ"})
    monkeypatch.setattr("app.services.vmos_native_identity.read_native_profile_nodes", AsyncMock(return_value=camera))
    result = await phone._native_camera_nodes(PhoneScreen((), white_camera().image))
    assert (result is camera) is complete


@pytest.mark.asyncio
@pytest.mark.parametrize("user,package", [(17, "com.ss.android.ugc.trill"),
                                         (16, "com.ss.android.ugc.trill"),
                                         (17, "other.app")])
async def test_unknown_picker_exits_only_its_exact_bound_android_activity(monkeypatch, user, package):
    from app.services.vmos_screen import PhoneScreen, ScreenLine
    focus = (f"topResumedActivity=ActivityRecord{{x u{user} {package}/"
             "com.ss.android.ugc.aweme.shortvideo.mvtemplate.choosemedia.MvChoosePhotoActivity} t17}")
    phone = TikTokPhone(SimpleNamespace(screenshot=AsyncMock(), phone_command=AsyncMock(return_value=focus)),
                        "PAD", "wanted", android_user_id=17, package_name="com.ss.android.ugc.trill")
    owner = PhoneScreen((ScreenLine("@wanted", 100, 340, 600, 400),
                         ScreenLine("Поделиться профилем", 200, 800, 900, 860)))
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen", AsyncMock(side_effect=[PhoneScreen(()), owner]))
    monkeypatch.setattr(phone.profile, "_pencil_matches", AsyncMock(return_value=False))
    back = AsyncMock()
    monkeypatch.setattr(phone.profile, "back", back)
    native = AsyncMock(side_effect=VMOSCloudError("stop unknown screen"))
    monkeypatch.setattr(phone, "_native_camera_nodes", native)
    if user == 17 and package == phone.package_name:
        assert await phone._verify_visible_profile(allow_switch=False) is False
        back.assert_awaited_once()
        native.assert_not_awaited()
    else:
        with pytest.raises(VMOSCloudError, match="stop unknown screen"):
            await phone._verify_visible_profile(allow_switch=False)
        back.assert_not_awaited()


@pytest.mark.asyncio
async def test_photo_camera_white_shutter_uses_named_left_gallery_without_ocr(monkeypatch):
    from io import BytesIO
    from PIL import Image
    from app.services.vmos_screen import PhoneScreen, ScreenLine

    raw = BytesIO();Image.new("RGB", (1080, 2400), "white").save(raw, format="PNG")
    current = PhoneScreen((ScreenLine("КАМЕРА", 453, 2179, 629, 2209),), raw.getvalue())
    gallery = PhoneScreen((ScreenLine("Недавнее", 300, 100, 600, 160),))
    upload = {"class": "android.widget.FrameLayout", "clickable": "true", "enabled": "true",
              "resource-id": "com.zhiliaoapp.musically:id/upload_hot_area", "bounds": "[0,2018][191,2209]"}
    nodes = [{"text": "ФОТО"}, {"text": "КАМЕРА"}, upload,
             {"class": "android.widget.Button", "clickable": "true", "bounds": "[385,1696][694,2005]"}]
    phone = TikTokPhone(SimpleNamespace(screenshot=AsyncMock(), phone_command=AsyncMock()), "PAD", "wanted")
    monkeypatch.setattr("app.services.vmos_native_identity.read_native_profile_nodes", AsyncMock(return_value=nodes))
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen", AsyncMock(side_effect=[current, gallery]))
    monkeypatch.setattr(phone, "_allow_publish_permissions", AsyncMock(side_effect=lambda value: value))
    monkeypatch.setattr(PhoneScreen, "gallery_video_tab_selected", lambda self: True)
    phone.profile._native_tap = AsyncMock();phone._tap = AsyncMock()
    await phone._open_gallery_from_camera()
    phone.profile._native_tap.assert_awaited_once_with(upload)
    phone._tap.assert_not_awaited()


@pytest.mark.asyncio
async def test_camera_animation_without_owner_header_waits_for_bound_gallery(monkeypatch):
    from io import BytesIO
    from PIL import Image
    from app.services.vmos_screen import PhoneScreen, ScreenLine
    raw=BytesIO();Image.new('RGB',(1080,2400),'black').save(raw,format='PNG')
    transitional=PhoneScreen((),raw.getvalue())
    camera=PhoneScreen((ScreenLine('КАМЕРА',450,2179,630,2210),),raw.getvalue())
    gallery=PhoneScreen((ScreenLine('Недавнее',300,100,600,160),))
    upload={'class':'android.widget.FrameLayout','clickable':'true','enabled':'true',
            'resource-id':'com.zhiliaoapp.musically:id/upload_hot_area','bounds':'[0,2018][191,2209]'}
    nodes=[{'text':'ФОТО'},{'text':'КАМЕРА'},upload,
           {'class':'android.widget.Button','clickable':'true','bounds':'[385,1696][694,2005]'}]
    phone=TikTokPhone(SimpleNamespace(screenshot=AsyncMock(),phone_command=AsyncMock()),'PAD','wanted',android_user_id=12)
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen',AsyncMock(side_effect=[transitional,camera,gallery]))
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_nodes',AsyncMock(side_effect=[[],nodes]))
    phone._allow_publish_permissions=AsyncMock(side_effect=lambda frame:frame)
    phone._foreground=AsyncMock()
    phone._tap=AsyncMock();phone.profile._native_tap=AsyncMock()
    monkeypatch.setattr(PhoneScreen,'gallery_video_tab_selected',lambda _:True)
    monkeypatch.setattr('app.services.vmos_phone_tiktok.asyncio.sleep',AsyncMock())
    await phone._open_gallery_from_camera()
    phone._foreground.assert_awaited_once()
    phone.profile._native_tap.assert_awaited_once_with(upload)
    phone._tap.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('actual_user,package',[(13,'com.zhiliaoapp.musically'),(12,'com.zhiliaoapp.musically'),(13,'com.other.app')])
async def test_profile_recovery_leaves_search_only_in_bound_copy(monkeypatch,actual_user,package):
    from app.services.vmos_screen import PhoneScreen,ScreenLine
    focus=f'topResumedActivity=ActivityRecord{{x u{actual_user} {package}/com.ss.android.ugc.aweme.search.pages.core.ui.activity.SearchResultActivity t13}}'
    phone=TikTokPhone(SimpleNamespace(screenshot=AsyncMock(),phone_command=AsyncMock(return_value=focus)),
                      'PAD','wanted',android_user_id=13,package_name='com.zhiliaoapp.musically')
    searching=PhoneScreen((ScreenLine('Поиск',850,90,1050,160),))
    owner=PhoneScreen((ScreenLine('@wanted',100,340,600,400),ScreenLine('Поделиться профилем',200,800,900,860)))
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen',AsyncMock(side_effect=[searching,owner]))
    phone.profile._pencil_matches=AsyncMock(return_value=False)
    phone.profile.back=AsyncMock()
    phone._native_camera_nodes=AsyncMock(side_effect=VMOSCloudError('unknown screen must not be tapped'))
    if actual_user==13 and package=='com.zhiliaoapp.musically':
        assert await phone._verify_visible_profile(allow_switch=False) is False
        phone.profile.back.assert_awaited_once()
        phone._native_camera_nodes.assert_not_awaited()
    else:
        with pytest.raises(VMOSCloudError,match='unknown screen'):await phone._verify_visible_profile(allow_switch=False)
        phone.profile.back.assert_not_awaited()
