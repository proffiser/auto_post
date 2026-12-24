from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_phone_tiktok import TikTokPhone
from app.services.vmos_screen import PhoneScreen, ScreenLine


@pytest.mark.parametrize('user,photo', [(17, True), (16, True), (17, False)])
async def test_saa_picker_recovery_requires_bound_user_and_visible_picker(monkeypatch, user, photo):
    focus = f'topResumedActivity=ActivityRecord{{x u{user} com.ss.android.ugc.trill/com.ss.android.ugc.aweme.adaptation.saa.SAAActivity}} t17}}'
    phone = TikTokPhone(SimpleNamespace(screenshot=AsyncMock(), phone_command=AsyncMock(return_value=focus)),
                        'PAD', 'wanted', android_user_id=17, package_name='com.ss.android.ugc.trill')
    lines = [ScreenLine('Все', 470, 90, 630, 150), ScreenLine('Видео', 470, 220, 610, 275)]
    if photo: lines.append(ScreenLine('Фото', 840, 220, 960, 275))
    owner = PhoneScreen((ScreenLine('@wanted', 100, 340, 600, 400),
                         ScreenLine('Поделиться профилем', 200, 800, 900, 860)))
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen', AsyncMock(side_effect=[PhoneScreen(tuple(lines)), owner]))
    phone.profile._pencil_matches = AsyncMock(return_value=False)
    phone.profile.back = AsyncMock()
    phone._native_camera_nodes = AsyncMock(side_effect=VMOSCloudError('stop unknown screen'))
    if user == 17 and photo:
        assert await phone._verify_visible_profile(allow_switch=False) is False
        phone.profile.back.assert_awaited_once()
        phone._native_camera_nodes.assert_not_awaited()
    else:
        with pytest.raises(VMOSCloudError, match='stop unknown screen'):
            await phone._verify_visible_profile(allow_switch=False)
        phone.profile.back.assert_not_awaited()
